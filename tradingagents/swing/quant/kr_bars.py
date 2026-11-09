"""KR bar verification against Naver (P4B-2, design §5).

Part 1 (design §5.3, §5.9, §5.14): the Naver reference bar ``R(d)`` of every list session up
to the signal session D -- the regular-session raw O/H/L/C and the KRX whole-day volume, each
column either exact or bounded -- built from the daily list (fetched pages merged with the
stored rows, the fetched row winning), the stored regular bars and the KRX minute bars:

* d < ``KRX_EXTENDED_AFTER_HOURS_START`` (D included, any mode): the list row, exact;
* a halted row (list O = H = L = 0, V = 0): O = H = L = C = the list close, V 0, exact;
* 2026-09-14 <= d < D: a stored or minute regular bar whose open is the list open, whose high
  and low lie inside the list's, and whose close is ``basePrice(d+1)`` (on the eve of a
  tentative event, or when the d+1 row fails its own self-check, the open alone), exact; else
  the list open, the close ``basePrice(d+1)`` (or ``basePrice(d+1) / f`` before an event,
  derived) and the high and low bounded by the list's after-hours high and low. A stored bar
  that differs from tonight's exact minute bar makes the session unverifiable (range);
* D >= 2026-09-14: realtime, the minute regular bar of D whose open is the list open and whose
  high and low lie inside the list's (O/H/L/C exact), or only the list open (unverifiable);
  non-realtime, the list open, a minute or ``basePrice(D+1)`` close and bounds.

The list rows and the aggregated regular bar are self-checked (bar shape, tick shape, the
daily price band of ``basePrice``); a single minute bar is checked only for positive, finite
prices. d+1 is the next session, never the next list row: when a known session (a minute bar's,
or one the caller names) lies between d and the next list row, or the d+1 row fails its own
self-check, ``basePrice(d+1)`` is not d's close (none, unverifiable). ``basePrice`` and
derived closes are exact for reconciling a Yahoo cell but never independent
(``RefBar.independent_close``). Chart values never become prices here.

Part 2 (design §5.2, §5.6): the corporate actions and the indicator frame. ``chart_steps``
finds the tentative events -- a step in the chart-to-list open ratio larger than the chart's
truncation noise -- and ``corporate_events`` confirms each one, in session order: against an
independent eve close, ``basePrice(e)`` must be ``R.C(e-1) x f`` within one tick (``exact``);
without one, the ratio must hold within the noise over ``rules.KR_BARS_CHART_STABLE_ROWS``
usable rows <= D on each side (``chart_stable``). A step after D, a contradiction or too few
rows is ``event_unconfirmed``. A chart that does not cover the list from ``since`` to the cut
bundle's newest session, or (no list row after D) whose last ratio is not 1, is
``chart_unavailable``: an edge it lacks would hide a step. When the chart failed, the stored
events (``stored``) stand only when every list session after the store's ``events_through``
opens at the previous independent close within one tick; else ``chart_unavailable``.
``adjust_frame`` anchors the raw frame at D: each row's prices times the factors of the events
after it and on or before D, its volume divided by them, and ``Adj Close`` the adjusted close
times Yahoo's dividend ratio.

Part 3 (design §5.4, §5.5, §5.7, §5.8): ``verify`` reconciles the confirmed Yahoo frame with the
cut bundle and returns a ``KrBarsResult``, never raising (P-9). A missing bundle, a list that
does not reach ``since`` (``list_incomplete``), a frame that does not end at D, a chart that
lacks a row of the frame's list sessions (unless the stored events are proven) or an
unconfirmable event is the fallback path (the consumer keeps the Yahoo frame). Otherwise each
exact cell replaces a differing Yahoo cell (``OFF_TICK`` when Yahoo's value is no KRX shape, else
``ON_TICK_MISMATCH``; ``SCALED`` on a row Yahoo multiplied by one factor, whose range cells are
divided by it first), a range cell stays inside its bounds or is clipped (``CLIPPED``,
unverified), NaN cells before D and the list sessions Yahoo lacks are filled (``NAN_FILL``,
``MISSING_SESSION``), volumes before D come from the list (``VOLUME``; D's after
``D_VOLUME_FROM_LIST_AFTER``), stored rows and bars that disagree are ``STORED_MISMATCH``, and
Yahoo sessions the list does not cover keep their values (``UNCOVERED``). An entry exists only
for a changed or unverifiable cell (P-28). An unverifiable D keeps its Yahoo values
(``signal_bar_unverified``); the strict window over the last ``RULES.kr_recent_on_tick_sessions``
rows decides ``recent_ok`` (a mid-price High or Low passes only on a confirmed cell).

Dataflows types are imported for type checking only; the builder hands the bundle in.
"""

from __future__ import annotations

import dataclasses
import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, Any

import pandas as pd

from tradingagents.swing import contract as C, rules
from tradingagents.swing.quant import sessions, ticks

if TYPE_CHECKING:
    from tradingagents.dataflows.swing_naver import KrDailyBundle, MinuteBar

OK_SESSION = "ok"
UNVERIFIABLE = "unverifiable"
INDEPENDENT_CLOSE_SOURCES = frozenset({"list", "minute", "stored"})

_ALL = frozenset({"Open", "High", "Low", "Close", "Volume"})
_PRICE_KEYS = ("base_price", "open", "high", "low", "close")
_BAR_KEYS = ("open", "high", "low", "close")
_FACTOR_QUANTUM = Decimal("0.000001")
_SCALED = ("Open", "High", "Low", "Close")


@dataclass(frozen=True)
class RefBar:
    """The Naver reference bar of one session (design §5.3).

    ``exact`` names the columns known exactly; a High or Low outside it lies inside
    ``high_bounds`` / ``low_bounds`` (``(lower, upper)``) when those are set. ``source`` says
    where O/H/L come from and ``close_source`` where C comes from (``None`` without a close).
    """
    session: date
    open: int | None
    high: int | None
    low: int | None
    close: int | None
    volume: int | None
    high_bounds: tuple[int, int] | None
    low_bounds: tuple[int, int] | None
    exact: frozenset[str]
    halted: bool
    base_price: int | None
    status: str
    source: str
    close_source: str | None

    @property
    def independent_close(self) -> bool:
        """The close comes from a source that does not lean on ``basePrice`` (P-21)."""
        return self.close_source in INDEPENDENT_CLOSE_SOURCES


@dataclass(frozen=True)
class _Row:
    """One merged daily-list row (fetched or stored)."""
    session: date
    base_price: int
    open: int
    high: int
    low: int
    close: int
    volume: int

    @property
    def halted(self) -> bool:
        return self.open == 0 and self.high == 0 and self.low == 0 and self.volume == 0


def _kst(at: datetime) -> datetime:
    return at.astimezone(sessions.KST) if at.tzinfo is not None else at


def _store_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _store_day(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _pos(value: Any) -> int | None:
    """``value`` as an int when it is a positive, finite, whole number; else ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0 or value != int(value):
        return None
    return int(value)


def cut_bundle(bundle: KrDailyBundle, *, signal_date: date, realtime: bool) -> KrDailyBundle:
    """``bundle`` without what lies after the signal session D (P-22).

    Realtime keeps the list rows, chart rows and minute bars of sessions <= D; non-realtime
    keeps the list rows and chart rows up to and including the first list session after D (only
    its ``base_price`` is read, and the chart row shows a step on it) and the minute bars <=
    D."""
    rows = bundle.list_rows
    last = signal_date
    if not realtime:
        later = [r.session for r in rows if r.session > signal_date]
        last = min(later) if later else signal_date
    minute = bundle.minute_bars
    if minute is not None:
        minute = tuple(b for b in minute if _kst(b.at).date() <= signal_date)
    chart = bundle.chart_rows
    if chart is not None:
        chart = tuple(c for c in chart if c.session <= last)
    return dataclasses.replace(bundle, list_rows=tuple(r for r in rows if r.session <= last),
                               minute_bars=minute, chart_rows=chart)


def _stored_list_rows(stored: Any) -> dict[date, _Row]:
    out: dict[date, _Row] = {}
    items = stored.get("list_rows") if isinstance(stored, Mapping) else None
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, Mapping):
            continue
        day = _store_day(item.get("session"))
        values = [_store_int(item.get(k)) for k in (*_PRICE_KEYS, "volume")]
        if day is not None and all(v is not None for v in values):
            out[day] = _Row(day, *values)
    return out


def _stored_regular_bars(stored: Any) -> dict[date, tuple[int, int, int, int]]:
    out: dict[date, tuple[int, int, int, int]] = {}
    items = stored.get("regular_bars") if isinstance(stored, Mapping) else None
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, Mapping):
            continue
        day = _store_day(item.get("session"))
        values = [_store_int(item.get(k)) for k in _BAR_KEYS]
        if day is not None and all(v is not None for v in values):
            out[day] = (values[0], values[1], values[2], values[3])
    return out


def _merge(bundle: KrDailyBundle) -> tuple[dict[date, _Row], set[date]]:
    """The stored list rows merged with the fetched ones (the fetched row winning) and the
    sessions whose stored and fetched prices differ (P-24)."""
    rows = _stored_list_rows(bundle.stored)
    mismatched: set[date] = set()
    for r in bundle.list_rows:
        row = _Row(r.session, r.base_price, r.open, r.high, r.low, r.close, r.volume)
        old = rows.get(row.session)
        if old is not None and any(getattr(old, k) != getattr(row, k) for k in _PRICE_KEYS):
            mismatched.add(row.session)
        rows[row.session] = row
    return rows, mismatched


def _merged_rows(bundle: KrDailyBundle, *, signal_date: date,
                 realtime: bool) -> tuple[dict[date, _Row], set[date]]:
    """``_merge`` cut like ``cut_bundle``."""
    rows, mismatched = _merge(bundle)
    later = [d for d in rows if d > signal_date]
    last = signal_date if realtime or not later else min(later)
    return {d: rows[d] for d in sorted(rows) if d <= last}, mismatched


def _limits(base: Any) -> tuple[Decimal, Decimal] | None:
    b = _pos(base)
    if b is None:
        return None
    try:
        return ticks.krx_daily_limits(b)
    except (ArithmeticError, TypeError, ValueError):
        return None


def _shape(value: int, session: date, column: str) -> bool:
    return ticks.kr_price_shape_ok(value, session=session, column=column)


def _in_limits(values: Sequence[int], base: Any) -> bool:
    band = _limits(base)
    return band is not None and all(band[0] <= v <= band[1] for v in values)


def _bar_ok(bar: Sequence[Any], *, session: date, base: Any, check_limits: bool) -> bool:
    """The self-check of a list row or an aggregated regular bar (P-6): positive, finite
    prices; ``H >= max(O, C)`` and ``L <= min(O, C)``; tick shapes; the band of ``base``."""
    values = [_pos(v) for v in bar]
    if any(v is None for v in values):
        return False
    o, h, lo, c = values
    if h < max(o, c) or lo > min(o, c):
        return False
    if not (_shape(o, session, "Open") and _shape(h, session, "High")
            and _shape(lo, session, "Low") and _shape(c, session, "Close")):
        return False
    return not check_limits or _in_limits(values, base)


def _list_row_ok(row: _Row, *, oldest: bool) -> bool:
    """The self-check of a merged list row; the oldest row may be a listing day (no band). A
    halted row checks only its close and ``basePrice``."""
    if _pos(row.base_price) is None or not _shape(row.base_price, row.session, "Close"):
        return False
    if _store_int(row.volume) is None or row.volume < 0:
        return False
    if row.halted:
        close = _pos(row.close)
        if close is None or not _shape(close, row.session, "Close"):
            return False
        return oldest or _in_limits([close], row.base_price)
    return _bar_ok((row.open, row.high, row.low, row.close), session=row.session,
                   base=row.base_price, check_limits=not oldest)


def minute_regular_bar(bars: Sequence[MinuteBar],
                       session: date) -> tuple[int, int, int, int] | None:
    """O/H/L/C of ``session``'s regular session from its KRX minute bars (design §5.3).

    The regular bars are those before ``KR_REGULAR_SESSION_END``: the first open, the highest
    high, the lowest low and the last close. ``None`` when the session has none, when a regular
    or boundary bar has a non-positive or non-finite price, or when a bar in
    [``KR_REGULAR_SESSION_END``, ``KR_CLOSING_PRICE_SESSION_END``) trades away from the regular
    close (a late-close day, C11)."""
    day = sorted((b for b in bars if _kst(b.at).date() == session), key=lambda b: b.at)
    regular = [b for b in day if _kst(b.at).time() < sessions.KR_REGULAR_SESSION_END]
    if not regular:
        return None
    boundary = [b for b in day if sessions.KR_REGULAR_SESSION_END <= _kst(b.at).time()
                < sessions.KR_CLOSING_PRICE_SESSION_END]
    for b in (*regular, *boundary):
        if any(_pos(v) is None for v in (b.open, b.high, b.low, b.close)):
            return None
    close = int(regular[-1].close)
    if any(int(b.high) != close or int(b.low) != close for b in boundary):
        return None
    return (int(regular[0].open), max(int(b.high) for b in regular),
            min(int(b.low) for b in regular), close)


def _derived_close(base: int, factor: Any) -> int | None:
    """The KR tick price nearest ``base / factor`` (a tie goes to the lower), or ``None``."""
    try:
        x = Decimal(base) / Decimal(factor)
        if not x.is_finite() or x <= 0:
            return None
        low, high = ticks.floor_tick(x, C.MARKET_KR), ticks.ceil_tick(x, C.MARKET_KR)
    except (ArithmeticError, TypeError, ValueError):
        return None
    return int(low if x - low <= high - x else high)


class _Session:
    """The inputs of one session's reference bar."""

    def __init__(self, row: _Row, nxt: _Row | None, *, status: str, nxt_ok: bool,
                 oldest: bool, events: Mapping[date, Any]) -> None:
        """``nxt`` is the row of the session right after ``row`` (``None`` when unknown) and
        ``nxt_ok`` whether that row passed its own self-check."""
        self.row, self.nxt, self.status, self.oldest = row, nxt, status, oldest
        self.nxt_ok = nxt is not None and nxt_ok
        self.factor = events.get(nxt.session) if nxt is not None else None

    def bar_ok(self, bar: tuple[int, int, int, int] | None) -> bool:
        """``bar`` passes the aggregate self-check and opens at the list open."""
        return bar is not None and bar[0] == self.row.open and _bar_ok(
            bar, session=self.row.session, base=self.row.base_price,
            check_limits=not self.oldest)

    def inside_list_range(self, bar: tuple[int, int, int, int]) -> bool:
        """``bar``'s high and low lie inside the list row's (positive) high and low, which hold
        every print of the day, after hours included (final review F5)."""
        list_high, list_low = _pos(self.row.high), _pos(self.row.low)
        return (list_high is not None and list_low is not None and bar[1] <= list_high
                and bar[2] >= list_low)

    def exact_bar(self, bar: tuple[int, int, int, int] | None) -> bool:
        """``bar`` is exact for a session before D: its open is the list open, its high and low
        lie inside the list's and its close is ``basePrice(d+1)``; on the eve of a tentative
        event (P-21), or when the d+1 row fails its own self-check, the open alone."""
        if not self.bar_ok(bar) or self.nxt is None or not self.inside_list_range(bar):
            return False
        return self.factor is not None or not self.nxt_ok or bar[3] == self.nxt.base_price

    def next_close(self) -> tuple[int | None, str | None]:
        """The close from the next session's ``basePrice`` (derived before an event); none
        when the next session is unknown or its row fails its own self-check."""
        if self.nxt is None or not self.nxt_ok:
            return None, None
        if self.factor is not None:
            derived = _derived_close(self.nxt.base_price, self.factor)
            return derived, ("derived" if derived is not None else None)
        base = _pos(self.nxt.base_price)
        return base, ("basePrice" if base is not None else None)

    def ref(self, *, open_: int | None, high: int | None, low: int | None, close: int | None,
            exact: frozenset[str], source: str, close_source: str | None, status: str,
            bounds: tuple[tuple[int, int] | None, tuple[int, int] | None] = (None, None),
            volume: int | None = None) -> RefBar:
        row = self.row
        if volume is None and _store_int(row.volume) is not None and row.volume >= 0:
            volume = row.volume
        if volume is None:
            exact = exact - {"Volume"}
        return RefBar(row.session, open_, high, low, close, volume, bounds[0], bounds[1],
                      exact, row.halted, _pos(row.base_price), status, source, close_source)

    def list_exact(self) -> RefBar:
        row = self.row
        o, h, lo, c = (_pos(v) for v in (row.open, row.high, row.low, row.close))
        known = (("Open", o), ("High", h), ("Low", lo), ("Close", c))
        exact = frozenset({"Volume", *(k for k, v in known if v is not None)})
        return self.ref(open_=o, high=h, low=lo, close=c, exact=exact, source="list",
                        close_source="list" if c is not None else None, status=self.status)

    def halted(self) -> RefBar:
        c = _pos(self.row.close)
        exact = _ALL if c is not None else frozenset({"Volume"})
        return self.ref(open_=c, high=c, low=c, close=c, exact=exact, source="list",
                        close_source="list" if c is not None else None, status=self.status,
                        volume=0)

    def exact_ref(self, bar: tuple[int, int, int, int], source: str) -> RefBar:
        o, h, lo, c = bar
        return self.ref(open_=o, high=h, low=lo, close=c, exact=_ALL, source=source,
                        close_source=source, status=self.status)

    def range_ref(self, close: int | None, close_source: str | None, *,
                  status: str | None = None) -> RefBar:
        """The list open, ``close`` and the high and low bounded by the list's high and low;
        ``status`` (default the session's) can only be lowered by the checks here."""
        row = self.row
        o, h, lo = _pos(row.open), _pos(row.high), _pos(row.low)
        status = self.status if status is None else status
        if close is not None and not (_shape(close, row.session, "Close") and (
                self.oldest or _in_limits([close], row.base_price))):
            status = UNVERIFIABLE
        anchors = [v for v in (o, close) if v is not None]
        high_bounds = (max(anchors), h) if anchors and h is not None else None
        low_bounds = (lo, min(anchors)) if anchors and lo is not None else None
        if close is None or any(b is not None and b[0] > b[1]
                                for b in (high_bounds, low_bounds)):
            status = UNVERIFIABLE
        exact = frozenset({"Volume"} | ({"Open"} if o is not None else set())
                          | ({"Close"} if close is not None else set()))
        return self.ref(open_=o, high=None, low=None, close=close, exact=exact, source="list",
                        close_source=close_source, status=status,
                        bounds=(high_bounds, low_bounds))


def _known_sessions(minute: Sequence[MinuteBar],
                    expected: Iterable[date] | None) -> list[date]:
    """The sorted sessions known to have traded: the minute bars' and the caller's."""
    known: set[date] = set()
    for b in minute:
        try:
            known.add(_kst(b.at).date())
        except (AttributeError, TypeError, ValueError):
            continue
    for day in expected or ():
        if isinstance(day, datetime):  # a pd.Timestamp label is a datetime
            day = day.date()
        if isinstance(day, date):
            known.add(day)
    return sorted(known)


def _skips(known: Sequence[date], day: date, nxt: date) -> bool:
    """A known session lies strictly between ``day`` and ``nxt``."""
    i = bisect_right(known, day)
    return i < len(known) and known[i] < nxt


def reference_bars(bundle: KrDailyBundle, *, signal_date: date, realtime: bool,
                   events: Mapping[date, Decimal] | None = None,
                   expected_sessions: Iterable[date] | None = None) -> dict[date, RefBar]:
    """One ``RefBar`` per merged list session <= ``signal_date`` (design §5.3, P-21..P-24).

    ``events`` are the tentative event factors by event session (P4B2-04's ``chart_steps``);
    the eve of one gets a derived close. ``expected_sessions`` (the Yahoo frame's sessions)
    name sessions the list may skip: d+1 is the next session, so a known session between d and
    the next list row leaves d without a ``basePrice(d+1)`` close; the minute bars' sessions
    are always known. The bundle is cut first (``cut_bundle``); a session the list lacks has no
    reference bar."""
    cut = cut_bundle(bundle, signal_date=signal_date, realtime=realtime)
    rows, mismatched = _merged_rows(cut, signal_date=signal_date, realtime=realtime)
    days = list(rows)
    row_ok = {day: _list_row_ok(rows[day], oldest=i == 0) and day not in mismatched
              for i, day in enumerate(days)}
    stored_bars = _stored_regular_bars(cut.stored)
    minute = cut.minute_bars or ()
    known = _known_sessions(minute, expected_sessions)
    out: dict[date, RefBar] = {}
    for i, day in enumerate(days):
        if day > signal_date:
            break
        nxt = rows[days[i + 1]] if i + 1 < len(days) else None
        if nxt is not None and _skips(known, day, nxt.session):
            nxt = None
        s = _Session(rows[day], nxt, status=OK_SESSION if row_ok[day] else UNVERIFIABLE,
                     nxt_ok=nxt is not None and row_ok[nxt.session], oldest=i == 0,
                     events=events or {})
        out[day] = _reference(s, day, signal_date=signal_date, realtime=realtime,
                              stored_bar=stored_bars.get(day), minute=minute)
    return out


def _reference(s: _Session, day: date, *, signal_date: date, realtime: bool,
               stored_bar: tuple[int, int, int, int] | None,
               minute: Sequence[MinuteBar]) -> RefBar:
    if s.row.halted:
        return s.halted()
    if day < sessions.KRX_EXTENDED_AFTER_HOURS_START:
        return s.list_exact()
    bar = minute_regular_bar(minute, day)
    if day < signal_date:
        minute_exact = s.exact_bar(bar)
        if minute_exact and stored_bar is not None and stored_bar != bar:
            # design §5.9: a stored bar that differs from tonight's makes the session
            # unverifiable; neither bar wins
            return s.range_ref(*s.next_close(), status=UNVERIFIABLE)
        if stored_bar is not None and s.exact_bar(stored_bar):
            return s.exact_ref(stored_bar, "stored")
        if minute_exact:
            return s.exact_ref(bar, "minute")
        return s.range_ref(*s.next_close())
    if realtime:
        if s.bar_ok(bar) and s.inside_list_range(bar):  # a stray print never sets D (F5)
            o, h, lo, c = bar
            return s.ref(open_=o, high=h, low=lo, close=c, exact=_ALL - {"Volume"},
                         source="minute", close_source="minute", status=s.status)
        o = _pos(s.row.open)
        return s.ref(open_=o, high=None, low=None, close=None,
                     exact=frozenset({"Open"} if o is not None else ()), source="list",
                     close_source=None, status=UNVERIFIABLE)
    if s.bar_ok(bar):
        return s.range_ref(bar[3], "minute")
    return s.range_ref(*s.next_close())


@dataclass(frozen=True)
class CorpEvent:
    """A confirmed corporate action: from ``session`` on, prices are ``factor`` times the
    earlier sessions' basis. ``method`` is ``"exact"``, ``"chart_stable"`` or ``"stored"``."""
    session: date
    factor: Decimal
    method: str


def _usable_ratios(bundle: KrDailyBundle) -> list[tuple[date, Decimal, int]]:
    """``(session, chart open / list open, list open)`` of every session in both the chart and
    the merged list with a positive list open and a positive, finite chart open (halted rows
    open at 0 and are skipped), ascending."""
    rows, _ = _merge(bundle)
    out: list[tuple[date, Decimal, int]] = []
    for chart in sorted(bundle.chart_rows or (), key=lambda c: c.session):
        row = rows.get(chart.session)
        list_open = _pos(row.open) if row is not None and not row.halted else None
        try:
            chart_open = Decimal(chart.open)
        except (ArithmeticError, TypeError, ValueError):
            continue
        if list_open is None or not chart_open.is_finite() or chart_open <= 0:
            continue
        if out and out[-1][0] == chart.session:
            continue
        out.append((chart.session, chart_open / Decimal(list_open), list_open))
    return out


def _noise(opens: Iterable[int]) -> Decimal:
    """The chart's truncation noise over ratios taken at ``opens`` (the lowest open's)."""
    return ticks.chart_factor_noise(Decimal(min(opens)))


def chart_steps(bundle: KrDailyBundle) -> dict[date, Decimal] | None:
    """The tentative corporate actions of ``bundle`` (already cut, P-22): ``{e: f_e}`` where the
    chart-to-list open ratio steps by more than the truncation noise between the usable session
    before e and e, ``f_e = ratio(prev) / ratio(e)`` to 6 decimals (design §5.6). ``None`` when
    the chart request failed."""
    if bundle.chart_rows is None:
        return None
    usable = _usable_ratios(bundle)
    steps: dict[date, Decimal] = {}
    for (_, prev, prev_open), (day, ratio, day_open) in zip(usable, usable[1:], strict=False):
        if abs(ratio - prev) > _noise((prev_open, day_open)):
            steps[day] = (prev / ratio).quantize(_FACTOR_QUANTUM, rounding=ROUND_HALF_EVEN)
    return steps


def _within_tick(base: int | None, value: Decimal) -> bool:
    """``|base - value|`` is at most one KR tick of ``base``."""
    if base is None:
        return False
    try:
        return abs(Decimal(base) - value) <= ticks.tick_size(base, C.MARKET_KR)
    except (ArithmeticError, TypeError, ValueError):
        return False


def _stable(usable: Sequence[tuple[date, Decimal, int]]) -> bool:
    ratios = [r for _, r, _ in usable]
    return max(ratios) - min(ratios) <= _noise(o for _, _, o in usable)


def _confirm(e: date, factor: Decimal, eve: RefBar | None, base: int | None,
             usable: Sequence[tuple[date, Decimal, int]]) -> str | None:
    """The method confirming the tentative event ``(e, factor)`` or ``None`` (design §5.6).
    ``usable`` holds the usable sessions <= D only."""
    if eve is not None and eve.independent_close and eve.close is not None:
        return "exact" if _within_tick(base, Decimal(eve.close) * factor) else None
    n = rules.KR_BARS_CHART_STABLE_ROWS
    before = [u for u in usable if u[0] < e][-n:]
    after = [u for u in usable if u[0] >= e][:n]
    if n <= 0 or len(before) < n or len(after) < n:
        return None
    return "chart_stable" if _stable(before) and _stable(after) else None


def _stored_events(stored: Any) -> tuple[list[CorpEvent], date | None] | None:
    """The stored events (method ``"stored"``) and ``events_through``; ``None`` when either is
    unreadable."""
    if not isinstance(stored, Mapping):
        return None
    items = stored.get("events")
    if not isinstance(items, list):
        return None
    events: list[CorpEvent] = []
    for item in items:
        if not isinstance(item, Mapping):
            return None
        day = _store_day(item.get("session"))
        raw = item.get("factor")
        if day is None or not isinstance(raw, str):
            return None
        try:
            factor = Decimal(raw)
        except (ArithmeticError, TypeError, ValueError):
            return None
        if not factor.is_finite() or factor <= 0:
            return None
        events.append(CorpEvent(day, factor, "stored"))
    return sorted(events, key=lambda ev: ev.session), _store_day(stored.get("events_through"))


def _stored_fallback(bundle: KrDailyBundle, ref: Mapping[date, RefBar], *,
                     signal_date: date) -> tuple[tuple[CorpEvent, ...], str | None]:
    """The chart failed: the stored events stand only when the store is current through its
    last event and every list session d after ``events_through`` (<= D) opens at the previous
    session's independent close within one tick (P-21)."""
    unavailable: tuple[tuple[CorpEvent, ...], str | None] = ((), "chart_unavailable")
    if any(r.session > signal_date for r in bundle.list_rows):
        return unavailable  # the proof covers only sessions <= D
    loaded = _stored_events(bundle.stored)
    if loaded is None:
        return unavailable
    events, through = loaded
    if through is None or any(ev.session > through for ev in events):
        return unavailable
    days = sorted(d for d in ref if d <= signal_date)
    for prev, day in zip([None, *days], days, strict=False):
        if day <= through:
            continue
        eve = ref.get(prev) if prev is not None else None
        if eve is None or not eve.independent_close or eve.close is None:
            return unavailable
        if not _within_tick(ref[day].base_price, Decimal(eve.close)):
            return unavailable
    return tuple(ev for ev in events if ev.session <= signal_date), None


def _chart_covers(bundle: KrDailyBundle, usable: Sequence[tuple[date, Decimal, int]], *,
                  signal_date: date, since: date | None) -> bool:
    """The chart answer spans what the event search needs (fails closed): a usable chart row at
    the oldest list session on or after ``since`` with a positive list open (the whole merged
    list when ``since`` is ``None``) and at the newest one of the cut bundle (D, or the first
    session after D that a non-realtime cut keeps); and, when the bundle holds no list row after
    D, a last ratio within the noise of 1 (the chart's basis is today's, which is then D's).
    A chart that lags the list or starts after an event would otherwise show no step."""
    rows, _ = _merge(bundle)
    later = any(r.session > signal_date for r in bundle.list_rows)
    last = max([signal_date, *(r.session for r in bundle.list_rows)])
    wanted = [d for d in sorted(rows) if d <= last and (since is None or d >= since)
              and not rows[d].halted and _pos(rows[d].open) is not None]
    if not wanted:
        return True
    have = {d: (ratio, list_open) for d, ratio, list_open in usable}
    if wanted[0] not in have or wanted[-1] not in have:
        return False
    if later:
        return True
    ratio, list_open = have[wanted[-1]]
    return abs(ratio - 1) <= _noise((list_open,))


def corporate_events(bundle: KrDailyBundle, ref: Mapping[date, RefBar], *, signal_date: date,
                     since: date | None = None) -> tuple[tuple[CorpEvent, ...], str | None]:
    """The confirmed corporate actions of ``bundle`` (already cut, P-22) with session <=
    ``signal_date`` and ``None``, or ``()`` and the fallback reason (design §5.6, §5.8, P-21):
    ``"chart_unavailable"`` when the chart failed and the stored events cannot be proven, or
    when its answer does not cover the list from ``since`` (the indicator frame's first session;
    ``None`` = the whole merged list) to the newest session of the cut bundle, or (no list row
    after D) its last ratio is not 1; ``"event_unconfirmed"`` when a tentative event is after
    D, contradicts ``basePrice`` or has too few stable rows. ``ref`` is ``reference_bars`` of
    the same bundle."""
    steps = chart_steps(bundle)
    if steps is None:
        return _stored_fallback(bundle, ref, signal_date=signal_date)
    every = _usable_ratios(bundle)
    if not _chart_covers(bundle, every, signal_date=signal_date, since=since):
        return (), "chart_unavailable"
    usable = [u for u in every if u[0] <= signal_date]
    listed = sorted(ref)
    out: list[CorpEvent] = []
    for e in sorted(steps):
        if e > signal_date:
            return (), "event_unconfirmed"
        i = bisect_left(listed, e)  # the eve is the previous list session
        eve = ref[listed[i - 1]] if i > 0 else None
        here = ref.get(e)
        method = _confirm(e, steps[e], eve, here.base_price if here is not None else None,
                          usable)
        if method is None:
            return (), "event_unconfirmed"
        out.append(CorpEvent(e, steps[e], method))
    return tuple(out), None


def cumulative_factor(events: Sequence[CorpEvent], session: date, *, anchor: date) -> Decimal:
    """The product of the factors of the events after ``session`` and on or before ``anchor``:
    what turns ``session``'s raw prices into ``anchor``'s basis (design §5.2)."""
    out = Decimal(1)
    for ev in events:
        if session < ev.session <= anchor:
            out *= ev.factor
    return out


def _row_date(label: Any) -> date:
    return pd.Timestamp(label).date()


def adjust_frame(raw: pd.DataFrame, events: Sequence[CorpEvent], *, anchor: date,
                 dividend_ratio: pd.Series) -> pd.DataFrame:
    """The indicator frame ``adj`` of ``raw`` anchored at ``anchor`` (design §5.2, P-28).

    Each row's Open/High/Low/Close times ``cumulative_factor(events, row, anchor=anchor)``, its
    Volume divided by it; ``Adj Close`` is the adjusted Close times ``dividend_ratio`` (Yahoo's
    ``Adj Close / Close``) reindexed to ``raw``'s rows, where a missing, NaN, non-finite or
    non-positive ratio takes the previous row's and the first row defaults to 1. Same index
    (name included) and columns as ``raw``, every column float64."""
    out = raw.astype("float64")
    factors = pd.Series([float(cumulative_factor(events, _row_date(ts), anchor=anchor))
                         for ts in out.index], index=out.index, dtype="float64")
    for column in _SCALED:
        if column in out.columns:
            out[column] = out[column] * factors
    if "Volume" in out.columns:
        out["Volume"] = out["Volume"] / factors
    if "Adj Close" in out.columns and "Close" in out.columns:
        ratio = pd.to_numeric(dividend_ratio, errors="coerce").astype("float64")
        ratio = ratio[~ratio.index.duplicated(keep="last")].reindex(out.index)
        ratio = ratio.where((ratio > 0) & ratio.map(math.isfinite)).ffill().fillna(1.0)
        out["Adj Close"] = out["Close"] * ratio
    return out


# --- Part 3: reconciliation, the strict window and the result (design §5.4, §5.5, §5.7) ---------

BARS_PATH_VERIFIED = "NAVER_VERIFIED"
BARS_PATH_FALLBACK = "NAVER_FALLBACK"
# Design Appendix C item 1 (P-15): the D list row's volume is the final KRX day total once the
# after-hours session has ended (``sessions.KR_AFTER_HOURS_END``, 20:00 KST); 30 minutes of margin.
D_VOLUME_FROM_LIST_AFTER = time(20, 30)
# The feed fact ``swing_naver.MINUTE_RETENTION_SESSIONS`` mirrored (P-30): kr_bars never imports
# dataflows at runtime, and a drift test pins the two equal.
MINUTE_WINDOW_SESSIONS = 7
# The feed fact ``swing_bars.DEFAULT_LOOKBACK_DAYS`` mirrored (the P-30 pattern; final review F2):
# verification reads only the rows a fresh bar download holds, whatever start the same-day bar
# cache serves, so ``since`` never lies past the list's page cap. A drift test pins the two.
FRAME_LOOKBACK_DAYS = 800

_VOLUME = "Volume"


@dataclass(frozen=True)
class AuditEntry:
    """One reconciled or unverifiable cell (design §5.4). ``yahoo`` is the served value (``None``
    for a NaN cell or an inserted session) and ``value`` the written one; for
    ``STORED_MISMATCH`` ``yahoo`` holds the stored value and ``value`` the new one. An
    ``UNCOVERED`` entry names a session (or the newest of a block) with ``column=""`` and no
    values."""
    session: date
    column: str
    kind: str
    yahoo: float | None
    value: float | None
    source: str
    verified: bool

    def to_json(self) -> dict:
        return {"session": self.session.isoformat(), "column": self.column, "kind": self.kind,
                "yahoo": _json_number(self.yahoo), "value": _json_number(self.value),
                "source": self.source, "verified": self.verified}


@dataclass(frozen=True, eq=False)
class KrBarsResult:
    """What ``verify`` hands its consumer (P-29; it holds DataFrames, so it compares by identity).

    On ``BARS_PATH_VERIFIED`` ``raw`` is the corrected raw frame and ``adj`` the indicator frame
    anchored at D; on ``BARS_PATH_FALLBACK`` both are ``None`` and ``detail`` says why (the
    consumer keeps the Yahoo frame). ``unverified`` (the unverifiable sessions, D included, and
    the sessions of unverified cells; an old ``UNCOVERED`` block once) and ``window`` (the strict
    window's sessions) feed ``summary``."""
    path: str
    detail: str
    raw: pd.DataFrame | None
    adj: pd.DataFrame | None
    base_price: int | None
    recent_ok: bool
    window_unverified: bool
    signal_bar_unverified: bool
    has_adjusted_rows: bool
    events: tuple[CorpEvent, ...]
    audit: tuple[AuditEntry, ...]
    store_payload: dict | None
    unverified: tuple[date, ...] = ()
    window: tuple[date, ...] = ()

    def summary(self) -> dict:
        """The JSON-safe summary for the plan record and the report (P-12)."""
        corrections: dict[str, int] = {}
        for entry in self.audit:
            corrections[entry.kind] = corrections.get(entry.kind, 0) + 1
        window = set(self.window)
        return {
            "path": self.path,
            "detail": self.detail,
            "corrections": corrections,
            "corrected": sum(1 for a in self.audit if a.verified and a.kind != "STORED_MISMATCH"),
            "recent": [a.to_json() for a in self.audit if a.session in window],
            "unverified": [d.isoformat() for d in self.unverified],
            "events": [{"session": e.session.isoformat(), "factor": str(e.factor),
                        "method": e.method} for e in self.events],
            "base_price": self.base_price,
        }


class KrBarsUnavailableError(RuntimeError):
    """A configured KR bar verification fell back on a settle night (P-11): a source outage that
    leaves the plan pending; it never decides an outcome."""


def _json_number(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _fallback(detail: str) -> KrBarsResult:
    return KrBarsResult(path=BARS_PATH_FALLBACK, detail=detail, raw=None, adj=None,
                        base_price=None, recent_ok=False, window_unverified=False,
                        signal_bar_unverified=False, has_adjusted_rows=False, events=(),
                        audit=(), store_payload=None)


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _on_tick(value: float) -> bool:
    if not _finite(value) or value <= 0:
        return False
    try:
        return ticks.is_on_tick(ticks.D(value), C.MARKET_KR)
    except (ArithmeticError, TypeError, ValueError):
        return False


def _shape_ok(value: float, session: date, column: str) -> bool:
    """``ticks.kr_price_shape_ok`` of a Yahoo cell; ``session`` is a plain ``date``."""
    return _finite(value) and ticks.kr_price_shape_ok(value, session=session, column=column)


def _snap(x: float, column: str, session: date) -> float | None:
    """The valid KR price nearest ``x`` (on the tick grid, or a mid-price for a High or Low from
    ``KRX_MIDPOINT_START``; a tie goes to the lower) when it lies within half a tick of ``x``."""
    try:
        d = ticks.D(x)
        if d <= 0:
            return None
        low, high = ticks.floor_tick(d, C.MARKET_KR), ticks.ceil_tick(d, C.MARKET_KR)
        candidates = [low, high]
        if low != high and column in ("High", "Low") and session >= ticks.KRX_MIDPOINT_START:
            mid = (low + high) // 2
            if ticks.is_kr_midpoint(mid):
                candidates.append(mid)
        best = min(candidates, key=lambda p: (abs(d - p), p))
        if abs(d - best) * 2 > ticks.tick_size(best, C.MARKET_KR):
            return None
    except (ArithmeticError, TypeError, ValueError):
        return None
    return float(best)


def _exact(r: RefBar, column: str) -> int | None:
    value = getattr(r, column.lower())
    return value if column in r.exact and value is not None else None


def _bounds(r: RefBar, column: str) -> tuple[int, int] | None:
    return {"High": r.high_bounds, "Low": r.low_bounds}.get(column)


def _bound_fill(r: RefBar, column: str) -> int | None:
    """The fill of a NaN or inserted cell without an exact value: the list high or low (the
    bound) for a High or Low; else, for a close-less session's Close the list open, for an Open
    the close, for a High or Low without bounds the known extreme (P4B2-03 rulings)."""
    bounds = _bounds(r, column)
    if bounds is not None:
        return bounds[1] if column == "High" else bounds[0]
    known = [v for v in (r.open, r.close) if v is not None]
    if column == "Close":
        return r.open if r.open is not None else r.close
    if column == "Open":
        return r.close if r.close is not None else r.open
    if not known:
        return None
    return max(known) if column == "High" else min(known)


def lookback_frame(frame: pd.DataFrame, *, as_of: datetime) -> pd.DataFrame:
    """The rows of ``frame`` dated on or after as_of's KST date minus ``FRAME_LOOKBACK_DAYS``:
    the frame a fresh ``load_swing_bars`` download would hold, whatever start the same-day bar
    cache has; the input unchanged when no row is that recent (never raises)."""
    start = pd.Timestamp(_kst(as_of).date() - timedelta(days=FRAME_LOOKBACK_DAYS))
    cut = frame.loc[frame.index >= start]
    return cut if len(cut) else frame


def minute_window(frame: pd.DataFrame, *, realtime: bool) -> tuple[date | None, date | None]:
    """The KRX minute range a run asks for: ``(the MINUTE_WINDOW_SESSIONS-th last session, the
    last)`` of the confirmed ``frame`` when ``realtime`` and the frame has rows, else
    ``(None, None)``."""
    if not realtime or len(frame) == 0:
        return None, None
    days = [_row_date(ts) for ts in frame.index[-MINUTE_WINDOW_SESSIONS:]]
    return days[0], days[-1]


def verify(frame: pd.DataFrame, bundle: KrDailyBundle | None, *, signal_date: date,
           as_of: datetime, realtime: bool, unavailable_detail: str = "") -> KrBarsResult:
    """Reconcile the confirmed Yahoo ``frame`` (its last session is ``signal_date``, D) with
    Naver's ``bundle`` (design §5.4-§5.7). Never raises (P-9): an internal error is the fallback
    ``kr_bars_error <Type>``.

    The fallback path (``raw = adj = None``): no bundle (``unavailable_detail`` or
    ``list_unavailable``), a list that does not reach ``since`` (``list_incomplete``, design
    §5.8), a frame that does not end at D (``no_confirmed_bars``), an unconfirmable corporate
    action (``event_unconfirmed``) or an unusable chart (``chart_unavailable``). Otherwise every
    step runs on the cut bundle: exact cells replace Yahoo's, range cells stay in bounds or are
    clipped (unverified), a scaled row is reverted first, the list sessions Yahoo lacks are
    inserted, an unverifiable D keeps its Yahoo values, and the strict window decides
    ``recent_ok``."""
    if bundle is None:
        return _fallback(unavailable_detail or "list_unavailable")
    try:
        if not bundle.list_complete:
            return _fallback("list_incomplete")
        if len(frame) == 0 or _row_date(frame.index[-1]) != signal_date:
            return _fallback("no_confirmed_bars")
        return _Verification(frame, bundle, signal_date=signal_date, as_of=as_of,
                             realtime=realtime).run()
    except Exception as exc:  # noqa: BLE001 - verification never raises (P-9)
        return _fallback(f"kr_bars_error {type(exc).__name__}")


def verify_with(fetchers: Any, ticker: str, frame: pd.DataFrame, *, as_of: datetime,
                market: str, realtime: bool, use_store: bool) -> KrBarsResult:
    """``verify`` of the Yahoo ``frame`` as fetched (P-29): confirmed at ``as_of`` and cut to
    ``lookback_frame`` (final review F2), D its last confirmed session, ``since`` the first
    session within ``FRAME_LOOKBACK_DAYS``, the minute range ``minute_window``; ``raw`` and
    ``adj`` hold the cut rows. An empty confirmed frame is the ``no_confirmed_bars`` fallback
    without a ``kr_daily`` call; a ``kr_daily`` exception is the fallback named by its type."""
    confirmed = lookback_frame(sessions.confirmed_frame(frame, market, as_of), as_of=as_of)
    if len(confirmed) == 0:
        return _fallback("no_confirmed_bars")
    days = sessions.session_dates(confirmed)
    minute_start, minute_end = minute_window(confirmed, realtime=realtime)
    try:
        bundle = fetchers.kr_daily(ticker, since=days[0], minute_start=minute_start,
                                   minute_end=minute_end, use_store=use_store)
    except Exception as exc:  # noqa: BLE001 - a failed Naver call is the fallback path
        return verify(confirmed, None, signal_date=days[-1], as_of=as_of, realtime=realtime,
                      unavailable_detail=type(exc).__name__)
    return verify(confirmed, bundle, signal_date=days[-1], as_of=as_of, realtime=realtime)


class _Verification:
    """One ``verify`` call past its guards (P4B2-05 steps 2-12)."""

    def __init__(self, frame: pd.DataFrame, bundle: KrDailyBundle, *, signal_date: date,
                 as_of: datetime, realtime: bool) -> None:
        self.frame, self.d, self.realtime = frame, signal_date, realtime
        self.as_of = as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=sessions.KST)
        self.days = [_row_date(ts) for ts in frame.index]
        self.cut = cut_bundle(bundle, signal_date=signal_date, realtime=realtime)
        self.served = {col: dict(zip(self.days, (float(v) for v in frame[col].tolist()),
                                     strict=True))
                       for col in frame.columns}
        self.cells = {col: dict(values) for col, values in self.served.items()}
        self.audit: list[AuditEntry] = []
        self.unverifiable: set[date] = set()  # sessions before D the frame cannot vouch for
        self.old_block: list[date] = []  # Yahoo sessions older than the list (P-25)
        self.bad_cells: set[tuple[date, str]] = set()  # unverified cells
        self.signal_bad = False

    # -- steps 3-4: events and coverage ----------------------------------------------------------

    def _chart_checked(self, first: date) -> KrDailyBundle:
        """The cut bundle, its chart taken as failed when it lacks a usable row for a non-halted
        merged list session from the frame's first session through D (design §5.8)."""
        cut = self.cut
        if cut.chart_rows is None:
            return cut
        rows, _ = _merged_rows(cut, signal_date=self.d, realtime=self.realtime)
        charted = {day for day, _, _ in _usable_ratios(cut)}
        for day, row in rows.items():
            if (first <= day <= self.d and not row.halted and _pos(row.open) is not None
                    and day not in charted):
                return dataclasses.replace(cut, chart_rows=None)
        return cut

    @staticmethod
    def _stored_factors(cut: KrDailyBundle) -> dict[date, Decimal]:
        """The tentative factors of a chart-failure night: the stored events (none when the
        store cannot be read)."""
        loaded = _stored_events(cut.stored)
        return {} if loaded is None else {ev.session: ev.factor for ev in loaded[0]}

    def _old_rows_step(self, cut: KrDailyBundle) -> bool:
        """A Yahoo session older than the list whose chart-to-Yahoo open ratio is not the oldest
        usable list session's: a step the list cannot confirm (P-25)."""
        usable = _usable_ratios(cut)
        if not self.old_block or not usable:
            return False
        _, base_ratio, base_open = usable[0]
        chart = {c.session: c for c in cut.chart_rows or ()}
        for day in self.old_block:
            row, yahoo_open = chart.get(day), self.served["Open"].get(day, math.nan)
            if row is None or not _finite(yahoo_open) or yahoo_open <= 0:
                continue
            try:
                y = ticks.D(yahoo_open)
                ratio = Decimal(row.open) / y
                if not ratio.is_finite():
                    continue
                noise = ticks.chart_factor_noise(min(y, Decimal(base_open)))
            except (ArithmeticError, TypeError, ValueError):
                continue
            if abs(ratio - base_ratio) > noise:
                return True
        return False

    def _uncovered(self, ref: Mapping[date, RefBar], oldest: date | None) -> None:
        if self.old_block:
            self._record(self.old_block[-1], "", "UNCOVERED", None, None, "list", False)
        for day in self.days:
            if oldest is not None and oldest <= day < self.d and day not in ref:
                self._record(day, "", "UNCOVERED", None, None, "list", False)
                self.unverifiable.add(day)

    # -- steps 5, 6 and 8: the cells -------------------------------------------------------------

    def _record(self, day: date, column: str, kind: str, yahoo: float | None,
                value: float | None, source: str, verified: bool) -> None:
        self.audit.append(AuditEntry(day, column, kind, yahoo, value, source, verified))
        if not verified and column:
            self.bad_cells.add((day, column))

    def _write(self, day: date, column: str, value: float, kind: str, source: str,
               verified: bool) -> None:
        old = self.cells[column].get(day, math.nan)
        self.cells[column][day] = float(value)
        self._record(day, column, kind, old if _finite(old) else None, float(value), source,
                     verified)

    def _scale(self, r: RefBar, day: date) -> float | None:
        """k when the row's exact O and C both differ from Yahoo's by one ratio k != 1 (within
        ``rules.KR_BARS_SCALED_RATIO_TOL``, design §5.4), else ``None``."""
        o, c = _exact(r, "Open"), _exact(r, "Close")
        yo, yc = self.cells["Open"].get(day, math.nan), self.cells["Close"].get(day, math.nan)
        if r.halted or o is None or c is None:
            return None
        if not (_finite(yo) and yo > 0 and _finite(yc) and yc > 0):
            return None
        ko, kc = yo / o, yc / c
        tol = rules.KR_BARS_SCALED_RATIO_TOL
        if abs(ko - 1) <= tol or abs(kc - 1) <= tol or abs(ko - kc) > tol:
            return None
        return (ko + kc) / 2

    def _insertable(self, r: RefBar) -> bool:
        return r.volume is not None and all(
            _exact(r, col) is not None or _bound_fill(r, col) is not None for col in _SCALED)

    def _price_cells(self, day: date, r: RefBar, *, inserted: bool) -> None:
        """Step 6 for one session's O/H/L/C (design §5.4, P-7)."""
        sure = r.status != UNVERIFIABLE  # a cell of an unverifiable session is never verified
        nan_kind = "MISSING_SESSION" if inserted else "NAN_FILL"
        k = None if inserted else self._scale(r, day)
        for column in _SCALED:
            y = self.cells[column].get(day, math.nan)
            source = (r.close_source or r.source) if column == "Close" else r.source
            exact = _exact(r, column)
            if not _finite(y):
                if day == self.d:
                    continue  # D's NaN stays (BAR_NAN downstream)
                if exact is not None:
                    self._write(day, column, exact, nan_kind, source, sure)
                else:
                    fill = _bound_fill(r, column)
                    if fill is not None:
                        self._write(day, column, fill, nan_kind, r.source, False)
                    else:
                        self.bad_cells.add((day, column))
            elif exact is not None:
                if y != exact:
                    kind = ("SCALED" if k is not None
                            else "ON_TICK_MISMATCH" if _shape_ok(y, day, column) else "OFF_TICK")
                    self._write(day, column, exact, kind, source, sure)
            elif _bounds(r, column) is None:
                self.bad_cells.add((day, column))  # nothing to check it against
            else:
                lo, hi = _bounds(r, column)
                value = y
                if k is not None:
                    snapped = _snap(y / k, column, day)
                    value = y / k if snapped is None else snapped
                if not lo <= value <= hi:
                    self._write(day, column, min(max(value, lo), hi), "CLIPPED", r.source, False)
                elif value != y:
                    self._write(day, column, value, "SCALED", r.source, sure)

    def _volume_cell(self, day: date, r: RefBar, *, inserted: bool) -> None:
        """Step 8 (P-15, P-28): a session before D takes the list volume; D takes its list
        volume only from ``D_VOLUME_FROM_LIST_AFTER``, and its NaN stays."""
        if r.volume is None:
            return
        y = self.cells[_VOLUME].get(day, math.nan)
        sure = r.status != UNVERIFIABLE
        if day == self.d:
            after = datetime.combine(day, D_VOLUME_FROM_LIST_AFTER, tzinfo=sessions.KST)
            if _finite(y) and self.as_of >= after and y != r.volume:
                self._write(day, _VOLUME, r.volume, "VOLUME", "list", sure)
        elif not _finite(y):
            self._write(day, _VOLUME, r.volume, "MISSING_SESSION" if inserted else "NAN_FILL",
                        "list", sure)
        elif y != r.volume:
            self._write(day, _VOLUME, r.volume, "VOLUME", "list", sure)

    # -- step 7: the stored rows and bars --------------------------------------------------------

    def _stored_list_rows(self, ref: Mapping[date, RefBar], present: set[date]) -> None:
        """A fetched list row that differs from its stored copy (P-24): one STORED_MISMATCH per
        differing price column (the session is unverifiable) and one for a differing volume
        (verified when only the volume differs; the new value is used)."""
        stored = _stored_list_rows(self.cut.stored)
        for fetched in self.cut.list_rows:
            day, old = fetched.session, stored.get(fetched.session)
            if old is None or day not in ref or day not in present:
                continue
            prices = [k for k in _PRICE_KEYS if getattr(old, k) != getattr(fetched, k)]
            for key in prices:
                column = key if key == "base_price" else key.capitalize()
                self._record(day, column, "STORED_MISMATCH", float(getattr(old, key)),
                             float(getattr(fetched, key)), "stored", False)
            if old.volume != fetched.volume:
                self._record(day, _VOLUME, "STORED_MISMATCH", float(old.volume),
                             float(fetched.volume), "stored", not prices)
            if prices:
                self.unverifiable.add(day)

    def _stored_bars(self, ref: Mapping[date, RefBar], present: set[date]) -> None:
        """A stored regular bar the reference did not use records one STORED_MISMATCH at its
        first differing price column: against tonight's minute bar when the two differ and made
        the session unverifiable (unverified), else against the written row (P4B2-03 rulings)."""
        minute = self.cut.minute_bars or ()
        for day, bar in sorted(_stored_regular_bars(self.cut.stored).items()):
            r = ref.get(day)
            if (r is None or day >= self.d or day not in present or r.halted or r.source == "stored"
                    or day < sessions.KRX_EXTENDED_AFTER_HOURS_START):
                continue
            tonight = minute_regular_bar(minute, day)
            if r.status == UNVERIFIABLE and tonight is not None and tonight != bar:
                new = [float(v) for v in tonight]
            else:
                new = [self.cells[col].get(day, math.nan) for col in _SCALED]
            i = next((i for i in range(len(_SCALED)) if bar[i] != new[i]), 0)
            self._record(day, _SCALED[i], "STORED_MISMATCH", float(bar[i]),
                         new[i] if _finite(new[i]) else None, "stored", r.status != UNVERIFIABLE)

    # -- the run ---------------------------------------------------------------------------------

    def run(self) -> KrBarsResult:
        d, first = self.d, self.days[0]
        cut = self._chart_checked(first)
        steps = chart_steps(cut)
        tentative = steps if steps is not None else self._stored_factors(cut)
        ref = reference_bars(cut, signal_date=d, realtime=self.realtime, events=tentative,
                             expected_sessions=self.days)
        events, reason = corporate_events(cut, ref, signal_date=d, since=first)
        if reason is not None:
            return _fallback(reason)
        listed = sorted(ref)
        oldest = listed[0] if listed else None
        self.old_block = [x for x in self.days if x < d and (oldest is None or x < oldest)]
        if self._old_rows_step(cut):
            return _fallback("event_unconfirmed")
        self._uncovered(ref, oldest)
        yahoo_days = set(self.days)
        present = set(yahoo_days)
        d_ref = ref.get(d)
        self.signal_bad = (d_ref is None or d_ref.status == UNVERIFIABLE
                           or (self.realtime and self.cut.minute_bars is None))
        for day in listed:
            r = ref[day]
            inserted = day not in yahoo_days
            if inserted:
                if not (first < day < d):
                    continue  # only sessions strictly inside the frame; never D (P-5)
                if not self._insertable(r):
                    self.unverifiable.add(day)
                    continue
                present.add(day)
            if r.status == UNVERIFIABLE and day != d:
                self.unverifiable.add(day)
            if day != d or not self.signal_bad:
                self._price_cells(day, r, inserted=inserted)
            self._volume_cell(day, r, inserted=inserted)
        self._stored_list_rows(ref, present)
        self._stored_bars(ref, present)
        if any(day == d for day, _ in self.bad_cells):
            self.signal_bad = True
        self.audit.sort(key=lambda a: a.session)
        return self._result(ref, events, sorted(present))

    # -- steps 9-12: the window, the frames and the store payload --------------------------------

    def _raw(self, days: Sequence[date]) -> pd.DataFrame:
        index = pd.DatetimeIndex([pd.Timestamp(x) for x in days], name=self.frame.index.name)
        unit = getattr(self.frame.index, "unit", None)
        if unit is not None:
            index = index.as_unit(unit)
        data = {col: [self.cells[col].get(x, math.nan) for x in days] for col in self.frame.columns}
        return pd.DataFrame(data, index=index, columns=self.frame.columns).astype("float64")

    def _dividend_ratio(self, raw: pd.DataFrame, days: Sequence[date]) -> pd.Series:
        """Yahoo's ``Adj Close / Close`` per row; an inserted, NaN, non-finite or non-positive
        row takes the previous row's ratio, the first row 1 (P-28)."""
        adj_close, close = self.served.get("Adj Close", {}), self.served["Close"]
        ratios = []
        for x in days:
            a, c = adj_close.get(x, math.nan), close.get(x, math.nan)
            ratio = a / c if _finite(a) and _finite(c) and c != 0 else math.nan
            ratios.append(ratio if _finite(ratio) and ratio > 0 else math.nan)
        return pd.Series(ratios, index=raw.index, dtype="float64").ffill().fillna(1.0)

    def _window(self, raw: pd.DataFrame, window: Sequence[date]) -> tuple[bool, bool]:
        """(rules 1, 2 and 4 hold, window_unverified) over the strict window (design §5.5): a
        mid-price High or Low passes only on a confirmed cell (exact, or a range cell in bounds;
        U6)."""
        start = window[0]
        doubtful = self.unverifiable | set(self.old_block) | {x for x, _ in self.bad_cells}
        window_unverified = any(start <= x < self.d for x in doubtful)
        ok = True
        for x in window:
            row = raw.loc[pd.Timestamp(x)]
            if not (_on_tick(float(row["Open"])) and _on_tick(float(row["Close"]))):
                ok = False
            for column in ("High", "Low"):
                value = float(row[column])
                confirmed = x not in doubtful
                if not (_on_tick(value) or (confirmed and _shape_ok(value, x, column))):
                    ok = False
        last = raw.iloc[-1]
        o, h, lo, c, v = (float(last[col]) for col in (*_SCALED, _VOLUME))
        if not (h >= max(o, c) and lo <= min(o, c) and v > 0):
            ok = False
        return ok, window_unverified

    def _payload(self, ref: Mapping[date, RefBar], events: Sequence[CorpEvent]) -> dict:
        """The store payload (the P4B2-02 schema without ``v``, design §5.9)."""
        d = self.d
        rows, mismatched = _merged_rows(self.cut, signal_date=d, realtime=self.realtime)
        list_rows = [
            {"session": day.isoformat(), "base_price": row.base_price, "open": row.open,
             "high": row.high, "low": row.low, "close": row.close, "volume": row.volume}
            for i, (day, row) in enumerate(rows.items())
            if day < d and day not in mismatched and _list_row_ok(row, oldest=i == 0)]
        bars: dict[date, tuple[int, int, int, int]] = {}
        for day, bar in _stored_regular_bars(self.cut.stored).items():
            r = ref.get(day)
            if day < d and r is not None and r.source == "stored" and r.status == OK_SESSION:
                bars[day] = bar
        for day, r in ref.items():
            if r.source == "minute" and r.status == OK_SESSION and day not in bars:
                bars[day] = (r.open, r.high, r.low, r.close)
        stamp = self.as_of.isoformat()
        regular = [{"session": day.isoformat(), "open": o, "high": h, "low": lo, "close": c,
                    "fetched_at": stamp, "factor": str(cumulative_factor(events, day, anchor=d))}
                   for day, (o, h, lo, c) in sorted(bars.items())]
        methods: dict[date, str] = {}
        stored = self.cut.stored
        items = stored.get("events") if isinstance(stored, Mapping) else None
        for item in items if isinstance(items, list) else ():
            day = _store_day(item.get("session")) if isinstance(item, Mapping) else None
            if day is not None and isinstance(item.get("method"), str):
                methods[day] = item["method"]
        return {
            "list_rows": list_rows,
            "regular_bars": regular,
            "events": [{"session": ev.session.isoformat(), "factor": str(ev.factor),
                        "method": methods.get(ev.session, "exact") if ev.method == "stored"
                        else ev.method} for ev in events],
            "events_through": d.isoformat(),
        }

    def _result(self, ref: Mapping[date, RefBar], events: tuple[CorpEvent, ...],
                days: list[date]) -> KrBarsResult:
        d = self.d
        raw = self._raw(days)
        ratio = self._dividend_ratio(raw, days)
        if "Adj Close" in raw.columns:
            raw["Adj Close"] = raw["Close"] * ratio
        adj = adjust_frame(raw, events, anchor=d, dividend_ratio=ratio)
        window = days[-rules.RULES.kr_recent_on_tick_sessions:]
        rules_ok, window_unverified = self._window(raw, window)
        unverified = self.unverifiable | {x for x, _ in self.bad_cells}
        if self.old_block:
            unverified.add(self.old_block[-1])
        if self.signal_bad:
            unverified.add(d)
        d_ref = ref.get(d)
        return KrBarsResult(
            path=BARS_PATH_VERIFIED, detail="", raw=raw, adj=adj,
            base_price=d_ref.base_price if d_ref is not None else None,
            recent_ok=rules_ok and not window_unverified and not self.signal_bad,
            window_unverified=window_unverified, signal_bar_unverified=self.signal_bad,
            has_adjusted_rows=any(cumulative_factor(events, x, anchor=d) != 1 for x in days),
            events=events, audit=tuple(self.audit), store_payload=self._payload(ref, events),
            unverified=tuple(sorted(unverified)), window=tuple(window))
