"""Bracket candidates, the ranked B1–B6 menu and the emitted plan sub-models (spec §3.9, §3.12, §5.3).

The sole producer of plan numbers: the validator copies what ``plan_bracket`` returns
and never recomputes a price. Everything is Decimal arithmetic; floats enter only
through ``ticks.to_dec`` (quantized to 1E-8), so float noise such as an ATR of
``2.2000000000000455`` cannot push a floor across a tick boundary.

Candidate rules (§3.9): E = limit (worst fill); ATR stops ``floor_tick(E − m·ATR)``;
resistances above E are confirmed pivot highs (120 sessions), hh55 and hh250 (never
hh15); target ``T = min(floor_tick(nearest resistance − 0.1·ATR), floor_tick(E + 1.5·ATR·√ts))``;
``rr_net = (T − E − c)/(E − S + c)`` with the single cost ``c = c_ceil(E)``;
``risk_per_share = E − S + c`` exactly.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

from tradingagents.swing import contract as C
from tradingagents.swing.quant.ticks import D, c_ceil, floor_tick, money_out, price_out
from tradingagents.swing.quant.types import (
    Bracket,
    EntryCandidate,
    GateContext,
    GateResult,
    SetupHit,
)
from tradingagents.swing.rules import RULES

_CENT = Decimal("0.01")


def resistances_above(
    limit: Decimal, *, pivot_highs: Sequence[Decimal], hh55: Decimal, hh250: Decimal
) -> list[Decimal]:
    """Distinct resistance levels strictly above ``limit``, ascending (hh15 is never one)."""
    lim = D(limit)
    levels = {D(p) for p in pivot_highs} | {D(hh55), D(hh250)}
    return sorted(x for x in levels if x > lim)


def horizon_cap(limit: Decimal, atr: Decimal, time_stop: int) -> Decimal:
    """``limit + target_horizon_k·ATR·√time_stop`` (unrounded)."""
    return D(limit) + D(RULES.target_horizon_k) * D(atr) * Decimal(time_stop).sqrt()


def target_for(
    limit: Decimal, atr: Decimal, time_stop: int, resistances: Sequence[Decimal], market: str
) -> tuple[Decimal, str]:
    cap = floor_tick(horizon_cap(limit, atr, time_stop), market)
    if not resistances:
        return cap, C.TARGET_HORIZON_CAP
    nearest = min(D(r) for r in resistances)
    res_target = floor_tick(nearest - D(RULES.target_resistance_buffer_atr) * D(atr), market)
    if res_target <= cap:
        return res_target, C.TARGET_RESISTANCE
    return cap, C.TARGET_HORIZON_CAP


def rr_net_exact(limit: Decimal, stop: Decimal, target: Decimal, c: Decimal) -> Decimal:
    """The single R:R definition: ``(T − E − c)/(E − S + c)`` (gate value, unrounded)."""
    lim, c_ = D(limit), D(c)
    return (D(target) - lim - c_) / (lim - D(stop) + c_)


def floor_rr(x: Decimal) -> float:
    return float(D(x).quantize(_CENT, ROUND_FLOOR))


def stop_candidates(
    setup: SetupHit, entry: EntryCandidate, atr: Decimal, market: str
) -> list[tuple[Decimal, str]]:
    """ATR stops from the limit (1.0, 1.5) then structure stops below the limit; duplicates skipped."""
    out: list[tuple[Decimal, str]] = []
    seen: set[Decimal] = set()
    limit = D(entry.limit)
    for m in RULES.atr_stop_multiples:
        price = floor_tick(limit - D(m) * D(atr), market)
        if price not in seen:
            seen.add(price)
            out.append((price, C.STOP_BASIS_BY_MULTIPLE[m]))
    for s in setup.structure_stops:
        if s.price < limit and s.price not in seen:
            seen.add(s.price)
            out.append((s.price, C.STOP_STRUCTURE))
    return out


def enumerate_candidates(
    setups: Sequence[SetupHit],
    *,
    atr: Decimal,
    market: str,
    pivot_highs: Sequence[Decimal],
    hh55: Decimal,
    hh250: Decimal,
    exit_before_by_ts: Mapping[int, tuple[date | None, str | None]],
) -> list[Bracket]:
    """Every setup × entry × stop, in that order (``order`` = enumeration index)."""
    atr_d = D(atr)
    cost = RULES.cost_bps_roundtrip[market]
    out: list[Bracket] = []
    for setup in setups:
        exit_before, exit_reason = exit_before_by_ts.get(setup.time_stop, (None, None))
        for entry in setup.entries:
            limit = D(entry.limit)
            c = c_ceil(limit, cost, market)
            target, target_basis = target_for(
                limit,
                atr_d,
                setup.time_stop,
                resistances_above(limit, pivot_highs=pivot_highs, hh55=hh55, hh250=hh250),
                market,
            )
            for stop, basis in stop_candidates(setup, entry, atr_d, market):
                out.append(
                    Bracket(
                        bracket_id=None,
                        order=len(out),
                        setup_id=setup.setup_id,
                        setup=setup.kind,
                        entry_label=entry.label,
                        entry_kind=entry.kind,
                        trigger=None if entry.trigger is None else D(entry.trigger),
                        limit=limit,
                        stop=stop,
                        stop_basis=basis,
                        stop_atr_multiple=((limit - stop) / atr_d).quantize(_CENT, ROUND_HALF_EVEN),
                        target=target,
                        target_basis=target_basis,
                        c_ceil=c,
                        risk_per_share=limit - stop + c,
                        rr_net_exact=rr_net_exact(limit, stop, target, c),
                        time_stop=setup.time_stop,
                        exit_before=exit_before,
                        exit_before_reason=exit_reason,
                        invalidation_close_below=(
                            setup.invalidation
                            if setup.invalidation is not None and setup.invalidation > stop
                            else None
                        ),
                        setup_score=setup.score,
                    )
                )
    return out


def rank_menu(candidates: Sequence[Bracket], results: Sequence[GateResult]) -> list[Bracket]:
    """Passing candidates by rr desc, stop multiple asc, score desc, order asc; ids B1..B6."""
    passing = [b for b, r in zip(candidates, results, strict=True) if r.passed]
    passing.sort(key=lambda b: (-b.rr_net_exact, b.stop_atr_multiple, -b.setup_score, b.order))
    top = passing[: RULES.max_brackets_shown]
    return [b.with_id(C.BRACKET_IDS[i]) for i, b in enumerate(top)]


def build_menu(
    setups: Sequence[SetupHit],
    *,
    atr: Decimal,
    market: str,
    pivot_highs: Sequence[Decimal],
    hh55: Decimal,
    hh250: Decimal,
    exit_before_by_ts: Mapping[int, tuple[date | None, str | None]],
    ctx: GateContext,
    check: Callable[[Bracket, GateContext], GateResult],
) -> tuple[list[Bracket], list[dict]]:
    """(menu, audit rows): every candidate is gate-checked and kept with its codes (§3.9)."""
    candidates = enumerate_candidates(
        setups,
        atr=atr,
        market=market,
        pivot_highs=pivot_highs,
        hh55=hh55,
        hh250=hh250,
        exit_before_by_ts=exit_before_by_ts,
    )
    results = [check(b, ctx) for b in candidates]
    audit = [
        b.to_state(market) | {"codes": list(r.codes)}
        for b, r in zip(candidates, results, strict=True)
    ]
    return rank_menu(candidates, results), audit


def _gap(value: float) -> Decimal:
    if value is None or math.isnan(value) or value <= 0:
        return Decimal(0)
    return D(value)


def sizing_for(b: Bracket, *, tier: str, market: str, gap_p99_adverse: float) -> dict:
    """§3.12 sizing parameters (TA never emits a quantity)."""
    risk_bps = RULES.risk_bps[tier]
    stop_pct = (b.limit - b.stop) / b.limit
    raw = D(RULES.gap_loss_multiple) * risk_bps / max(stop_pct, _gap(gap_p99_adverse))
    max_position = max(1, min(RULES.max_position_bps, int(raw.to_integral_value(ROUND_FLOOR))))
    return {
        "tier": tier,
        "risk_bps_of_sleeve": risk_bps,
        "max_position_bps_of_sleeve": max_position,
        "max_adv_participation_bps": RULES.max_adv_participation_bps,
        "risk_per_share": money_out(b.risk_per_share, market),
        "cost_bps_roundtrip": RULES.cost_bps_roundtrip[market],
    }


def _opt_price(p: Decimal | None, market: str) -> int | float | None:
    return None if p is None else price_out(p, market)


def plan_bracket(
    b: Bracket, *, market: str, tier: str, exit_at_close: bool | None, gap_p99_adverse: float
) -> dict:
    """The ``schemas.PLAN_BRACKET_KEYS`` dict for an ENTER bracket or a shadow (§5.3 mapping)."""
    stop_limit = b.entry_kind == C.ENTRY_BUY_STOP_LIMIT
    limit = price_out(b.limit, market)
    stop = price_out(b.stop, market)
    return {
        "bracket_id": b.bracket_id,
        "setup": b.setup,
        "entry": {
            "kind": b.entry_kind,
            "trigger_price": _opt_price(b.trigger, market),
            "limit_price": limit,
            "cancel_if_open_above": limit if stop_limit else None,
            "cancel_if_open_at_or_below": stop,
            "valid_sessions": RULES.valid_sessions,
            "arm_rule": C.ARM_AFTER_OFFICIAL_OPEN,
        },
        "stop": {
            "price": stop,
            "basis": b.stop_basis,
            "atr_multiple": float(b.stop_atr_multiple),
            "execution": C.STOP_EXEC_MARKET_ON_TOUCH,
        },
        "target": {"price": price_out(b.target, market), "basis": b.target_basis},
        "exit_rules": {
            "time_stop_sessions": b.time_stop,
            "time_exit_execution": (
                C.TIME_EXIT_NEXT_OPEN if exit_at_close is False else C.TIME_EXIT_CLOSING_AUCTION
            ),
            "exit_before": None if b.exit_before is None else b.exit_before.isoformat(),
            "exit_before_reason": b.exit_before_reason,
            "invalidation_close_below": _opt_price(b.invalidation_close_below, market),
            "min_hold_sessions": RULES.min_hold_sessions,
        },
        "sizing": sizing_for(b, tier=tier, market=market, gap_p99_adverse=gap_p99_adverse),
        "rr_net": b.rr_net,
    }
