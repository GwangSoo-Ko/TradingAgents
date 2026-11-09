"""Emitted swing models: SwingEntryPlan, SwingManagePlan, SwingSettleSummary (spec §5.3, §5.4, §5.7).

Every model is ``extra="forbid", frozen=True, allow_inf_nan=False``; there are
no Enum classes and every ``Literal`` is built from a contract tuple, so JSON
carries bare strings. Prices are market-typed (KR int, US float with at most 2
decimals) and only the invariant-3 fields are tick-checked. The ``build_*``
constructors are the only way swing code makes a plan: they fill the envelope,
order the warnings, compute ``degraded`` with ``contract.plan_degraded`` and
hash ``plan_id``; ``finalize_*`` then requires the model's JSON dump to equal
the payload byte for byte (canonical JSON), so a coerced value never ships.
``SwingBacktestSummary`` (§6.6) is the one stdout line of the operator backtest; it carries no
plan and is built only by ``build_backtest_summary``.
"""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    TypeAdapter,
    model_validator,
)

from tradingagents.swing import contract as C
from tradingagents.swing.quant import ticks
from tradingagents.swing.quant.sessions import entry_stale_after, manage_stale_after
from tradingagents.swing.rules import RULES_VERSION, rules_hash

_MODEL_CONFIG = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

# KR: int > 0 (never bool); US: float > 0 with at most 2 decimals — checked by the plan validators
Price = StrictInt | StrictFloat
# KR: int >= 1; US: float > 0 with at most 2 decimals — a distance plus cost, never tick-checked
RiskAmount = StrictInt | StrictFloat

PLAN_BRACKET_KEYS = ("bracket_id", "setup", "entry", "stop", "target", "exit_rules", "sizing", "rr_net")

_DATETIME_JSON = TypeAdapter(AwareDatetime)
_CENT = Decimal("0.01")


class EntrySpec(BaseModel):
    model_config = _MODEL_CONFIG
    kind: Literal[C.ENTRY_KINDS]
    trigger_price: Price | None  # BUY_STOP_LIMIT only
    limit_price: Price
    cancel_if_open_above: Price | None  # == limit for BUY_STOP_LIMIT; None for LIMIT
    cancel_if_open_at_or_below: Price  # == stop
    valid_sessions: Literal[C.VALID_SESSIONS]
    arm_rule: Literal[C.ARM_RULES]


class StopSpec(BaseModel):
    model_config = _MODEL_CONFIG
    price: Price
    basis: Literal[C.STOP_BASES]
    atr_multiple: float = Field(ge=0)
    execution: Literal[C.STOP_EXECUTIONS]


class TargetSpec(BaseModel):
    model_config = _MODEL_CONFIG
    price: Price
    basis: Literal[C.TARGET_BASES]


class ExitRules(BaseModel):
    model_config = _MODEL_CONFIG
    time_stop_sessions: int = Field(ge=2, le=10)
    time_exit_execution: Literal[C.TIME_EXIT_EXECUTIONS]
    exit_before: date | None
    exit_before_reason: Literal[C.EXIT_BEFORE_REASONS] | None  # set iff exit_before is set
    invalidation_close_below: Price | None
    min_hold_sessions: Literal[C.MIN_HOLD_SESSIONS]


class Sizing(BaseModel):
    model_config = _MODEL_CONFIG
    tier: Literal[C.RISK_TIERS]
    risk_bps_of_sleeve: int = Field(ge=1, le=100)
    max_position_bps_of_sleeve: int = Field(ge=1, le=2500)
    max_adv_participation_bps: int = Field(ge=1, le=200)
    risk_per_share: RiskAmount
    cost_bps_roundtrip: int = Field(ge=5, le=100)


class MarketRef(BaseModel):
    model_config = _MODEL_CONFIG
    last_close: Price
    atr14: float = Field(gt=0)
    adv20_shares: int = Field(ge=0)
    adv20_value: float = Field(ge=0)
    tick_size: float = Field(gt=0)
    day1_upper: Price | None
    day1_lower: Price | None
    after_market_price: Price | None
    price_basis: Literal[C.PRICE_BASES]


class ShadowBracket(BaseModel):
    """The non-executable copy of a bracket that passed every check (§5.6 step 7)."""

    model_config = _MODEL_CONFIG
    pm_decision: Literal[(C.ACTION_ENTER,)] | None
    bracket_id: str = Field(pattern=C.BRACKET_ID_RE.pattern)
    setup: Literal[C.SETUP_KINDS]
    entry: EntrySpec
    stop: StopSpec
    target: TargetSpec
    exit_rules: ExitRules
    sizing: Sizing
    rr_net: float


# --- shared checks ------------------------------------------------------------------------------


def _dec(x: int | float) -> Decimal:
    return Decimal(str(x))


def _market_typed(value: Any, market: str, name: str) -> None:
    """KR: int > 0 (not bool); US: float > 0 with at most 2 decimals."""
    if market == C.MARKET_KR:
        ok = type(value) is int and value > 0
    else:
        try:  # pydantic only converts ValueError: an absurd magnitude must fail closed too
            ok = type(value) is float and value > 0 and _dec(value) == _dec(value).quantize(_CENT)
        except ArithmeticError:
            ok = False
    if not ok:
        raise ValueError(f"market-typed: {name}={value!r} is not a valid {market} amount")


def _on_tick(value: int | float, market: str, name: str) -> None:
    try:  # pydantic only converts ValueError: Decimal % tick may raise DivisionImpossible
        on_tick = ticks.is_on_tick(value, market)
    except ArithmeticError:
        on_tick = False
    if not on_tick:
        raise ValueError(f"invariant 3: {name}={value!r} is off the {market} tick grid")


def _check_market_ref(ref: MarketRef, market: str) -> None:
    for name in ("last_close", "day1_upper", "day1_lower"):
        value = getattr(ref, name)
        if value is not None:
            _market_typed(value, market, f"market_ref.{name}")
            _on_tick(value, market, f"market_ref.{name}")
    if ref.after_market_price is not None:  # a reference value: type only, never tick-checked
        _market_typed(ref.after_market_price, market, "market_ref.after_market_price")


def _check_bracket(
    where: str, market: str, entry: EntrySpec, stop: StopSpec, target: TargetSpec,
    exit_rules: ExitRules, sizing: Sizing, market_ref: MarketRef | None,
) -> None:
    """Invariants 2–6 (§5.3) on one bracket (the ENTER bracket or the shadow)."""
    stop_limit = entry.kind == C.ENTRY_BUY_STOP_LIMIT
    if stop_limit and (entry.trigger_price is None or entry.cancel_if_open_above is None):
        raise ValueError(f"invariant 2: {where} BUY_STOP_LIMIT needs trigger_price and cancel_if_open_above")
    if not stop_limit and (entry.trigger_price is not None or entry.cancel_if_open_above is not None):
        raise ValueError(f"invariant 2: {where} LIMIT entry must not carry trigger_price or cancel_if_open_above")
    priced = {
        "entry.trigger_price": entry.trigger_price,
        "entry.limit_price": entry.limit_price,
        "entry.cancel_if_open_above": entry.cancel_if_open_above,
        "entry.cancel_if_open_at_or_below": entry.cancel_if_open_at_or_below,
        "stop.price": stop.price,
        "target.price": target.price,
        "exit_rules.invalidation_close_below": exit_rules.invalidation_close_below,
    }
    for name, value in priced.items():
        if value is not None:
            _market_typed(value, market, f"{where}.{name}")
    _market_typed(sizing.risk_per_share, market, f"{where}.sizing.risk_per_share")
    s, lim, t = _dec(stop.price), _dec(entry.limit_price), _dec(target.price)
    if stop_limit:
        trig = _dec(entry.trigger_price)
        ordered = s < trig <= lim < t
    else:
        ordered = s < lim < t
    if not ordered:
        raise ValueError(f"invariant 2: {where} prices out of order (stop < trigger <= limit < target)")
    for name, value in priced.items():
        if value is not None:
            _on_tick(value, market, f"{where}.{name}")
    if market == C.MARKET_KR:
        if market_ref is None or market_ref.day1_upper is None or market_ref.day1_lower is None:
            raise ValueError(f"invariant 4: {where} KR bracket needs market_ref with both day-1 limits")
        upper, lower = _dec(market_ref.day1_upper), _dec(market_ref.day1_lower)
        highs = [lim, t] + ([trig] if stop_limit else [])
        if any(p > upper for p in highs) or s < lower:
            raise ValueError(f"invariant 4: {where} breaches the day-1 price limits")
    expected = lim - s + ticks.c_ceil(entry.limit_price, sizing.cost_bps_roundtrip, market)
    if _dec(sizing.risk_per_share) != expected:
        raise ValueError(
            f"invariant 5: {where} risk_per_share {sizing.risk_per_share} != limit - stop + c_ceil = {expected}"
        )
    if _dec(entry.cancel_if_open_at_or_below) != s:
        raise ValueError(f"invariant 6: {where} cancel_if_open_at_or_below must equal the stop")
    if stop_limit and _dec(entry.cancel_if_open_above) != lim:
        raise ValueError(f"invariant 6: {where} cancel_if_open_above must equal the limit")
    if (exit_rules.exit_before is None) != (exit_rules.exit_before_reason is None):
        raise ValueError(f"invariant 6: {where} exit_before_reason is set iff exit_before is set")


def _check_identity(model: Any, stale_after_for: Any) -> None:
    try:
        market = C.market_of(model.ticker)
    except ValueError as exc:
        raise ValueError(f"ticker {model.ticker!r} has no supported market") from exc
    if market != model.market:
        raise ValueError(f"market {model.market} does not match ticker {model.ticker}")
    if model.currency != C.currency_of(model.market):
        raise ValueError(f"currency {model.currency} does not match market {model.market}")
    if set(model.sources) != set(C.SOURCE_KEYS):
        raise ValueError(f"sources must have exactly the keys {C.SOURCE_KEYS}")
    if len(set(model.reason_codes)) != len(model.reason_codes):
        raise ValueError("duplicate reason code")
    if len(set(model.warnings)) != len(model.warnings):
        raise ValueError("duplicate warning code")
    if model.stale_after != stale_after_for(model.signal_date, model.market):
        raise ValueError("stale_after does not follow from signal_date")
    for code in model.reason_codes:
        if model.decided_by not in C.REASON_META[code][0]:
            raise ValueError(f"decided_by {model.decided_by} is not an allowed stage of {code}")
    if not model.reason_codes and model.action != C.ACTION_ENTER:
        raise ValueError(f"{model.action} needs at least one reason code")


def _check_plan_id(model: BaseModel) -> None:
    if model.plan_id != plan_id_for(model.model_dump(mode="json")):
        raise ValueError("invariant 7: plan_id does not match the payload hash")


# --- emitted models -----------------------------------------------------------------------------


class SwingEntryPlan(BaseModel):
    model_config = _MODEL_CONFIG
    schema_version: Literal[C.SCHEMA_VERSIONS]
    pipeline: Literal[C.PIPELINE]
    mode: Literal[C.MODE_ENTRY]
    plan_id: str = Field(pattern=C.PLAN_ID_RE.pattern)
    run_id: str = Field(pattern=C.RUN_ID_RE.pattern)
    code_version: str
    ticker: str
    market: C.Market
    currency: C.Currency
    trade_date: date
    signal_date: date
    generated_at: AwareDatetime
    stale_after: AwareDatetime
    action: C.EntryAction
    decided_by: C.EntryStage
    degraded: bool
    reason_codes: list[C.ReasonCode]
    warnings: list[C.WarningCode]
    setup: Literal[C.SETUP_KINDS] | None
    setup_score: int | None = Field(ge=0, le=100)
    bracket_id: str | None = Field(pattern=C.BRACKET_ID_RE.pattern)
    rr_net: float | None
    entry: EntrySpec | None
    stop: StopSpec | None
    target: TargetSpec | None
    exit_rules: ExitRules | None
    sizing: Sizing | None
    market_ref: MarketRef | None
    long_term_holding: bool
    rules_version: str
    rules_hash: str
    sources: dict[C.SourceKey, C.SourceStatus]
    shadow: ShadowBracket | None

    @model_validator(mode="after")
    def _invariants(self) -> SwingEntryPlan:
        _check_identity(self, entry_stale_after)
        enter = self.action == C.ACTION_ENTER
        if enter and (self.decided_by != C.STAGE_PM or self.reason_codes):
            raise ValueError("ENTER is decided by PM and carries no reason code")
        # invariant 1: execution sub-models only on ENTER; informational fields iff ENTER or shadow
        execution = (self.entry, self.stop, self.target, self.exit_rules, self.sizing)
        info = (self.setup, self.setup_score, self.bracket_id, self.rr_net)
        if enter and any(x is None for x in (*execution, *info)):
            raise ValueError("invariant 1: ENTER needs entry, stop, target, exit_rules, sizing, "
                             "bracket_id, setup, setup_score and rr_net")
        if not enter and any(x is not None for x in execution):
            raise ValueError("invariant 1: only ENTER carries execution sub-models")
        if not enter:
            informed = self.shadow is not None
            if any((x is not None) != informed for x in info):
                raise ValueError("invariant 1: setup, setup_score, bracket_id and rr_net are set "
                                 "iff the plan is ENTER or carries a shadow")
        # invariant 8 and the execution-gate coupling
        gate_codes = [c for c in self.reason_codes if c in C.EXECUTION_GATE_CODES]
        if self.shadow is not None:
            sh = self.shadow
            if self.action != C.ACTION_NO_TRADE:
                raise ValueError("invariant 8: a shadow only rides on NO_TRADE")
            if (self.bracket_id, self.setup, self.rr_net) != (sh.bracket_id, sh.setup, sh.rr_net):
                raise ValueError("invariant 8: top-level bracket_id/setup/rr_net must equal the shadow's")
            if gate_codes != self.reason_codes or gate_codes != sorted(
                gate_codes, key=C.EXECUTION_GATE_CODES.index
            ):
                raise ValueError("invariant 8: shadow reason codes are execution-gate codes in gate order")
            if self.decided_by not in (C.STAGE_VALIDATOR, C.STAGE_QUANT_ONLY):
                raise ValueError("invariant 8: a shadow is decided by VALIDATOR or QUANT_ONLY")
            if (sh.pm_decision is None) != (self.decided_by == C.STAGE_QUANT_ONLY):
                raise ValueError("invariant 8: shadow.pm_decision is None iff decided_by is QUANT_ONLY")
            if self.decided_by == C.STAGE_QUANT_ONLY and C.QUANT_ONLY not in self.reason_codes:
                raise ValueError("invariant 8: a quant-only shadow leads with QUANT_ONLY")
        elif gate_codes:
            raise ValueError("invariant 8: execution-gate codes need a shadow")
        # invariants 2–6 and market typing
        if self.market_ref is not None:
            _check_market_ref(self.market_ref, self.market)
        if enter:
            _check_bracket("plan", self.market, self.entry, self.stop, self.target,
                           self.exit_rules, self.sizing, self.market_ref)
        if self.shadow is not None:
            sh = self.shadow
            _check_bracket("shadow", self.market, sh.entry, sh.stop, sh.target, sh.exit_rules,
                           sh.sizing, self.market_ref)
        # invariant 9
        if self.degraded != C.plan_degraded(C.MODE_ENTRY, self.action, self.reason_codes, self.warnings):
            raise ValueError("invariant 9: degraded must equal contract.plan_degraded(...)")
        _check_plan_id(self)  # invariant 7, last
        return self


class SwingManagePlan(BaseModel):
    model_config = _MODEL_CONFIG
    schema_version: Literal[C.SCHEMA_VERSIONS]
    pipeline: Literal[C.PIPELINE]
    mode: Literal[C.MODE_MANAGE]
    plan_id: str = Field(pattern=C.PLAN_ID_RE.pattern)
    run_id: str = Field(pattern=C.RUN_ID_RE.pattern)
    code_version: str
    ticker: str
    market: C.Market
    currency: C.Currency
    trade_date: date
    signal_date: date
    generated_at: AwareDatetime
    stale_after: AwareDatetime
    degraded: bool
    reason_codes: list[C.ReasonCode]
    warnings: list[C.WarningCode]
    rules_version: str
    rules_hash: str
    sources: dict[C.SourceKey, C.SourceStatus]
    position_id: str = Field(pattern=C.POSITION_ID_RE.pattern)
    entry_plan_id: str = Field(pattern=C.PLAN_ID_RE.pattern)
    position_snapshot_sha: str = Field(pattern=C.SHA256_RE.pattern)
    action: C.ManageAction
    decided_by: C.ManageStage
    forced_by: Literal[C.FORCED_CODES] | None
    execution: Literal[C.MANAGE_EXECUTIONS] | None
    sell_pct_of_remaining: Literal[C.SELL_PCTS] | None
    previous_stop_price: Price
    new_stop_price: Price | None
    exit_before: date | None
    shadow_action: Literal[C.MANAGE_SHADOW_ACTIONS] | None

    @model_validator(mode="after")
    def _invariants(self) -> SwingManagePlan:
        _check_identity(self, manage_stale_after)  # also: at least one reason code
        m = self.market
        _market_typed(self.previous_stop_price, m, "previous_stop_price")
        _on_tick(self.previous_stop_price, m, "previous_stop_price")
        triple = (self.execution, self.sell_pct_of_remaining, self.new_stop_price)
        a = self.action
        if a in (C.ACTION_REVIEW, C.ACTION_HOLD) and any(x is not None for x in triple):
            raise ValueError(f"{a} carries no execution, sell_pct_of_remaining or new_stop_price")
        if a == C.ACTION_TIGHTEN_STOP:
            if self.new_stop_price is None or self.execution is not None or self.sell_pct_of_remaining is not None:
                raise ValueError("TIGHTEN_STOP carries new_stop_price only")
            _market_typed(self.new_stop_price, m, "new_stop_price")
            _on_tick(self.new_stop_price, m, "new_stop_price")
            if _dec(self.new_stop_price) < ticks.tick_up(self.previous_stop_price, m):
                raise ValueError("new_stop_price must be at least one tick above previous_stop_price")
        if a == C.ACTION_TAKE_PARTIAL and triple != (C.MANAGE_EXEC_NEXT_OPEN, 50, None):
            raise ValueError("TAKE_PARTIAL is NEXT_OPEN, sell 50, no new stop")
        if a == C.ACTION_EXIT and triple != (C.MANAGE_EXEC_NEXT_OPEN, 100, None):
            raise ValueError("EXIT is NEXT_OPEN, sell 100, no new stop")
        dev = C.DEV_MODE in self.reason_codes
        if dev and (a != C.ACTION_REVIEW or self.reason_codes != [C.DEV_MODE]
                    or self.decided_by != C.STAGE_VALIDATOR or self.shadow_action is None):
            raise ValueError("--dev manage is REVIEW [DEV_MODE] by VALIDATOR with a shadow_action")
        forced_codes = [c for c in self.reason_codes if c in C.FORCED_CODES]
        if forced_codes and (a != C.ACTION_EXIT or self.forced_by not in forced_codes):
            raise ValueError("a forced code makes the action EXIT with forced_by set to it")
        if self.forced_by is not None:
            forced_exit = a == C.ACTION_EXIT and self.forced_by in self.reason_codes
            dev_shadow = dev and self.shadow_action == C.ACTION_EXIT
            if not (forced_exit or dev_shadow):
                raise ValueError("forced_by needs a forced EXIT or a --dev REVIEW with shadow_action EXIT")
        disabled = C.DISCRETIONARY_DISABLED in self.reason_codes
        if disabled and (a != C.ACTION_HOLD or self.shadow_action is None):
            raise ValueError("DISCRETIONARY_DISABLED is a HOLD that records the shadow_action")
        if self.shadow_action is not None and not (dev or (a == C.ACTION_HOLD and disabled)):
            raise ValueError("shadow_action only for --dev REVIEW or HOLD with DISCRETIONARY_DISABLED")
        if self.degraded != C.plan_degraded(C.MODE_MANAGE, a, self.reason_codes, self.warnings):
            raise ValueError("invariant 9: degraded must equal contract.plan_degraded(...)")
        _check_plan_id(self)
        return self


class SwingSettleSummary(BaseModel):
    model_config = _MODEL_CONFIG
    schema_version: Literal[C.SCHEMA_VERSIONS]
    pipeline: Literal[C.PIPELINE]
    mode: Literal[C.MODE_SETTLE]
    as_of: AwareDatetime
    settled: int = Field(ge=0)
    still_pending: int = Field(ge=0)
    voided: int = Field(ge=0)
    errors: int = Field(ge=0)
    run_id: str = Field(pattern=C.RUN_ID_RE.pattern)
    code_version: str


class SwingBacktestSummary(BaseModel):
    """The ``SWING_BACKTEST_JSON:`` line of ``swing_main.py backtest`` (§6.6, ruling R-34):
    the run's identity, its cell counts (run-directory totals) and the path of its summary."""

    model_config = _MODEL_CONFIG
    schema_version: Literal[C.SCHEMA_VERSIONS]
    pipeline: Literal[C.PIPELINE]
    mode: Literal[C.MODE_BACKTEST]
    backtest_id: str = Field(pattern=C.BACKTEST_ID_RE.pattern)
    run_id: str = Field(pattern=C.RUN_ID_RE.pattern)
    tickers: list[str]
    start: date
    end: date
    llm: bool
    cells: dict[str, dict[str, int]]
    summary_path: str
    as_of: AwareDatetime
    code_version: str
    rules_hash: str

    @model_validator(mode="after")
    def _check(self) -> SwingBacktestSummary:
        if not self.tickers or self.tickers != sorted(set(self.tickers)):
            raise ValueError(f"tickers must be non-empty, sorted and distinct: {self.tickers}")
        for ticker in self.tickers:
            C.market_of(ticker)  # ValueError for a ticker outside both market rules
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")
        for variant, counts in self.cells.items():
            if variant not in C.VARIANTS:
                raise ValueError(f"cells key {variant!r} is not a variant")
            if set(counts) != set(C.BACKTEST_CELL_COUNTS) or min(counts.values()) < 0:
                raise ValueError(f"cells[{variant!r}] must count {C.BACKTEST_CELL_COUNTS} >= 0")
        if not Path(self.summary_path).is_absolute():
            raise ValueError(f"summary_path {self.summary_path!r} is not absolute")
        return self


# --- hashing, envelopes and constructors --------------------------------------------------------


def plan_id_for(payload: Mapping[str, Any]) -> str:
    """Return "sw1-" + sha256(canonical_json(payload minus the excluded fields))[:16].

    Excluded: plan_id, run_id, generated_at, code_version (C.PLAN_ID_EXCLUDED_FIELDS).
    """
    body = {k: v for k, v in payload.items() if k not in C.PLAN_ID_EXCLUDED_FIELDS}
    digest = hashlib.sha256(C.canonical_json(body).encode("ascii")).hexdigest()
    return C.PLAN_ID_PREFIX + digest[:16]


def _finalize(model_cls: type[BaseModel], payload: Mapping[str, Any]) -> Any:
    if "plan_id" in payload:
        raise ValueError("the payload must not carry plan_id; finalize computes it")
    body = copy.deepcopy(dict(payload))
    try:
        body["plan_id"] = plan_id_for(body)
    except TypeError as exc:
        raise ValueError(f"the payload is not JSON-native: {exc}") from exc
    model = model_cls.model_validate(body)
    if C.canonical_json(model.model_dump(mode="json")) != C.canonical_json(body):
        raise ValueError("the payload is not canonical: the model's JSON dump differs from it")
    return model


def finalize_entry_plan(payload: Mapping[str, Any]) -> SwingEntryPlan:
    """Add plan_id, validate, and require the JSON dump to equal the payload (else ValueError)."""
    return _finalize(SwingEntryPlan, payload)


def finalize_manage_plan(payload: Mapping[str, Any]) -> SwingManagePlan:
    """Same contract as ``finalize_entry_plan`` for manage plans."""
    return _finalize(SwingManagePlan, payload)


def _datetime_json(t: datetime) -> str:
    """The exact text pydantic emits for an aware datetime (UTC renders as Z, unlike isoformat)."""
    if t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"a timezone-aware datetime is required, got {t!r}")
    return _DATETIME_JSON.dump_python(t, mode="json")


def _common_envelope(*, mode: str, run_id: str, ticker: str, trade_date: date, signal_date: date,
                     generated_at: datetime, stale_after: datetime, market: str,
                     sources: Mapping[str, str]) -> dict:
    return {
        "schema_version": C.SCHEMA_VERSION,
        "pipeline": C.PIPELINE,
        "mode": mode,
        "run_id": run_id,
        "code_version": C.CODE_VERSION,
        "ticker": ticker,
        "market": market,
        "currency": C.currency_of(market),
        "trade_date": trade_date.isoformat(),
        "signal_date": signal_date.isoformat(),
        "generated_at": _datetime_json(generated_at),
        "stale_after": _datetime_json(stale_after),
        "rules_version": RULES_VERSION,
        "rules_hash": rules_hash(),
        "sources": dict(sources),
    }


def entry_envelope(*, run_id: str, ticker: str, trade_date: date, signal_date: date,
                   generated_at: datetime, long_term_holding: bool,
                   sources: Mapping[str, str]) -> dict:
    market = C.market_of(ticker)
    env = _common_envelope(
        mode=C.MODE_ENTRY, run_id=run_id, ticker=ticker, trade_date=trade_date,
        signal_date=signal_date, generated_at=generated_at,
        stale_after=entry_stale_after(signal_date, market), market=market, sources=sources,
    )
    env["long_term_holding"] = bool(long_term_holding)
    return env


def build_entry_plan(envelope: Mapping[str, Any], *, action: str, decided_by: str,
                     reason_codes: Sequence[str], warnings: Sequence[str],
                     market_ref: Mapping | None = None, bracket: Mapping | None = None,
                     shadow: Mapping | None = None, setup_score: int | None = None) -> SwingEntryPlan:
    """The only constructor of entry plans: ENTER copies ``bracket`` to the top level; a shadow
    NO_TRADE carries ``shadow`` and copies its bracket_id/setup/rr_net to the top level."""
    payload = copy.deepcopy(dict(envelope))
    payload.update({
        "action": action,
        "decided_by": decided_by,
        "reason_codes": list(reason_codes),
        "warnings": C.ordered_warnings(warnings),
        "degraded": C.plan_degraded(C.MODE_ENTRY, action, reason_codes, warnings),
        "setup": None, "setup_score": None, "bracket_id": None, "rr_net": None,
        "entry": None, "stop": None, "target": None, "exit_rules": None, "sizing": None,
        "market_ref": copy.deepcopy(dict(market_ref)) if market_ref is not None else None,
        "shadow": None,
    })
    if bracket is not None:
        missing = [k for k in PLAN_BRACKET_KEYS if k not in bracket]
        if missing:
            raise ValueError(f"bracket is missing {missing}")
        payload.update({k: copy.deepcopy(bracket[k]) for k in PLAN_BRACKET_KEYS})
        payload["setup_score"] = setup_score
    if shadow is not None:
        payload["shadow"] = copy.deepcopy(dict(shadow))
        payload.update({k: shadow[k] for k in ("bracket_id", "setup", "rr_net")})
        payload["setup_score"] = setup_score
    return finalize_entry_plan(payload)


def manage_envelope(*, run_id: str, ticker: str, trade_date: date, signal_date: date,
                    generated_at: datetime, sources: Mapping[str, str], position_id: str,
                    entry_plan_id: str, position_snapshot_sha: str,
                    previous_stop_price: int | float, exit_before: date | None) -> dict:
    market = C.market_of(ticker)
    env = _common_envelope(
        mode=C.MODE_MANAGE, run_id=run_id, ticker=ticker, trade_date=trade_date,
        signal_date=signal_date, generated_at=generated_at,
        stale_after=manage_stale_after(signal_date, market), market=market, sources=sources,
    )
    env.update({
        "position_id": position_id,
        "entry_plan_id": entry_plan_id,
        "position_snapshot_sha": position_snapshot_sha,
        "previous_stop_price": previous_stop_price,
        "exit_before": exit_before.isoformat() if exit_before is not None else None,
    })
    return env


def build_manage_plan(envelope: Mapping[str, Any], *, action: str, decided_by: str,
                      reason_codes: Sequence[str], warnings: Sequence[str],
                      forced_by: str | None = None, execution: str | None = None,
                      sell_pct_of_remaining: int | None = None,
                      new_stop_price: int | float | None = None,
                      shadow_action: str | None = None) -> SwingManagePlan:
    payload = copy.deepcopy(dict(envelope))
    payload.update({
        "action": action,
        "decided_by": decided_by,
        "reason_codes": list(reason_codes),
        "warnings": C.ordered_warnings(warnings),
        "degraded": C.plan_degraded(C.MODE_MANAGE, action, reason_codes, warnings),
        "forced_by": forced_by,
        "execution": execution,
        "sell_pct_of_remaining": sell_pct_of_remaining,
        "new_stop_price": new_stop_price,
        "shadow_action": shadow_action,
    })
    return finalize_manage_plan(payload)


def build_settle_summary(*, as_of: datetime, settled: int, still_pending: int, voided: int,
                         errors: int, run_id: str) -> SwingSettleSummary:
    return SwingSettleSummary.model_validate({
        "schema_version": C.SCHEMA_VERSION,
        "pipeline": C.PIPELINE,
        "mode": C.MODE_SETTLE,
        "as_of": as_of,
        "settled": settled,
        "still_pending": still_pending,
        "voided": voided,
        "errors": errors,
        "run_id": run_id,
        "code_version": C.CODE_VERSION,
    })


def build_backtest_summary(*, backtest_id: str, run_id: str, tickers: Sequence[str], start: date,
                           end: date, llm: bool, cells: Mapping[str, Mapping[str, int]],
                           summary_path: str, as_of: datetime) -> SwingBacktestSummary:
    """The only constructor of the backtest line's payload (fills the envelope fields)."""
    return SwingBacktestSummary.model_validate({
        "schema_version": C.SCHEMA_VERSION,
        "pipeline": C.PIPELINE,
        "mode": C.MODE_BACKTEST,
        "backtest_id": backtest_id,
        "run_id": run_id,
        "tickers": list(tickers),
        "start": start,
        "end": end,
        "llm": llm,
        "cells": {variant: dict(counts) for variant, counts in cells.items()},
        "summary_path": summary_path,
        "as_of": as_of,
        "code_version": C.CODE_VERSION,
        "rules_hash": rules_hash(),
    })
