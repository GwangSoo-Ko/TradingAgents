"""Session clocks, weekday projection and argv date parsing (spec §3.2, §5.3, §5.4, §2.8).

P0 subset: no bars are read. Every time is built with ``zoneinfo`` (Asia/Seoul,
America/New_York); nothing depends on the process TZ, and naive datetimes are
refused. ``parse_date_arg`` follows ``main._iso_date`` (8 ASCII digits ->
``%Y%m%d``, else ISO) but only accepts ``YYYY-MM-DD`` in the ISO branch so
Python 3.10 and 3.11+ agree on every input; ``parse_aware_iso`` pads the
fraction to 6 digits because 3.10's ``fromisoformat`` reads only 3 or 6.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.rules import RULES

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
MARKET_TZ = {C.MARKET_KR: KST, C.MARKET_US: ET}
MARKET_OPEN = {C.MARKET_KR: time(9, 0), C.MARKET_US: time(9, 30)}
MARKET_CLOSE = {C.MARKET_KR: time(15, 30), C.MARKET_US: time(16, 0)}
# KRX feed boundaries (design §5.3, C1, C2; market structure, outside SwingRules). From
# KRX_EXTENDED_AFTER_HOURS_START the after-hours trading runs to KR_AFTER_HOURS_END; the regular
# session's bars stop at KR_REGULAR_SESSION_END and a late-close day's closing-price session at
# KR_CLOSING_PRICE_SESSION_END.
KRX_EXTENDED_AFTER_HOURS_START = date(2026, 9, 14)
KR_REGULAR_SESSION_END = time(15, 40)
KR_CLOSING_PRICE_SESSION_END = time(16, 0)
KR_AFTER_HOURS_END = time(20, 0)
ISO_AWARE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$", re.ASCII
)
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
BASIC_DATE_RE = re.compile(r"^[0-9]{8}$")
# The earliest argv DATE a run accepts (runner._resolve_date, DATE_INVALID before it). Earlier
# dates have no swing meaning (no bars) and break the clocks: Asia/Seoul is LMT +08:27:52 before
# 1908 and had DST in 1987-88, and year 1 overflows US-time conversions.
EARLIEST_RUN_DATE = date(1990, 1, 1)

_END_OF_DAY = time(23, 59, 59)


def _market(market: str) -> str:
    if market not in C.MARKETS:
        raise ValueError(f"market must be one of {C.MARKETS}, got {market!r}")
    return market


def _require_aware(t: datetime) -> datetime:
    if not isinstance(t, datetime) or t.tzinfo is None or t.utcoffset() is None:
        raise ValueError(f"a timezone-aware datetime is required, got {t!r}")
    return t


def settle_buffer(market: str) -> timedelta:
    minutes = {C.MARKET_KR: RULES.kr_settle_buffer_min, C.MARKET_US: RULES.us_settle_buffer_min}
    return timedelta(minutes=minutes[_market(market)])


def confirm_time(d: date, market: str) -> datetime:
    """When session d counts as confirmed: exchange close + settle buffer, exchange-local."""
    m = _market(market)
    return datetime.combine(d, MARKET_CLOSE[m], tzinfo=MARKET_TZ[m]) + settle_buffer(m)


def is_weekday(d: date) -> bool:
    return d.weekday() < 5


def next_weekday(d: date) -> date:
    """The first weekday strictly after d."""
    nxt = d + timedelta(days=1)
    while not is_weekday(nxt):
        nxt += timedelta(days=1)
    return nxt


def prev_weekday(d: date) -> date:
    """The last weekday strictly before d."""
    prv = d - timedelta(days=1)
    while not is_weekday(prv):
        prv -= timedelta(days=1)
    return prv


def add_weekdays(d: date, n: int) -> date:
    """n >= 0 steps of next_weekday; n == 0 returns d unchanged."""
    if n < 0:
        raise ValueError(f"n must be >= 0, got {n}")
    for _ in range(n):
        d = next_weekday(d)
    return d


def weekdays_between(start: date, end_exclusive: date) -> int:
    """Weekdays in [start, end_exclusive); 0 when end_exclusive <= start."""
    count = 0
    d = start
    while d < end_exclusive:
        count += is_weekday(d)
        d += timedelta(days=1)
    return count


def last_confirmed_weekday(as_of: datetime, market: str) -> date:
    """The most recent weekday d with confirm_time(d, market) <= as_of (the §3.2 projection)."""
    m = _market(market)
    _require_aware(as_of)
    d = as_of.astimezone(MARKET_TZ[m]).date()
    while not is_weekday(d) or confirm_time(d, m) > as_of:
        d -= timedelta(days=1)
    return d


def entry_stale_after(signal_date: date, market: str) -> datetime:
    """(signal_date + RULES.stale_after_days days) at 23:59:59 exchange-local (§5.3)."""
    m = _market(market)
    day = signal_date + timedelta(days=RULES.stale_after_days)
    return datetime.combine(day, _END_OF_DAY, tzinfo=MARKET_TZ[m])


def first_session_open(signal_date: date, market: str) -> datetime:
    """The next weekday after signal_date at the official open, exchange-local."""
    m = _market(market)
    return datetime.combine(next_weekday(signal_date), MARKET_OPEN[m], tzinfo=MARKET_TZ[m])


def manage_stale_after(signal_date: date, market: str) -> datetime:
    """MANAGE plans expire at the next session's official open (§5.4)."""
    return first_session_open(signal_date, market)


def historical_as_of(d: date) -> datetime:
    """``d`` at RULES.historical_run_time_kst ("21:30") in KST (§2.8 step 6)."""
    run_time = datetime.strptime(RULES.historical_run_time_kst, "%H:%M").time()
    return datetime.combine(d, run_time, tzinfo=KST)


def kst_date(t: datetime) -> date:
    return _require_aware(t).astimezone(KST).date()


def parse_date_arg(value: str) -> date:
    """``YYYYMMDD`` or ``YYYY-MM-DD`` (ASCII digits only), a real calendar date; else ValueError."""
    if not isinstance(value, str):
        raise ValueError(f"date must be a string, got {value!r}")
    if BASIC_DATE_RE.fullmatch(value):
        return datetime.strptime(value, "%Y%m%d").date()
    if ISO_DATE_RE.fullmatch(value):
        return date.fromisoformat(value)
    raise ValueError(f"date must be YYYYMMDD or YYYY-MM-DD, got {value!r}")


def parse_aware_iso(text: str) -> datetime:
    """An ISO-8601 datetime with seconds and an explicit offset (or Z); else ValueError."""
    if not isinstance(text, str) or not ISO_AWARE_RE.fullmatch(text):
        raise ValueError(f"expected an ISO-8601 datetime with an offset, got {text!r}")
    if text.endswith("Z"):
        body, offset = text[:-1], "+00:00"
    else:
        body, offset = text[:-6], text[-6:]
    if "." in body:
        head, fraction = body.split(".")
        body = f"{head}.{fraction.ljust(6, '0')}"
    return datetime.fromisoformat(body + offset)


# --- P1: confirmed bars, expected last session, NYSE table, holding window (§3.2, §3.6) ---

# NYSE full-day closures 2026–2027 (observed dates). Only used to tell a holiday from a
# delayed feed when projecting the expected last US session; never a trading calendar.
NYSE_FULL_DAY_HOLIDAYS = frozenset({
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
})
NYSE_TABLE_START = date(2026, 1, 1)
NYSE_TABLE_END = date(2027, 12, 31)


def session_dates(frame: pd.DataFrame) -> list[date]:
    """The frame's index as ``date`` objects (exchange-local wall dates)."""
    return [stamp.date() for stamp in frame.index]


def confirmed_frame(frame: pd.DataFrame, market: str, as_of: datetime) -> pd.DataFrame:
    """Rows whose session is confirmed at ``as_of``: ``confirm_time(d) ≤ as_of``.

    Drops a live partial bar of an open session and any row after ``as_of``.
    """
    keep = [confirm_time(d, market) <= as_of for d in session_dates(frame)]
    return frame.loc[keep]


def prev_session(dates: Sequence[date], d: date) -> date | None:
    """The element of the sorted ``dates`` just before ``d`` (None when there is none)."""
    i = bisect_left(dates, d)
    return dates[i - 1] if i > 0 else None


def is_nyse_holiday(d: date) -> bool:
    return d in NYSE_FULL_DAY_HOLIDAYS


def us_calendar_warnings(as_of: datetime) -> tuple[str, ...]:
    """EXPIRED once the projected US session passes the table; EXPIRING within 60 days of its end."""
    if last_confirmed_weekday(as_of, C.MARKET_US) > NYSE_TABLE_END:
        return (C.CALENDAR_TABLE_EXPIRED,)
    expiring_from = NYSE_TABLE_END - timedelta(days=RULES.calendar_expiring_warn_days)
    if as_of.astimezone(ET).date() >= expiring_from:
        return (C.CALENDAR_TABLE_EXPIRING,)
    return ()


def expected_last_session(market: str, as_of: datetime, *, realtime: bool,
                          local_traded_at: datetime | None,
                          index_frame: pd.DataFrame | None) -> tuple[date | None, tuple[str, ...]]:
    """The session the bars must contain at ``as_of`` (§3.2 table) and calendar warnings.

    KR realtime: Naver ``localTradedAt``'s KST date. KR historical: the last confirmed
    index session. US: the last confirmed weekday, stepping back over NYSE holidays
    while the table covers the date (after the table ends a missing weekday is stale).
    """
    if market == C.MARKET_KR:
        if realtime:
            if local_traded_at is None:
                return None, ()
            return local_traded_at.astimezone(KST).date(), ()
        if index_frame is None:
            return None, ()
        confirmed = confirmed_frame(index_frame, market, as_of)
        if confirmed.empty:
            return None, ()
        return session_dates(confirmed)[-1], ()
    d = last_confirmed_weekday(as_of, C.MARKET_US)
    while d <= NYSE_TABLE_END and is_nyse_holiday(d):
        d = prev_weekday(d)
    return d, us_calendar_warnings(as_of)


def holding_window(signal_date: date, time_stop: int) -> tuple[date, date]:
    """``(s1, s1 + (time_stop + holiday slack) weekdays)`` with ``s1`` the first session after D."""
    s1 = next_weekday(signal_date)
    return s1, add_weekdays(s1, time_stop + RULES.event_window_holiday_slack_weekdays)
