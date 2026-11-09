"""Breakout (BO) and pullback (PB) setup detectors (spec §3.7).

Pure functions over an indicator frame (``indicators.compute_indicators``) evaluated at
its last row t. Every condition is evaluated (no short-circuit) so a rejected setup
carries all of its reasons; every condition value lands in ``SetupHit.evidence``.
Entry and structure-stop prices are Decimal tick arithmetic on ``to_dec``-quantized
floats (§3.8 rounding policy: trigger ``tick_up``, limit/stops ``floor_tick``).
"""

from __future__ import annotations

import dataclasses
import math
from decimal import Decimal

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.quant.indicators import confirmed_pivots
from tradingagents.swing.quant.rs import setup_score
from tradingagents.swing.quant.ticks import D, floor_tick, tick_size, tick_up
from tradingagents.swing.quant.types import EntryCandidate, SetupHit, StructureStop
from tradingagents.swing.rules import RULES

REJECT_TREND = "TREND"
REJECT_NEAR_HIGH = "NEAR_HIGH"
REJECT_COMPRESSION = "COMPRESSION"
REJECT_EXTENDED = "EXTENDED"
REJECT_BELOW_52W = "BELOW_52W"
REJECT_RS_WEAK = "RS_WEAK"
REJECT_RS_NOT_STRONG = "RS_NOT_STRONG_RESTRICTED"
REJECT_REJECTION_DAY = "BO_REJECTION_DAY"
REJECT_NO_RECENT_HIGH = "NO_RECENT_HIGH"
REJECT_HIGH_TOO_RECENT = "HIGH_BAR_TOO_RECENT"
REJECT_DEPTH = "DEPTH"
REJECT_SUPPORT = "SUPPORT"
REJECT_VOLUME = "VOLUME"
REJECT_RSI = "RSI"
REJECT_INSUFFICIENT = "INSUFFICIENT_DATA"

ENTRY_E1 = "E1"
ENTRY_E2 = "E2"
STOP_PIVOT_LOW = "PIVOT_LOW"
STOP_LL10 = "LL10"
STOP_PULLBACK_LOW = "PULLBACK_LOW"

_BO_INPUTS = (
    "Close",
    "High",
    "atr14",
    "sma20",
    "sma50",
    "sma200",
    "sma50_slope10",
    "hh20_incl",
    "hh20_prev",
    "hh250",
    "ll10",
    "range10_atr",
    "ext_ema10_atr",
    "clv",
)
_PB_INPUTS = (
    "Close",
    "High",
    "Low",
    "atr14",
    "sma20",
    "sma50",
    "sma200",
    "sma50_slope10",
    "ema10",
    "hh15",
    "hh250",
    "range10_atr",
    "ext_ema10_atr",
    "adv20_shares",
    "rsi14",
)


def structure_buffer(atr: Decimal, level: Decimal, market: str) -> Decimal:
    """max(0.2·ATR, 2 ticks at the level) — the gap between a structure low and its stop."""
    return max(
        D(RULES.structure_stop_buffer_atr) * D(atr),
        RULES.structure_stop_buffer_ticks * tick_size(D(level), market),
    )


def _row_values(ind: pd.DataFrame, names: tuple[str, ...]) -> dict[str, float] | None:
    if len(ind) == 0:
        return None
    row = ind.iloc[-1]
    values = {n: float(row[n]) for n in names}
    if any(math.isnan(v) for v in values.values()) or values["atr14"] <= 0:
        return None
    return values


def _rs_reasons(rs_state: str, regime_gate: str) -> list[str]:
    reasons = []
    if rs_state == C.RS_WEAK:
        reasons.append(REJECT_RS_WEAK)
    if regime_gate == C.GATE_RESTRICTED and rs_state != C.RS_STRONG:
        reasons.append(REJECT_RS_NOT_STRONG)
    return reasons


def _stop_limit_entry(trigger_base: float, atr: Decimal, market: str) -> EntryCandidate:
    trigger = tick_up(D(trigger_base), market)
    limit = max(trigger, floor_tick(trigger + D(RULES.entry_cap_atr) * atr, market))
    return EntryCandidate(label=ENTRY_E1, kind=C.ENTRY_BUY_STOP_LIMIT, trigger=trigger, limit=limit)


def _structure_stop(label: str, level: float, atr: Decimal, market: str) -> StructureStop:
    lvl = D(level)
    return StructureStop(
        label=label, level=lvl, price=floor_tick(lvl - structure_buffer(atr, lvl, market), market)
    )


def _score(v: dict[str, float], rs_state: str, regime_gate: str) -> int:
    return setup_score(
        rs=rs_state,
        gate=regime_gate,
        range10_atr=v["range10_atr"],
        ext_ema10_atr=v["ext_ema10_atr"],
        close=v["Close"],
        hh250=v["hh250"],
    )


def detect_breakout(
    ind: pd.DataFrame, *, market: str, rs_state: str, regime_gate: str
) -> tuple[SetupHit | None, list[str]]:
    v = _row_values(ind, _BO_INPUTS)
    if v is None:
        return None, [REJECT_INSUFFICIENT]
    c, atr_f = v["Close"], v["atr14"]
    near_high = (v["hh20_incl"] - c) / atr_f
    frac_52w = c / v["hh250"]
    rejection_day = (
        v["High"] > v["hh20_prev"] and c < v["hh20_prev"] and v["clv"] <= RULES.bo_rejection_clv_max
    )
    reasons = []
    if not (c > v["sma50"] > v["sma200"] and v["sma50_slope10"] > 0):
        reasons.append(REJECT_TREND)
    if not (0 <= near_high <= RULES.bo_near_high_atr):
        reasons.append(REJECT_NEAR_HIGH)
    if not v["range10_atr"] <= RULES.bo_range10_atr_max:
        reasons.append(REJECT_COMPRESSION)
    if not v["ext_ema10_atr"] <= RULES.bo_ext_ema10_atr_max:
        reasons.append(REJECT_EXTENDED)
    if not c >= RULES.bo_min_frac_52w_high * v["hh250"]:
        reasons.append(REJECT_BELOW_52W)
    reasons.extend(_rs_reasons(rs_state, regime_gate))
    if rejection_day:
        reasons.append(REJECT_REJECTION_DAY)
    if reasons:
        return None, reasons

    atr = D(atr_f)
    t = len(ind) - 1
    _, pivot_lows = confirmed_pivots(ind)
    lo_bound = t - (RULES.bo_structure_pivot_lookback - 1)
    recent_lows = [i for i in pivot_lows if lo_bound <= i <= t - RULES.pivot_fractal_bars]
    stops = []
    if recent_lows:
        stops.append(
            _structure_stop(STOP_PIVOT_LOW, float(ind["Low"].iloc[max(recent_lows)]), atr, market)
        )
    stops.append(_structure_stop(STOP_LL10, v["ll10"], atr, market))
    evidence = {
        "close": c,
        "atr14": atr_f,
        "sma20": v["sma20"],
        "sma50": v["sma50"],
        "sma200": v["sma200"],
        "slope": v["sma50_slope10"],
        "near_high_atr": near_high,
        "range10_atr": v["range10_atr"],
        "ext_ema10_atr": v["ext_ema10_atr"],
        "frac_52w": frac_52w,
        "rs_state": rs_state,
        "regime_gate": regime_gate,
        "rejection_day": bool(rejection_day),
    }
    hit = SetupHit(
        setup_id=C.SETUP_IDS[0],
        kind=C.SETUP_BREAKOUT,
        time_stop=RULES.time_stop_sessions[C.SETUP_BREAKOUT],
        entries=(_stop_limit_entry(v["hh20_incl"], atr, market),),
        structure_stops=tuple(stops),
        invalidation=floor_tick(D(v["hh20_incl"]) - D(RULES.bo_invalidation_atr) * atr, market),
        score=_score(v, rs_state, regime_gate),
        evidence=evidence,
    )
    return hit, []


def _recent_high_bar(ind: pd.DataFrame) -> int | None:
    """Most recent index j in [t − 14, t] whose High equals the 60-session high at j."""
    high = ind["High"]
    window_max = high.rolling(RULES.pb_high_window, min_periods=RULES.pb_high_window).max()
    t = len(ind) - 1
    for j in range(t, max(t - (RULES.pb_recent_high_lookback - 1), 0) - 1, -1):
        if not math.isnan(window_max.iloc[j]) and high.iloc[j] == window_max.iloc[j]:
            return j
    return None


def detect_pullback(
    ind: pd.DataFrame, *, market: str, rs_state: str, regime_gate: str, entry_kinds: tuple[str, ...]
) -> tuple[SetupHit | None, list[str]]:
    v = _row_values(ind, _PB_INPUTS)
    if v is None or len(ind) < 2 or math.isnan(float(ind["Low"].iloc[-2])):
        return None, [REJECT_INSUFFICIENT]
    c, atr_f = v["Close"], v["atr14"]
    t = len(ind) - 1
    ma_top = max(v["ema10"], v["sma20"])
    depth = (v["hh15"] - c) / atr_f
    support_ok = c >= v["sma50"] and min(v["Low"], float(ind["Low"].iloc[-2])) <= (
        ma_top + RULES.pb_ma_touch_atr * atr_f
    )
    reasons = []
    if not (v["sma20"] > v["sma50"] > v["sma200"] and v["sma50_slope10"] > 0):
        reasons.append(REJECT_TREND)
    j = _recent_high_bar(ind)
    pullback_volume = math.nan
    if j is None:
        reasons.append(REJECT_NO_RECENT_HIGH)
    elif j >= t - 1:
        reasons.append(REJECT_HIGH_TOO_RECENT)
    else:
        pullback_volume = float(ind["Volume"].iloc[j + 1 : t].mean())
    if not (RULES.pb_depth_atr[0] <= depth <= RULES.pb_depth_atr[1]):
        reasons.append(REJECT_DEPTH)
    if not support_ok:
        reasons.append(REJECT_SUPPORT)
    if j is not None and j < t - 1 and not pullback_volume <= v["adv20_shares"]:
        reasons.append(REJECT_VOLUME)
    if not (RULES.pb_rsi14[0] <= v["rsi14"] <= RULES.pb_rsi14[1]):
        reasons.append(REJECT_RSI)
    reasons.extend(_rs_reasons(rs_state, regime_gate))
    if reasons:
        return None, reasons

    atr = D(atr_f)
    entries = [_stop_limit_entry(v["High"], atr, market)]
    e2_limit = floor_tick(D(ma_top), market)
    if (
        C.ENTRY_LIMIT in entry_kinds
        and e2_limit <= D(c) - D(RULES.limit_entry_min_below_close_atr) * atr
    ):
        entries.append(
            EntryCandidate(label=ENTRY_E2, kind=C.ENTRY_LIMIT, trigger=None, limit=e2_limit)
        )
    pullback_low = float(ind["Low"].iloc[j + 1 : t + 1].min())
    evidence = {
        "close": c,
        "atr14": atr_f,
        "sma20": v["sma20"],
        "sma50": v["sma50"],
        "sma200": v["sma200"],
        "slope": v["sma50_slope10"],
        "range10_atr": v["range10_atr"],
        "ext_ema10_atr": v["ext_ema10_atr"],
        "rs_state": rs_state,
        "regime_gate": regime_gate,
        "high_bar_offset": t - j,
        "depth_atr": depth,
        "support_ok": bool(support_ok),
        "pullback_volume": pullback_volume,
        "adv20_shares": v["adv20_shares"],
        "rsi14": v["rsi14"],
    }
    hit = SetupHit(
        setup_id=C.SETUP_IDS[0],
        kind=C.SETUP_PULLBACK,
        time_stop=RULES.time_stop_sessions[C.SETUP_PULLBACK],
        entries=tuple(entries),
        structure_stops=(_structure_stop(STOP_PULLBACK_LOW, pullback_low, atr, market),),
        invalidation=floor_tick(D(v["sma50"]), market),
        score=_score(v, rs_state, regime_gate),
        evidence=evidence,
    )
    return hit, []


def detect_setups(
    ind: pd.DataFrame, *, market: str, rs_state: str, regime_gate: str, entry_kinds: tuple[str, ...]
) -> tuple[list[SetupHit], dict[str, tuple[str, ...]]]:
    """BO first, then PB; ids S1, S2 in detection order; reasons for every kind not detected."""
    found: list[SetupHit] = []
    rejected: dict[str, tuple[str, ...]] = {}
    detections = (
        (
            C.SETUP_BREAKOUT,
            detect_breakout(ind, market=market, rs_state=rs_state, regime_gate=regime_gate),
        ),
        (
            C.SETUP_PULLBACK,
            detect_pullback(
                ind,
                market=market,
                rs_state=rs_state,
                regime_gate=regime_gate,
                entry_kinds=entry_kinds,
            ),
        ),
    )
    for kind, (hit, reasons) in detections:
        if hit is None:
            rejected[kind] = tuple(reasons)
        elif len(found) < RULES.max_setups:
            found.append(dataclasses.replace(hit, setup_id=C.SETUP_IDS[len(found)]))
    return found, rejected
