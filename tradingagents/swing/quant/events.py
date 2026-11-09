"""Blocking events, holding-window membership and ``exit_before`` (spec §3.6).

US earnings come from Yahoo (confirmed dates, BMO/AMC timing); KR provisional
earnings are estimated from the issuer's own DART filing lags. An event only sets
``exit_before`` when its reaction date falls inside the bracket's holding window
``[s1, s1 + time_stop + slack]`` (weekday projection). Unknown dates warn and
reduce the tier; they never block (decision Q5).

``EarningsRow`` (``dataflows.swing_yahoo``) and ``DartFiling`` (``dataflows.swing_dart``)
are duck-typed; this module never imports dataflows at runtime.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from tradingagents.swing import contract as C
from tradingagents.swing.quant.kr_signals import EARNINGS, classify_dart
from tradingagents.swing.quant.sessions import (
    ET,
    KST,
    holding_window,
    is_nyse_holiday,
    last_confirmed_weekday,
    next_weekday,
    prev_weekday,
    weekdays_between,
)
from tradingagents.swing.quant.types import EventItem
from tradingagents.swing.rules import RULES

if TYPE_CHECKING:
    from tradingagents.dataflows.swing_dart import DartFiling
    from tradingagents.dataflows.swing_yahoo import EarningsRow

BMO, AMC, UNKNOWN_TIMING = C.EARNINGS_TIMINGS
CONFIRMED, ESTIMATED = C.EVENT_CONFIDENCES
_BARS, _INDEX_BARS, _KR_QUOTE, _KR_FLOW, _KR_NOTICES, SOURCE_DART, _NEWS, _EARNINGS_KEY = (
    C.SOURCE_KEYS
)
SOURCE_YAHOO = "yahoo"
BASIS_HISTORY = "history"
BASIS_FALLBACK = "fallback"

_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def quarter_end_on_or_before(d: date) -> date:
    for month, day in reversed(_QUARTER_ENDS):
        q = date(d.year, month, day)
        if q <= d:
            return q
    return date(d.year - 1, 12, 31)


def quarter_end_before(d: date) -> date:
    """Most recent quarter end strictly before ``d``."""
    return quarter_end_on_or_before(d - timedelta(days=1))


def next_quarter_end(q: date) -> date:
    """The quarter end after ``q`` (``q`` itself need not be a quarter end)."""
    for month, day in _QUARTER_ENDS:
        nxt = date(q.year, month, day)
        if nxt > q:
            return nxt
    return date(q.year + 1, 3, 31)


def us_reaction_date(row: EarningsRow) -> date:
    """BMO and UNKNOWN react the same ET day (conservative); AMC reacts the next weekday."""
    day = row.when.astimezone(ET).date()
    return next_weekday(day) if row.timing == AMC else day


def us_signal_cutoff(as_of: datetime) -> date:
    """The US session the bars at ``as_of`` already contain: the last confirmed weekday,
    stepped back over NYSE full-day holidays (the §3.2 US expected-session rule)."""
    d = last_confirmed_weekday(as_of, C.MARKET_US)
    while is_nyse_holiday(d):
        d = prev_weekday(d)
    return d


def us_earnings_events(
    rows: Sequence[EarningsRow], *, as_of: datetime, source_ok: bool
) -> tuple[list[EventItem], bool]:
    """Blocking events for every report whose reaction date is after the US signal session.

    "Future" is judged on the reaction date, not on ``when < as_of``: a run at 23:00 KST
    (10:00 ET) already sees today's 06:00 ET BMO report and yesterday's AMC report as past,
    yet both react on the first session of the bracket and must block it.
    Returns ``(events, unknown)``; ``unknown`` when the source failed or no such report exists.
    """
    if not source_ok:
        return [], True
    cutoff = us_signal_cutoff(as_of)
    events = []
    for row in sorted(rows, key=lambda r: r.when):
        reaction = us_reaction_date(row)
        if reaction <= cutoff:
            continue
        events.append(
            EventItem(
                kind=C.EXIT_BEFORE_EARNINGS,
                date_local=row.when.astimezone(ET).date(),
                reaction_date=reaction,
                source=SOURCE_YAHOO,
                confidence=CONFIRMED,
                blocking=True,
            )
        )
    return events, not events


@dataclass(frozen=True)
class KrEarningsEstimate:
    target_quarter: date | None
    window: tuple[date, date] | None
    reaction_date: date | None
    started: bool
    unknown: bool
    basis: str | None


_UNKNOWN_ESTIMATE = KrEarningsEstimate(None, None, None, False, True, None)


def kr_earnings_estimate(
    filings: Sequence[DartFiling], *, as_of: datetime, signal_date: date, source_ok: bool
) -> KrEarningsEstimate:
    """§3.6 KR provisional-earnings window estimate from the issuer's own filing lags."""
    if not source_ok:
        return _UNKNOWN_ESTIMATE
    as_of_date = as_of.astimezone(KST).date()
    earnings = sorted(
        (
            f
            for f in filings
            if f.rcept_dt <= as_of_date and classify_dart(f.report_nm, f.rm) == EARNINGS
        ),
        key=lambda f: f.rcept_dt,
    )
    lags: dict[date, int] = {}
    for f in earnings:  # ascending, so the first filing seen per quarter is its earliest
        q = quarter_end_before(f.rcept_dt)
        lags.setdefault(q, (f.rcept_dt - q).days)
    q0 = quarter_end_on_or_before(as_of_date)
    target = next_quarter_end(q0) if q0 in lags else q0
    pad = timedelta(days=RULES.kr_earnings_window_pad_days)
    recent_from = as_of_date - timedelta(days=RULES.kr_earnings_recent_report_days)
    if len(lags) >= RULES.kr_earnings_min_history:
        window = (
            target + timedelta(days=min(lags.values())) - pad,
            target + timedelta(days=max(lags.values())) + pad,
        )
        basis = BASIS_HISTORY
    elif earnings and earnings[-1].rcept_dt >= recent_from:
        r = earnings[-1].rcept_dt
        centre = r + timedelta(days=RULES.kr_earnings_fallback_days)
        tol = timedelta(days=RULES.kr_earnings_fallback_tol_days)
        window = (centre - tol, centre + tol)
        basis = BASIS_FALLBACK
    else:
        return KrEarningsEstimate(target, None, None, False, True, None)
    start, end = window
    if target == q0 and end < signal_date:
        # the unreported quarter's window passed without a filing: estimate failed
        return KrEarningsEstimate(target, window, None, False, True, basis)
    started = start <= signal_date <= end
    reaction = next_weekday(signal_date) if started else start
    return KrEarningsEstimate(target, window, reaction, started, False, basis)


def kr_earnings_events(est: KrEarningsEstimate) -> list[EventItem]:
    if est.unknown or est.window is None or est.reaction_date is None:
        return []
    return [
        EventItem(
            kind=C.EXIT_BEFORE_EARNINGS_WINDOW_EST,
            date_local=est.window[0],
            reaction_date=est.reaction_date,
            source=SOURCE_DART,
            confidence=ESTIMATED,
            blocking=True,
        )
    ]


def in_holding_window(d: date, signal_date: date, time_stop: int) -> bool:
    s1, end = holding_window(signal_date, time_stop)
    return s1 <= d <= end


def exit_before_for(
    events: Sequence[EventItem], *, signal_date: date, time_stop: int
) -> tuple[date | None, str | None]:
    """Earliest reaction date of a blocking event inside the holding window, with its kind."""
    inside = [
        e
        for e in events
        if e.blocking and in_holding_window(e.reaction_date, signal_date, time_stop)
    ]
    if not inside:
        return None, None
    first = min(inside, key=lambda e: e.reaction_date)
    return first.reaction_date, first.kind


def event_too_close(exit_before: date | None, *, signal_date: date, started: bool) -> bool:
    """Blocks when the KR window already started or fewer than ``min_hold_sessions`` weekdays fit."""
    if started:
        return True
    if exit_before is None:
        return False
    return weekdays_between(next_weekday(signal_date), exit_before) < RULES.min_hold_sessions
