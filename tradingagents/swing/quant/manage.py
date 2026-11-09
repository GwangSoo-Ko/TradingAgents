"""MANAGE arithmetic (spec §3.14): the entry plan's numbers, held sessions, R multiples and the
``exit_before`` update. Pure functions over the stored ENTER payload, the confirmed frames and
the position; the builder calls them (an exception there is ``QUANT_ERROR``) and the Manage
Pre-Check only compares their results.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import pandas as pd

from tradingagents.swing.evaluate import R_QUANTUM
from tradingagents.swing.quant import sessions, ticks
from tradingagents.swing.quant.types import EventItem


@dataclass(frozen=True)
class PlanFacts:
    """The numbers of one stored ENTER payload that MANAGE reads (spec:1262-1270)."""

    plan_id: str
    market: str
    signal_date: date
    limit: Decimal
    initial_stop: Decimal
    target: Decimal
    time_stop: int
    invalidation: Decimal | None
    exit_before: date | None
    risk_per_share: Decimal
    cost_bps: int
    c: Decimal

    @classmethod
    def from_plan(cls, plan: Mapping[str, Any]) -> PlanFacts:
        """Recover ``c`` as ``R - (limit - stop)``; a value other than ``c_ceil`` is an error."""
        market = plan["market"]
        rules, sizing = plan["exit_rules"], plan["sizing"]
        limit = ticks.D(plan["entry"]["limit_price"])
        stop = ticks.D(plan["stop"]["price"])
        risk = ticks.D(sizing["risk_per_share"])
        cost = int(sizing["cost_bps_roundtrip"])
        c = risk - (limit - stop)
        expected = ticks.c_ceil(limit, cost, market)
        if c != expected:
            raise ValueError(f"entry plan {plan['plan_id']}: R - (limit - stop) = {c} != c_ceil "
                             f"{expected}")
        inv = rules["invalidation_close_below"]
        eb = rules["exit_before"]
        return cls(
            plan_id=plan["plan_id"], market=market,
            signal_date=date.fromisoformat(plan["signal_date"]), limit=limit, initial_stop=stop,
            target=ticks.D(plan["target"]["price"]), time_stop=int(rules["time_stop_sessions"]),
            invalidation=None if inv is None else ticks.D(inv),
            exit_before=None if eb is None else date.fromisoformat(eb),
            risk_per_share=risk, cost_bps=cost, c=c,
        )

    @property
    def window_end(self) -> date:
        return sessions.holding_window(self.signal_date, self.time_stop)[1]


def sessions_held(index_frame: pd.DataFrame, fill_date: date, signal_date: date) -> int:
    """Index sessions ``d`` with ``fill_date <= d <= signal_date`` (0 before the fill)."""
    return sum(1 for d in sessions.session_dates(index_frame) if fill_date <= d <= signal_date)


def r_units(amount: Decimal, risk_per_share: Decimal) -> float:
    """``amount / R`` at ``evaluate.R_QUANTUM`` (4 dp), half-even -- settle's R rounding."""
    return float((amount / risk_per_share).quantize(R_QUANTUM, rounding=ROUND_HALF_EVEN))


def r_multiple(price: Decimal, *, base: Decimal, c: Decimal, risk_per_share: Decimal) -> float:
    """``(price - base - c) / R``: the R of a position filled at ``base`` (spec:1268)."""
    return r_units(price - base - c, risk_per_share)


def excursions(stock_frame: pd.DataFrame, *, fill_date: date, signal_date: date, fill: Decimal,
               c: Decimal, risk_per_share: Decimal) -> tuple[float | None, float | None]:
    """(MFE, MAE) in R over the sessions after the fill plus the fill bar's close (never its
    range: the fill time inside that bar is unknown); (None, None) without the fill bar or with
    a non-finite value."""
    dates = sessions.session_dates(stock_frame)
    if fill_date not in dates:
        return None, None
    fill_close = float(stock_frame["Close"].iloc[dates.index(fill_date)])
    after = [i for i, d in enumerate(dates) if fill_date < d <= signal_date]
    highs = [float(stock_frame["High"].iloc[i]) for i in after] + [fill_close]
    lows = [float(stock_frame["Low"].iloc[i]) for i in after] + [fill_close]
    if not all(math.isfinite(x) for x in (*highs, *lows)):
        return None, None
    hi, lo = ticks.D(max(highs)), ticks.D(min(lows))
    return (r_multiple(hi, base=fill, c=c, risk_per_share=risk_per_share),
            r_multiple(lo, base=fill, c=c, risk_per_share=risk_per_share))


def existing_exit_before(position: Mapping[str, Any]) -> date | None:
    """E0: the earliest of the book's ``exit_before`` and the entry plan's (spec:1293)."""
    known = [position.get("exit_before"),
             position["entry_plan"]["exit_rules"]["exit_before"]]
    dates = [date.fromisoformat(d) for d in known if d is not None]
    return min(dates) if dates else None


def next_blocking_reaction(events: Sequence[EventItem], *, after: date,
                           until: date) -> date | None:
    """The earliest reaction date of a blocking event with ``after < d <= until``."""
    inside = [e.reaction_date for e in events if e.blocking and after < e.reaction_date <= until]
    return min(inside) if inside else None


def exit_before_update(candidate: date | None, *, signal_date: date,
                       existing: date | None) -> tuple[date | None, bool]:
    """(exit_before, unavoidable) after a candidate reaction date (spec:1294-1296).

    Only a new, earlier date moves ``exit_before``; a new date on or before the next weekday
    cannot be exited before (the next open is the first chance) and keeps ``existing`` with
    ``EVENT_UNAVOIDABLE``.
    """
    if candidate is None or (existing is not None and candidate >= existing):
        return existing, False
    if candidate <= sessions.next_weekday(signal_date):
        return existing, True
    return candidate, False
