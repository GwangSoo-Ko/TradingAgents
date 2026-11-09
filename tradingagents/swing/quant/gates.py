"""The single bracket gate (``check_bracket``, §3.11), the Pre-Gate (``pregate``, §3.10) and the
Manage Pre-Check (``manage_precheck``, §3.14).

``check_bracket_ctx`` is the only bracket gate. It runs three times with the same
code: when the menu is built (precheck, ``menu_ids=None``), at the Risk Gate node and
in the validator re-check. A failure at the last two is a bug signal, so every failing
result is ``degraded``. Both gates evaluate every rule (no short-circuit) and return
codes in contract order (``RG_CODES`` / ``REASON_CODES``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING

from tradingagents.swing import contract as C
from tradingagents.swing.quant import manage
from tradingagents.swing.quant.brackets import horizon_cap, rr_net_exact
from tradingagents.swing.quant.kr_signals import CROSSCHECK_OUT_OF_BAND, NOTICE_HALT_KEYWORD
from tradingagents.swing.quant.sessions import kst_date, next_weekday, weekdays_between
from tradingagents.swing.quant.ticks import D, c_ceil, is_on_tick, n_ticks_up
from tradingagents.swing.quant.types import (
    Bracket,
    GateContext,
    GateResult,
    KrFacts,
    ManagePrecheck,
    QuantSnapshot,
)
from tradingagents.swing.rules import RULES

if TYPE_CHECKING:
    from tradingagents.swing.book import SwingBookInput

TIER_FLAG_KEYS = ("regime_restricted", "long_term_holding", "earnings_unknown", "warn_designation")
US_EQUITY_QUOTE_TYPE = "EQUITY"
_TIER_WARNING = {
    "regime_restricted": C.TIER_REDUCED_REGIME,
    "long_term_holding": C.TIER_REDUCED_LONG_TERM,
    "earnings_unknown": C.TIER_REDUCED_EARNINGS_UNKNOWN,
    "warn_designation": C.TIER_REDUCED_WARN_DESIGNATION,
}


def _ordered(codes: set[str], order: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(c for c in order if c in codes)


def source_unverified(q: QuantSnapshot, key: str) -> bool:
    """A KR list source the rules cannot rely on: any status but OK (spec §3.10, §3.14; P3-06).

    A source left ``NOT_USED`` by a build that already failed (``q.quant_error``, the
    QUANT_ERROR path) keeps today's output: the failed build is the one reason.
    """
    status = q.sources.get(key)
    if status == C.SRC_NOT_USED and q.quant_error:
        return False
    return status != C.SRC_OK


def gate_context(q: QuantSnapshot, *, with_menu_ids: bool = True) -> GateContext:
    """The gate's view of a snapshot; ``menu_ids`` None means precheck (RG_UNKNOWN_ID skipped)."""
    if q.levels is None:
        raise ValueError("snapshot has no levels; no bracket can be gate-checked")
    limits = q.limits or {}
    upper, lower = limits.get("day1_upper"), limits.get("day1_lower")
    menu_ids = None
    if with_menu_ids and q.menu is not None:
        menu_ids = frozenset(b["bracket_id"] for b in q.menu)
    return GateContext(
        market=q.market,
        last_close=D(q.levels["close"]),
        atr=D(q.levels["atr14"]),
        day1_upper=None if upper is None else D(upper),
        day1_lower=None if lower is None else D(lower),
        entry_kinds=tuple(q.entry_kinds),
        signal_date=date.fromisoformat(q.signal_date),
        menu_ids=menu_ids,
    )


def check_bracket_ctx(b: Bracket, ctx: GateContext) -> GateResult:
    m = ctx.market
    atr = ctx.atr
    limit, stop, target, trigger = D(b.limit), D(b.stop), D(b.target), b.trigger
    stop_limit = b.entry_kind == C.ENTRY_BUY_STOP_LIMIT
    codes: set[str] = set()

    if ctx.menu_ids is not None and b.bracket_id not in ctx.menu_ids:
        codes.add(C.RG_UNKNOWN_ID)
    prices = [limit, stop, target]
    if trigger is not None:
        prices.append(D(trigger))
    if b.invalidation_close_below is not None:
        prices.append(D(b.invalidation_close_below))
    if not all(is_on_tick(p, m) for p in prices):
        codes.add(C.RG_TICK)
    if stop_limit:
        ordered = trigger is not None and stop < D(trigger) <= limit < target
    else:
        ordered = trigger is None and stop < limit < target
    if not ordered:
        codes.add(C.RG_ORDER)
    distance = limit - stop
    window_lo, window_hi = (D(x) for x in RULES.stop_atr_window)
    if not (atr > 0 and window_lo <= distance / atr <= window_hi):
        codes.add(C.RG_STOP_ATR)
    if n_ticks_up(stop, RULES.stop_min_ticks, m) > limit:
        codes.add(C.RG_STOP_TICKS)
    if not (limit > 0 and distance / limit <= D(RULES.stop_pct_max)):
        codes.add(C.RG_STOP_PCT)
    if stop_limit:
        far = (
            trigger is not None
            and atr > 0
            and (D(trigger) - ctx.last_close) / atr > D(RULES.trigger_max_atr)
        )
    else:
        far = atr > 0 and (ctx.last_close - limit) / atr > D(RULES.trigger_max_atr)
    if far:
        codes.add(C.RG_TRIGGER_FAR)
    c = c_ceil(limit, RULES.cost_bps_roundtrip[m], m)
    if distance + c <= 0 or rr_net_exact(limit, stop, target, c) < D(RULES.rr_min_net):
        codes.add(C.RG_RR)
    if b.time_stop <= 0 or target - limit > horizon_cap(limit, atr, b.time_stop) - limit:
        codes.add(C.RG_HORIZON)
    if m == C.MARKET_KR:
        upper, lower = ctx.day1_upper, ctx.day1_lower
        highs = [limit, target] + ([D(trigger)] if trigger is not None else [])
        if upper is None or lower is None or any(p > upper for p in highs) or stop < lower:
            codes.add(C.RG_LIMIT)
    if b.exit_before is not None and (
        weekdays_between(next_weekday(ctx.signal_date), b.exit_before) < RULES.min_hold_sessions
    ):
        codes.add(C.RG_EVENT)
    if not (2 <= b.time_stop <= 10 and b.time_stop == RULES.time_stop_sessions.get(b.setup)):
        codes.add(C.RG_TIME_STOP)
    if b.entry_kind not in ctx.entry_kinds:
        codes.add(C.RG_ENTRY_KIND)

    ordered_codes = _ordered(codes, C.RG_CODES)
    return GateResult(passed=not ordered_codes, codes=ordered_codes, degraded=bool(ordered_codes))


def check_bracket(b: Bracket, q: QuantSnapshot, book: SwingBookInput | None = None) -> GateResult:
    """The only bracket gate (precheck, Risk Gate node, validator re-check). ``book`` is unused:
    the effective entry kinds already live in ``q.entry_kinds`` (§3.10)."""
    return check_bracket_ctx(b, gate_context(q))


def _quote_predates_signal(q: QuantSnapshot) -> bool:
    """A realtime Naver quote older than the signal session (spec §3.1; ruling C-9).

    The expected session follows the quote, so an old quote can still name a session inside
    the bars: its status is then not this session's. A newer quote is DATA_STALE already, and
    a historical run carries no ``localTradedAt``.
    """
    lta = None if q.kr is None else q.kr.local_traded_at
    if lta is None or not q.signal_date:
        return False
    return kst_date(datetime.fromisoformat(lta)) < date.fromisoformat(q.signal_date)


def pregate(q: QuantSnapshot, book: SwingBookInput | None, flags: C.RunFlags) -> GateResult:
    """§3.10 Pre-Gate: every rule evaluated, codes in REASON_CODES order."""
    codes: set[str] = set()
    warnings = list(q.warnings)
    kr = q.kr if q.market == C.MARKET_KR else None
    data = q.data

    if q.quant_error:
        codes.add(C.QUANT_ERROR)
    if not (data.stock_ok and data.index_ok):
        codes.add(C.DATA_UNAVAILABLE)
    bars_ok = data.stock_ok and data.index_ok and not q.quant_error
    if bars_ok:
        if data.stale:
            codes.add(C.DATA_STALE)
        if data.bar_nan:
            codes.add(C.BAR_NAN)
        if data.history_sessions < RULES.min_history_sessions:
            codes.add(C.DATA_INSUFFICIENT)
        if data.unevaluable:  # non-finite analysis inputs: a data defect, not a judgment
            codes.add(C.DATA_UNAVAILABLE)
        if kr is not None and kr.price_verified is False:
            codes.add(C.PRICE_UNVERIFIED)

    if q.market == C.MARKET_KR:
        if kr is None or not kr.status_verified or _quote_predates_signal(q):
            codes.add(C.KR_STATUS_UNVERIFIED)
        if source_unverified(q, "kr_notices"):
            codes.add(C.NOTICES_UNVERIFIED)
        if source_unverified(q, "dart"):
            codes.add(C.DISCLOSURES_UNVERIFIED)
    elif q.instrument_quote_type is None:
        codes.add(C.INSTRUMENT_UNVERIFIED)

    if kr is not None:
        if kr.unsupported_instrument is True:
            codes.add(C.UNSUPPORTED_INSTRUMENT)
        if kr.halted is True or kr.halt_notice:
            codes.add(C.TRADING_HALTED)
        if (
            any(k != NOTICE_HALT_KEYWORD for k in kr.active_designations)
            or kr.long_term_designations
        ):
            codes.add(C.ALERT_DESIGNATED)
        if kr.landmine_recent:
            codes.add(C.LANDMINE_DISCLOSURE)
        if kr.corp_action_recent:
            codes.add(C.CORP_ACTION_PENDING)
    elif q.instrument_quote_type is not None and q.instrument_quote_type != US_EQUITY_QUOTE_TYPE:
        codes.add(C.UNSUPPORTED_INSTRUMENT)
    if q.zero_volume_last_bar is True:
        codes.add(C.TRADING_HALTED)
    if q.surge_proxy is True:
        codes.add(C.ALERT_DESIGNATED)

    data_valid = (
        bars_ok
        and not data.stale
        and not data.bar_nan
        and data.history_sessions >= RULES.min_history_sessions
        and not data.unevaluable
    )
    if data_valid:
        if kr is not None and kr.ref_price_in_window:
            codes.add(C.REF_PRICE_EVENT)
        if kr is not None and (q.limits or {}).get("locked"):
            codes.add(C.LIMIT_LOCKED)
        liq = q.liquidity
        adv = None if liq is None else liq["adv20_value"]
        if adv is None or not math.isfinite(adv):
            codes.add(C.DATA_UNAVAILABLE)  # ILLIQUID is judged on finite liquidity only
        elif adv < RULES.adv_floor[q.market] or liq["zero_volume_days"] > 0:
            codes.add(C.ILLIQUID)
        if not q.price_floor_ok:
            codes.add(C.PRICE_FLOOR)
        if q.regime is not None and q.regime["gate"] == C.GATE_CLOSED:
            codes.add(C.REGIME_OFF)
        if q.event_too_close:
            codes.add(C.EVENT_TOO_CLOSE)
        if not q.setups:
            codes.add(C.NO_SETUP)
        elif not q.menu:
            codes.add(C.NO_VALID_BRACKET)

    if book is not None:
        if any(p.ticker == q.ticker for p in book.positions):
            codes.add(C.ALREADY_IN_SWING)
        if any(w.ticker == q.ticker for w in book.working_entries):
            codes.add(C.ENTRY_PENDING)
        if len(book.positions) + len(book.working_entries) >= book.sleeve.max_positions:
            codes.add(C.SLEEVE_FULL)
        if book.sleeve.open_risk_bps + RULES.risk_bps[C.TIER_STANDARD] > book.sleeve.max_heat_bps:
            codes.add(C.HEAT_FULL)
        sub = not book.sleeve.sub_ledger_enforced
        exe = not book.capabilities.intraday_stop or not set(book.capabilities.entry_kinds) & set(
            C.ENTRY_KINDS
        )
        if C.is_executable(flags, q.market, RULES.live_markets):
            if sub:
                codes.add(C.SUB_LEDGER_REQUIRED)
            if exe:
                codes.add(C.EXECUTION_UNSUPPORTED)
        elif sub or exe:
            warnings.append(C.CAPABILITY_NOT_DECLARED)

    ordered_codes = _ordered(codes, C.REASON_CODES)
    ordered_warnings = tuple(C.ordered_warnings(warnings))
    tier_flags = {
        "regime_restricted": q.regime is not None and q.regime["gate"] == C.GATE_RESTRICTED,
        "long_term_holding": bool(q.long_term_holding),
        "earnings_unknown": bool(q.earnings_unknown),
        "warn_designation": bool(kr is not None and kr.warn_designation),
    }
    degraded = bool(ordered_codes) and C.plan_degraded(
        C.MODE_ENTRY, C.ACTION_NO_TRADE, ordered_codes, ordered_warnings
    )
    return GateResult(
        passed=not ordered_codes,
        codes=ordered_codes,
        warnings=ordered_warnings,
        flags=tier_flags,
        degraded=degraded,
    )


def quant_tier(pregate_flags: Mapping[str, bool]) -> tuple[str, tuple[str, ...]]:
    """Quant-only tier from the four forced-reduction facts quant knows (§3.12)."""
    active = [k for k in TIER_FLAG_KEYS if pregate_flags.get(k)]
    tier = C.TIER_REDUCED if active else C.TIER_STANDARD
    return tier, tuple(C.ordered_warnings(_TIER_WARNING[k] for k in active))


# --- MANAGE Pre-Check (§3.14 steps 1-3) ---------------------------------------------------

MANAGE_DATA_WARNINGS = (C.EARNINGS_DATE_UNKNOWN, C.CALENDAR_TABLE_EXPIRING,
                        C.CALENDAR_TABLE_EXPIRED)
MANAGE_PLAN_WARNINGS = (*MANAGE_DATA_WARNINGS, C.EVENT_UNAVOIDABLE, C.KR_STATUS_UNVERIFIED,
                        C.NOTICES_UNVERIFIED, C.DISCLOSURES_UNVERIFIED)
# The Naver basic values that name an explicit halt (ruling R-65). Empty in P3: no halted name's
# live ``tradeStopType.name`` / ``tradableStatus`` is recorded yet (README P1 probe checklist and
# P3 operator gate). Any value outside the OK pair and these tuples is unverified, never a halt.
KR_BASIC_HALT_STOP_NAMES: tuple[str, ...] = ()
KR_BASIC_HALT_TRADABLE_STATUSES: tuple[str, ...] = ()


def _kr_basic(q: QuantSnapshot) -> tuple[bool, bool]:
    """``(verified, halted)`` of the Naver basic in MANAGE (spec §3.1, rulings R-19, R-65).

    Verified: a quote not older than the signal session (``localTradedAt``'s KST date; a newer
    one means the bars lag, which is DATA_STALE) whose two raw status fields are the OK pair or
    a recorded halt value. Halted: verified and a recorded halt value. A missing field, an older
    quote or any other value is unverified and never a halt.
    """
    kr = q.kr
    if kr is None or not kr.status_verified or kr.local_traded_at is None:
        return False, False
    if kst_date(datetime.fromisoformat(kr.local_traded_at)) < date.fromisoformat(q.signal_date):
        return False, False
    if kr.trade_stop_name is None or kr.tradable_status is None:
        return False, False
    halted = (kr.trade_stop_name in KR_BASIC_HALT_STOP_NAMES
              or kr.tradable_status in KR_BASIC_HALT_TRADABLE_STATUSES)
    return kr.halted is False or halted, halted


def _manage_warnings(q: QuantSnapshot, basic_verified: bool) -> list[str]:
    warnings = [w for w in q.warnings if w in MANAGE_DATA_WARNINGS]
    if q.market == C.MARKET_KR:
        if not basic_verified:
            warnings.append(C.KR_STATUS_UNVERIFIED)
        if source_unverified(q, "kr_notices"):
            warnings.append(C.NOTICES_UNVERIFIED)
        if source_unverified(q, "dart"):
            warnings.append(C.DISCLOSURES_UNVERIFIED)
    return warnings


def _band_only(kr: KrFacts | None, codes: set[str]) -> bool:
    """The signal bar's KRX band test is the only failing verification (spec §3.14; C-3): the
    cross-check and the tick history passed and no other data code fired."""
    return (codes == {C.PRICE_UNVERIFIED} and kr is not None and kr.in_band is False
            and kr.crosscheck_detail == CROSSCHECK_OUT_OF_BAND)


def manage_precheck(q: QuantSnapshot, position: Mapping) -> ManagePrecheck:
    """Verify the data, then the forced rules, then ``exit_before`` (§12.4 #14; R-15 … R-23)."""
    facts, data = q.manage, q.data
    kr = q.kr if q.market == C.MARKET_KR else None
    e0 = manage.existing_exit_before(position)
    basic_verified, basic_halted = _kr_basic(q)  # the Naver basic is read once per precheck (K14)
    warnings = _manage_warnings(q, basic_verified)
    codes: set[str] = set()
    if q.quant_error or facts is None:
        codes.add(C.QUANT_ERROR)
    if not (data.stock_ok and data.index_ok):
        codes.add(C.DATA_UNAVAILABLE)
    if data.stock_ok and data.index_ok and C.QUANT_ERROR not in codes:
        if data.stale:
            codes.add(C.DATA_STALE)
        if data.bar_nan or facts["close"] is None or not facts["index_close_finite"]:
            codes.add(C.BAR_NAN)
        if kr is not None and kr.price_verified is not True:
            codes.add(C.PRICE_UNVERIFIED)
        if facts["sessions_held"] != position["sessions_held"]:
            codes.add(C.SESSIONS_MISMATCH)
    ordered_warnings = tuple(C.ordered_warnings(warnings))
    band_only = _band_only(kr, codes)
    if codes and not band_only:
        return ManagePrecheck(False, _ordered(codes, C.REASON_CODES), None, (), ordered_warnings, e0)
    plan = position["entry_plan"]
    hits = set()
    if not band_only:  # an out-of-band close decides no price rule (C-3)
        close = D(facts["close"])
        inv = plan["exit_rules"]["invalidation_close_below"]
        if close <= D(position["current_stop"]):
            hits.add(C.STOP_BREACHED)
        if inv is not None and close < D(inv):
            hits.add(C.INVALIDATION_CLOSE)
    if kr is not None and (basic_halted or kr.halt_notice or kr.active_designations
                           or kr.long_term_designations):
        hits.add(C.ALERT_OR_HALT)
    if kr is not None and kr.landmine_recent:
        hits.add(C.LANDMINE)
    if kr is not None and kr.corp_action_recent:
        hits.add(C.CORP_ACTION)
    if facts["sessions_held"] >= int(plan["exit_rules"]["time_stop_sessions"]):
        hits.add(C.TIME_STOP)
    forced = _ordered(hits, C.FORCED_CODES)
    if band_only:  # REVIEW [PRICE_UNVERIFIED], or the first non-price forced EXIT (C-3)
        return ManagePrecheck(False, (C.PRICE_UNVERIFIED,), forced[0] if forced else None,
                              forced, ordered_warnings, e0)
    if forced:
        return ManagePrecheck(True, (), forced[0], forced, ordered_warnings, e0)
    candidate = facts["event_candidate"]
    exit_before, unavoidable = manage.exit_before_update(
        None if candidate is None else date.fromisoformat(candidate),
        signal_date=date.fromisoformat(q.signal_date), existing=e0)
    if unavoidable:
        ordered_warnings = tuple(C.ordered_warnings([*warnings, C.EVENT_UNAVOIDABLE]))
    return ManagePrecheck(True, (), None, (), ordered_warnings, exit_before)
