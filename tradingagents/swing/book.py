"""The ``TRADINGAGENTS_SWING_BOOK`` input (spec §5.8): strict schema, staleness, position hashes.

alpha-pulse rebuilds the book right before every call. It carries no balances
(``extra="forbid"`` refuses cash/NAV/quantity fields) and is parsed strictly:
``NaN``/``Infinity`` literals, duplicate object keys, numeric-string datetimes and
dates (pydantic would read ``"1789776000"`` as a Unix timestamp, or as 2026-09-19),
string booleans and int dates are all ``BOOK_INVALID``; a book whose ``as_of`` is more than
``RULES.book_max_age_min`` away from the runner clock in either direction is
``BOOK_STALE``. ``position_snapshot_sha`` is computed from the raw
``json.loads`` dict, before pydantic turns ``118800`` into ``118800.0``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from tradingagents.dataflows.symbols import safe_ticker_component
from tradingagents.swing import contract as C
from tradingagents.swing.quant import ticks
from tradingagents.swing.quant.sessions import ISO_AWARE_RE, ISO_DATE_RE, parse_aware_iso
from tradingagents.swing.rules import RULES

# book-input vocabulary (not contract vocabulary): the only position status alpha-pulse sends
POSITION_STATUSES = ("OPEN",)

_BOOK_CONFIG = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, strict=True)


def _require_iso_text(value: Any) -> Any:
    """Only an ISO-8601 string with seconds and an explicit offset (sessions.ISO_AWARE_RE).

    Parsed here with ``sessions.parse_aware_iso`` (the same result on 3.10 and 3.11+), so
    pydantic never gets to read a number or a numeric string as a Unix timestamp.
    """
    if not isinstance(value, str) or not ISO_AWARE_RE.fullmatch(value):
        raise ValueError("expected an ISO-8601 datetime string with an explicit offset")
    return parse_aware_iso(value)


def _require_iso_date_text(value: Any) -> Any:
    """Only a ``YYYY-MM-DD`` string (sessions.ISO_DATE_RE), parsed with ``date.fromisoformat``.

    Strict JSON mode would otherwise read ``"1789776000"`` (an exact UTC-midnight epoch) as
    2026-09-19, so whether a numeric string was refused would depend on the number.
    """
    if not isinstance(value, str) or not ISO_DATE_RE.fullmatch(value):
        raise ValueError("expected an ISO-8601 date string YYYY-MM-DD")
    return date.fromisoformat(value)


def _require_plain_int(value: Any) -> Any:
    """Literal[1] alone would also accept true and 1.0 from JSON."""
    if type(value) is not int:
        raise ValueError("expected an integer")
    return value


IsoAwareDatetime = Annotated[AwareDatetime, BeforeValidator(_require_iso_text)]
IsoDate = Annotated[date, BeforeValidator(_require_iso_date_text)]
SchemaVersion = Annotated[Literal[C.SCHEMA_VERSIONS], BeforeValidator(_require_plain_int)]


class Capabilities(BaseModel):
    model_config = _BOOK_CONFIG
    entry_kinds: list[Literal[C.ENTRY_KINDS]] = Field(min_length=1)
    intraday_stop: bool
    exit_at_close: bool

    @field_validator("entry_kinds")
    @classmethod
    def _no_duplicate_kinds(cls, kinds: list[str]) -> list[str]:
        if len(set(kinds)) != len(kinds):
            raise ValueError("entry_kinds has duplicates")
        return kinds


class Sleeve(BaseModel):
    model_config = _BOOK_CONFIG
    max_positions: int = Field(ge=1, le=20)
    open_risk_bps: int = Field(ge=0, le=10000)
    max_heat_bps: int = Field(ge=1, le=10000)
    sub_ledger_enforced: bool


class OpenPosition(BaseModel):
    model_config = _BOOK_CONFIG
    position_id: str = Field(pattern=C.POSITION_ID_RE.pattern)
    ticker: str
    entry_plan_id: str = Field(pattern=C.PLAN_ID_RE.pattern)
    fill_date: IsoDate
    avg_fill_price: float = Field(gt=0)
    current_stop: float = Field(gt=0)
    remaining_pct_of_initial: int = Field(ge=1, le=100)
    partial_taken: bool
    sessions_held: int = Field(ge=1, le=30)
    exit_before: IsoDate | None
    status: Literal[POSITION_STATUSES]


class WorkingEntry(BaseModel):
    model_config = _BOOK_CONFIG
    entry_plan_id: str = Field(pattern=C.PLAN_ID_RE.pattern)
    ticker: str
    expires_at: IsoAwareDatetime


class SwingBookInput(BaseModel):
    model_config = _BOOK_CONFIG
    schema_version: SchemaVersion
    as_of: IsoAwareDatetime
    sleeve: Sleeve
    capabilities: Capabilities
    long_term_tickers: list[str]
    positions: list[OpenPosition]
    working_entries: list[WorkingEntry]


class BookError(Exception):
    """A book problem mapped to its rc 3 code (BOOK_MISSING/INVALID/STALE, POSITION_NOT_FOUND)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code} {detail}".rstrip())
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ParsedBook:
    book: SwingBookInput
    raw: dict  # the json.loads result, untouched
    position_shas: dict[str, str]  # position_id -> sha256(canonical_json(raw position dict))


def position_snapshot_sha(position: Mapping[str, Any]) -> str:
    """sha256 hex of canonical_json of the raw position dict (§5.4 compare-and-set token)."""
    return hashlib.sha256(C.canonical_json(dict(position)).encode("ascii")).hexdigest()


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"non-finite JSON literal {name} is not allowed")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON object key {key!r}")
        out[key] = value
    return out


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    # a location may be a caller-chosen key (extra_forbidden): escape it unless printable
    loc = ".".join(str(p) if str(p).isprintable() else repr(p) for p in err["loc"]) or "<root>"
    return f"{loc}: {err['type']}"  # never the offending value


def _check_tickers(book: SwingBookInput) -> None:
    named = [(f"long_term_tickers.{i}", t) for i, t in enumerate(book.long_term_tickers)]
    named += [(f"positions.{i}.ticker", p.ticker) for i, p in enumerate(book.positions)]
    named += [(f"working_entries.{i}.ticker", w.ticker) for i, w in enumerate(book.working_entries)]
    for where, ticker in named:
        try:
            safe_ticker_component(ticker)
        except ValueError:
            raise BookError(C.BOOK_INVALID, f"{where}: unsafe ticker") from None
    position_tickers = [p.ticker for p in book.positions]
    if len(set(position_tickers)) != len(position_tickers):
        raise BookError(C.BOOK_INVALID, "positions: duplicate ticker")
    position_ids = [p.position_id for p in book.positions]
    if len(set(position_ids)) != len(position_ids):
        raise BookError(C.BOOK_INVALID, "positions: duplicate position_id")


def parse_book(raw: str | None, *, required: bool, now: datetime | None) -> ParsedBook | None:
    """Parse the book env value; ``now`` (realtime only) enables the staleness check.

    ``None``/``""`` → BOOK_MISSING when ``required``, else None. Every schema or JSON problem is
    BOOK_INVALID with a detail naming the location (never the value).
    """
    if raw is None or raw == "":
        if required:
            raise BookError(C.BOOK_MISSING, f"{C.ENV_SWING_BOOK} is empty")
        return None
    try:
        data = json.loads(raw, parse_constant=_refuse_constant, object_pairs_hook=_unique_keys)
    except ValueError as exc:
        raise BookError(C.BOOK_INVALID, f"not strict JSON: {exc}") from None
    except RecursionError:
        raise BookError(C.BOOK_INVALID, "not strict JSON: nested too deeply") from None
    if not isinstance(data, dict):
        raise BookError(C.BOOK_INVALID, "the top level must be a JSON object")
    try:
        book = SwingBookInput.model_validate_json(raw)
    except ValidationError as exc:
        raise BookError(C.BOOK_INVALID, _first_error(exc)) from None
    _check_tickers(book)
    if now is not None:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        age = abs(now - book.as_of)
        if age > timedelta(minutes=RULES.book_max_age_min):
            raise BookError(
                C.BOOK_STALE,
                f"as_of is {int(age.total_seconds())} s from the run clock "
                f"(limit {RULES.book_max_age_min} min)",
            )
    shas = {p["position_id"]: position_snapshot_sha(p) for p in data["positions"]}
    return ParsedBook(book=book, raw=data, position_shas=shas)


def find_position(pb: ParsedBook, position_id: str, ticker: str) -> OpenPosition:
    """The OPEN position with this id and ticker; BookError(POSITION_NOT_FOUND) otherwise."""
    for position in pb.book.positions:
        if position.position_id == position_id:
            if position.ticker != ticker:
                raise BookError(C.POSITION_NOT_FOUND, f"{position_id!r} belongs to another ticker")
            return position
    raise BookError(C.POSITION_NOT_FOUND, f"{position_id!r} is not in the book")


def manage_stop_price(position: OpenPosition, market: str) -> int | float:
    """current_stop as a market-typed, on-tick price; BookError(BOOK_INVALID) otherwise.

    KR: a whole number of KRW on the KRX grid; US: at most 2 decimals on the cent grid. An
    absurd magnitude (Decimal ``ArithmeticError``, a value the emitted plan model's own
    ``is_on_tick`` check cannot convert, or one ``ticks.D`` cannot quantize, as the Manage
    Pre-Check does: 1e21, final review M4) is BOOK_INVALID too, never a later crash.
    """
    d = Decimal(str(position.current_stop))
    try:
        ticks.D(position.current_stop)  # what gates.manage_precheck reads the stop with
        if market == C.MARKET_KR:
            typed = d == d.to_integral_value()
        else:
            typed = d == d.quantize(Decimal("0.01"))
        if typed and ticks.is_on_tick(d, market):
            out = ticks.price_out(d, market)
            if ticks.is_on_tick(out, market):  # what SwingManagePlan re-checks on the output
                return out
    except (ArithmeticError, ValueError):
        pass
    raise BookError(
        C.BOOK_INVALID, f"positions[{position.position_id}].current_stop is not a valid {market} price"
    )


def is_long_term_holding(book: SwingBookInput | None, ticker: str) -> bool:
    return book is not None and ticker in book.long_term_tickers


def book_to_state(book: SwingBookInput | None) -> dict | None:
    return None if book is None else book.model_dump(mode="json")


def book_from_state(d: Mapping[str, Any] | None) -> SwingBookInput | None:
    return None if d is None else SwingBookInput.model_validate(dict(d), strict=False)


def position_state(pb: ParsedBook, position_id: str, entry_plan: Mapping[str, Any]) -> dict:
    """``swing_position`` (spec §2.6): the parsed position, its raw-JSON sha and the stored
    entry plan; the only place a manage run's position state is built (ruling R-32)."""
    for position in pb.book.positions:
        if position.position_id == position_id:
            return {**position.model_dump(mode="json"),
                    "snapshot_sha": pb.position_shas[position_id],
                    "entry_plan": copy.deepcopy(dict(entry_plan))}
    raise BookError(C.POSITION_NOT_FOUND, f"{position_id!r} is not in the book")


def position_from_state(d: Mapping[str, Any]) -> OpenPosition:
    """The ``OpenPosition`` of a ``swing_position`` dict (its JSON-mode fields)."""
    return OpenPosition.model_validate({name: d[name] for name in OpenPosition.model_fields})
