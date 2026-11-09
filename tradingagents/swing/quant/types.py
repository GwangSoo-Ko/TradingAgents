"""Shared frozen quant types (spec §2.1 "one owner", §2.6 JSON-native state).

Every type that travels through the langgraph state has a ``to_state`` that
returns only JSON-native values (``dict``/``list``/``tuple``/``str``/``int``/
``float``/``bool``/``None``) and, where a later node reads it back, a
``from_state`` that rebuilds the exact object. Prices are ``Decimal`` inside
the quant layer and leave it through ``ticks.price_out`` / ``ticks.money_out``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from tradingagents.swing import contract as C
from tradingagents.swing.quant.ticks import D, money_out, price_out

KR_ONLY_SOURCE_KEYS = ("kr_quote", "kr_flow", "kr_notices", "dart")
_RR_QUANTUM = Decimal("0.01")


def _price_or_none(p: Decimal | None, market: str) -> int | float | None:
    return None if p is None else price_out(p, market)


def _dec_or_none(x: Any) -> Decimal | None:
    return None if x is None else D(x)


def _date_or_none(text: str | None) -> date | None:
    return None if text is None else date.fromisoformat(text)


@dataclass(frozen=True)
class EntryCandidate:
    label: str
    kind: str
    trigger: Decimal | None
    limit: Decimal

    def to_state(self, market: str) -> dict:
        return {
            "label": self.label,
            "kind": self.kind,
            "trigger": _price_or_none(self.trigger, market),
            "limit": price_out(self.limit, market),
        }

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> EntryCandidate:
        return cls(label=d["label"], kind=d["kind"], trigger=_dec_or_none(d["trigger"]),
                   limit=D(d["limit"]))


@dataclass(frozen=True)
class StructureStop:
    label: str
    level: Decimal
    price: Decimal

    def to_state(self, market: str) -> dict:
        # ``level`` is the raw bar low (informational, may carry vendor float noise);
        # ``price`` is the on-tick stop.
        return {"label": self.label, "level": float(self.level), "price": price_out(self.price, market)}

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> StructureStop:
        return cls(label=d["label"], level=D(d["level"]), price=D(d["price"]))


@dataclass(frozen=True)
class SetupHit:
    setup_id: str
    kind: str
    time_stop: int
    entries: tuple[EntryCandidate, ...]
    structure_stops: tuple[StructureStop, ...]
    invalidation: Decimal | None
    score: int
    evidence: Mapping[str, Any]

    def to_state(self, market: str) -> dict:
        return {
            "setup_id": self.setup_id,
            "kind": self.kind,
            "time_stop": self.time_stop,
            "entries": [e.to_state(market) for e in self.entries],
            "structure_stops": [s.to_state(market) for s in self.structure_stops],
            "invalidation": _price_or_none(self.invalidation, market),
            "score": self.score,
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> SetupHit:
        return cls(
            setup_id=d["setup_id"],
            kind=d["kind"],
            time_stop=int(d["time_stop"]),
            entries=tuple(EntryCandidate.from_state(e) for e in d["entries"]),
            structure_stops=tuple(StructureStop.from_state(s) for s in d["structure_stops"]),
            invalidation=_dec_or_none(d["invalidation"]),
            score=int(d["score"]),
            evidence=dict(d["evidence"]),
        )


@dataclass(frozen=True)
class Bracket:
    bracket_id: str | None
    order: int
    setup_id: str
    setup: str
    entry_label: str
    entry_kind: str
    trigger: Decimal | None
    limit: Decimal
    stop: Decimal
    stop_basis: str
    stop_atr_multiple: Decimal
    target: Decimal
    target_basis: str
    c_ceil: Decimal
    risk_per_share: Decimal
    rr_net_exact: Decimal
    time_stop: int
    exit_before: date | None
    exit_before_reason: str | None
    invalidation_close_below: Decimal | None
    setup_score: int

    @property
    def rr_net(self) -> float:
        """The emitted R:R — ``rr_net_exact`` floored to 2 dp (§3.9); gates use ``rr_net_exact``."""
        return float(self.rr_net_exact.quantize(_RR_QUANTUM, rounding=ROUND_FLOOR))

    def with_id(self, bracket_id: str) -> Bracket:
        return dataclasses.replace(self, bracket_id=bracket_id)

    def to_state(self, market: str) -> dict:
        return {
            "bracket_id": self.bracket_id,
            "order": self.order,
            "setup_id": self.setup_id,
            "setup": self.setup,
            "entry_label": self.entry_label,
            "entry_kind": self.entry_kind,
            "trigger": _price_or_none(self.trigger, market),
            "limit": price_out(self.limit, market),
            "stop": price_out(self.stop, market),
            "stop_basis": self.stop_basis,
            "stop_atr_multiple": float(self.stop_atr_multiple),
            "target": price_out(self.target, market),
            "target_basis": self.target_basis,
            "c_ceil": money_out(self.c_ceil, market),
            "risk_per_share": money_out(self.risk_per_share, market),
            "rr_net": self.rr_net,
            "rr_net_exact": str(self.rr_net_exact),
            "time_stop": self.time_stop,
            "exit_before": None if self.exit_before is None else self.exit_before.isoformat(),
            "exit_before_reason": self.exit_before_reason,
            "invalidation_close_below": _price_or_none(self.invalidation_close_below, market),
            "setup_score": self.setup_score,
        }

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> Bracket:
        """Rebuild from ``to_state``; the derived ``rr_net`` and a candidate's ``codes`` are ignored."""
        return cls(
            bracket_id=d["bracket_id"],
            order=int(d["order"]),
            setup_id=d["setup_id"],
            setup=d["setup"],
            entry_label=d["entry_label"],
            entry_kind=d["entry_kind"],
            trigger=_dec_or_none(d["trigger"]),
            limit=D(d["limit"]),
            stop=D(d["stop"]),
            stop_basis=d["stop_basis"],
            stop_atr_multiple=D(d["stop_atr_multiple"]),
            target=D(d["target"]),
            target_basis=d["target_basis"],
            c_ceil=D(d["c_ceil"]),
            risk_per_share=D(d["risk_per_share"]),
            rr_net_exact=D(d["rr_net_exact"]),
            time_stop=int(d["time_stop"]),
            exit_before=_date_or_none(d["exit_before"]),
            exit_before_reason=d["exit_before_reason"],
            invalidation_close_below=_dec_or_none(d["invalidation_close_below"]),
            setup_score=int(d["setup_score"]),
        )


@dataclass(frozen=True)
class GateContext:
    market: str
    last_close: Decimal
    atr: Decimal
    day1_upper: Decimal | None
    day1_lower: Decimal | None
    entry_kinds: tuple[str, ...]
    signal_date: date
    menu_ids: frozenset[str] | None


@dataclass(frozen=True)
class GateResult:
    passed: bool
    codes: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    flags: Mapping[str, bool] = field(default_factory=dict)
    degraded: bool = False

    def to_state(self) -> dict:
        return {
            "passed": self.passed,
            "codes": list(self.codes),
            "warnings": list(self.warnings),
            "flags": dict(self.flags),
            "degraded": self.degraded,
        }


@dataclass(frozen=True)
class EventItem:
    kind: str
    date_local: date
    reaction_date: date
    source: str
    confidence: str
    blocking: bool

    def to_state(self) -> dict:
        return {
            "kind": self.kind,
            "date_local": self.date_local.isoformat(),
            "reaction_date": self.reaction_date.isoformat(),
            "source": self.source,
            "confidence": self.confidence,
            "blocking": self.blocking,
        }

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> EventItem:
        return cls(
            kind=d["kind"],
            date_local=date.fromisoformat(d["date_local"]),
            reaction_date=date.fromisoformat(d["reaction_date"]),
            source=d["source"],
            confidence=d["confidence"],
            blocking=bool(d["blocking"]),
        )


@dataclass(frozen=True)
class DataFacts:
    stock_ok: bool
    index_ok: bool
    index_symbol: str
    stock_last_session: str | None
    index_last_session: str | None
    expected_last_session: str | None
    stale: bool
    bar_nan: bool
    history_sessions: int
    # Inputs the analysis needed but found non-finite after the data checks passed (NaN index
    # SMAs, a NaN Adj Close, NaN volumes in the ADV window): the Pre-Gate's DATA_UNAVAILABLE.
    unevaluable: tuple[str, ...] = ()


@dataclass(frozen=True)
class KrFacts:
    status_verified: bool
    halted: bool | None
    unsupported_instrument: bool | None
    after_market_price: int | None
    local_traded_at: str | None
    price_verified: bool | None
    crosscheck_pairs: int
    crosscheck_detail: str
    flow: dict | None
    halt_notice: bool
    active_designations: tuple[str, ...]
    warn_designation: bool
    long_term_designations: tuple[str, ...]
    ref_price_in_window: bool
    landmine_recent: tuple[str, ...]
    corp_action_recent: tuple[str, ...]
    classified_filings: tuple[dict, ...]
    notices: tuple[dict, ...]
    # the raw Naver basic fields behind ``halted`` (realtime only; MANAGE reads them, R-19)
    trade_stop_name: str | None = None
    tradable_status: str | None = None
    # F1 (spec §3.2): the signal bar inside the KRX daily band of the previous close (None: not
    # evaluated), and the names of the prices outside it, in open/high/low/close order
    in_band: bool | None = None
    out_of_band: tuple[str, ...] = ()
    # P4B-2 (design §5.8, §5.12): the Naver KR bar check of this build. ``bars_path`` is
    # ``kr_bars.BARS_PATH_VERIFIED`` or ``BARS_PATH_FALLBACK`` (None: verification not
    # configured), ``bars_detail`` the fallback reason and ``bars_audit`` the JSON-safe
    # ``KrBarsResult.summary()`` the report file and the store record carry (P-12)
    bars_path: str | None = None
    bars_detail: str = ""
    bars_audit: dict | None = None


_KR_STR_TUPLES = ("active_designations", "long_term_designations", "landmine_recent",
                  "corp_action_recent")
_KR_DICT_TUPLES = ("classified_filings", "notices")


def _kr_facts_from_state(d: Mapping[str, Any]) -> KrFacts:
    kwargs = dict(d)
    for name in _KR_STR_TUPLES:
        kwargs[name] = tuple(d[name])
    for name in _KR_DICT_TUPLES:
        kwargs[name] = tuple(dict(x) for x in d[name])
    kwargs["flow"] = None if d["flow"] is None else dict(d["flow"])
    kwargs["out_of_band"] = tuple(d.get("out_of_band") or ())  # a state from before F1 loads
    # a state from before P4B-2 loads
    kwargs["bars_path"] = d.get("bars_path")
    kwargs["bars_detail"] = d.get("bars_detail", "")
    kwargs["bars_audit"] = None if d.get("bars_audit") is None else dict(d["bars_audit"])
    return KrFacts(**kwargs)


@dataclass(frozen=True)
class QuantSnapshot:
    ticker: str
    market: str
    currency: str
    as_of: str
    signal_date: str
    realtime: bool
    executable: bool
    entry_kinds: tuple[str, ...]
    sources: dict[str, str]
    quant_error: str | None
    data: DataFacts
    kr: KrFacts | None
    instrument_quote_type: str | None
    company_name: str | None
    levels: dict | None
    regime: dict | None
    rs: dict | None
    setups: tuple[dict, ...] | None
    rejected_setups: dict[str, tuple[str, ...]]
    events: tuple[dict, ...]
    earnings_unknown: bool
    event_too_close: bool
    exit_before_by_ts: dict[str, dict]
    menu: tuple[dict, ...] | None
    candidates: tuple[dict, ...]
    liquidity: dict | None
    limits: dict | None
    surge_proxy: bool | None
    zero_volume_last_bar: bool | None
    price_floor_ok: bool | None
    market_ref: dict | None
    long_term_holding: bool
    warnings: tuple[str, ...]
    brief_digest: dict | None
    track_record: str
    news_text: str
    # source key -> short machine token for a non-OK source (DART RATE_LIMITED / KEY_ERROR /
    # OTHER / NO_CORP_CODE, ``budget``, an exception type name). Diagnostics for SWING_STATS
    # only (§3.1); never in a plan payload.
    source_detail: dict[str, str] = field(default_factory=dict)
    # MANAGE facts (``build_quant`` in manage mode, JSON-native); None on an ENTRY snapshot
    manage: dict | None = None
    # Pre-signal volume evidence (``indicators.volume_profile``, §3.3; display only, never a rule
    # input); filled on ENTRY builds only, None on MANAGE and on states from before the field
    volume_profile: dict | None = None

    def to_state(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> QuantSnapshot:
        kwargs = dict(d)
        data = dict(d["data"])
        data["unevaluable"] = tuple(data.get("unevaluable", ()))
        kwargs["data"] = DataFacts(**data)
        kwargs["source_detail"] = dict(d.get("source_detail") or {})
        kwargs["kr"] = None if d["kr"] is None else _kr_facts_from_state(d["kr"])
        kwargs["sources"] = dict(d["sources"])
        kwargs["entry_kinds"] = tuple(d["entry_kinds"])
        kwargs["warnings"] = tuple(d["warnings"])
        for name in ("events", "candidates"):
            kwargs[name] = tuple(dict(x) for x in d[name])
        for name in ("setups", "menu"):
            kwargs[name] = None if d[name] is None else tuple(dict(x) for x in d[name])
        kwargs["rejected_setups"] = {k: tuple(v) for k, v in d["rejected_setups"].items()}
        kwargs["exit_before_by_ts"] = {k: dict(v) for k, v in d["exit_before_by_ts"].items()}
        kwargs["manage"] = None if d.get("manage") is None else dict(d["manage"])
        kwargs["volume_profile"] = (
            None if d.get("volume_profile") is None else dict(d["volume_profile"]))
        return cls(**kwargs)


def blank_snapshot(*, ticker: str, as_of: datetime, signal_date: date, realtime: bool,
                   executable: bool, entry_kinds: tuple[str, ...], long_term_holding: bool,
                   track_record: str) -> QuantSnapshot:
    """The snapshot every builder run starts from: nothing fetched, nothing evaluated."""
    market = C.market_of(ticker)
    sources = dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
    kr: KrFacts | None = None
    if market == C.MARKET_US:
        for key in KR_ONLY_SOURCE_KEYS:
            sources[key] = C.SRC_OUT_OF_SCOPE
    else:
        kr = KrFacts(
            status_verified=False, halted=None, unsupported_instrument=None,
            after_market_price=None, local_traded_at=None, price_verified=None,
            crosscheck_pairs=0, crosscheck_detail="", flow=None, halt_notice=False,
            active_designations=(), warn_designation=False, long_term_designations=(),
            ref_price_in_window=False, landmine_recent=(), corp_action_recent=(),
            classified_filings=(), notices=(),
        )
    return QuantSnapshot(
        ticker=ticker, market=market, currency=C.currency_of(market),
        as_of=as_of.isoformat(), signal_date=signal_date.isoformat(),
        realtime=realtime, executable=executable, entry_kinds=tuple(entry_kinds),
        sources=sources, quant_error=None,
        data=DataFacts(stock_ok=False, index_ok=False, index_symbol="", stock_last_session=None,
                       index_last_session=None, expected_last_session=None, stale=False,
                       bar_nan=False, history_sessions=0),
        kr=kr, instrument_quote_type=None, company_name=None, levels=None, regime=None, rs=None,
        setups=None, rejected_setups={}, events=(), earnings_unknown=False, event_too_close=False,
        exit_before_by_ts={}, menu=None, candidates=(), liquidity=None, limits=None,
        surge_proxy=None, zero_volume_last_bar=None, price_floor_ok=None, market_ref=None,
        long_term_holding=long_term_holding, warnings=(), brief_digest=None,
        track_record=track_record, news_text="",
    )


@dataclass(frozen=True)
class ManagePrecheck:
    """The Manage Pre-Check result (spec §2.6 ``swing_manage_precheck``; rulings R-15, R-22)."""

    verified: bool
    codes: tuple[str, ...]
    forced_by: str | None
    forced_hits: tuple[str, ...]
    warnings: tuple[str, ...]
    exit_before: date | None
    options: tuple[str, ...] = ()
    refresh: bool = False

    def to_state(self) -> dict:
        return {
            "verified": self.verified,
            "codes": list(self.codes),
            "forced_by": self.forced_by,
            "forced_hits": list(self.forced_hits),
            "warnings": list(self.warnings),
            "exit_before": None if self.exit_before is None else self.exit_before.isoformat(),
            "options": list(self.options),
            "refresh": self.refresh,
        }

    @classmethod
    def from_state(cls, d: Mapping[str, Any]) -> ManagePrecheck:
        return cls(
            verified=d["verified"] is True,
            codes=tuple(d["codes"]),
            forced_by=d["forced_by"],
            forced_hits=tuple(d["forced_hits"]),
            warnings=tuple(d["warnings"]),
            exit_before=_date_or_none(d["exit_before"]),
            options=tuple(d.get("options") or ()),
            refresh=d.get("refresh") is True,
        )
