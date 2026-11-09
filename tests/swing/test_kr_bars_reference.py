"""P4B2-03: Naver reference bars per session era, the bundle cut and the self-checks
(design §5.3, §5.9, §5.14 #1-#5, #9-#10)."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, time
from decimal import Decimal

from tests.swing._kr_bars_fakes import (
    bundle_from,
    edit_frame,
    list_rows_from,
    minute_bars_from,
    split_frame,
)
from tests.swing._synthetic import KR_LAST_DATE, kr_breakout_frame
from tradingagents.dataflows.swing_naver import MinuteBar
from tradingagents.swing.quant import kr_bars
from tradingagents.swing.quant.sessions import KST

D = KR_LAST_DATE  # 2026-09-17
ALL = frozenset({"Open", "High", "Low", "Close", "Volume"})


def _bar(day: date, hhmm: str, price: int, volume: int = 1) -> MinuteBar:
    """One KRX minute bar at ``hhmm`` KST with O=H=L=C=``price``."""
    at = datetime.combine(day, time(int(hhmm[:2]), int(hhmm[2:])), tzinfo=KST)
    return MinuteBar(at, price, price, price, price, volume)


def _row(r) -> dict:
    """A stored list row (the P4B2-02 schema) of a ``DailyListRow``."""
    return {**dataclasses.asdict(r), "session": r.session.isoformat()}


def _store(*, list_rows=(), regular_bars=()) -> dict:
    return {"v": 1, "list_rows": list(list_rows), "regular_bars": list(regular_bars),
            "events": [], "events_through": None}


def test_reference_before_extended_hours_is_list_exact():
    frame = kr_breakout_frame()
    ref = kr_bars.reference_bars(bundle_from(frame, signal_date=D), signal_date=D,
                                 realtime=True)
    r = ref[date(2026, 8, 3)]
    assert (r.open, r.high, r.low, r.close, r.volume) == (70_700, 71_900, 69_700, 70_800,
                                                          580_000)
    assert r.exact == ALL and (r.source, r.close_source) == ("list", "list")
    assert r.independent_close and r.status == kr_bars.OK_SESSION and r.base_price == 70_700


def test_reference_after_hours_never_exact():
    frame = kr_breakout_frame()
    # 09-14 is outside the 3-session minute window ending D; its list H/L/C carry after-hours
    # prints
    b = bundle_from(frame, signal_date=D, minute_sessions=3,
                    after_hours={date(2026, 9, 14): (75_000, 69_000, 73_000)})
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True)[date(2026, 9, 14)]
    assert r.exact == frozenset({"Open", "Close", "Volume"})
    assert r.close == 71_200 and r.close_source == "basePrice"  # basePrice(09-15), not 73,000
    assert not r.independent_close and r.source == "list"
    assert (r.high, r.low) == (None, None)
    assert r.high_bounds == (71_200, 75_000) and r.low_bounds == (69_000, 71_200)


def test_minute_regular_boundary_and_late_close():
    frame = kr_breakout_frame()
    bars = minute_bars_from(frame, [D])
    assert kr_bars.minute_regular_bar(bars, D) == (71_200, 72_300, 70_100, 71_200)
    # a VI-extended closing auction prints at 15:32 and the closing-price session trades at it
    vi = [b for b in minute_bars_from(frame, [D]) if b.at.strftime("%H%M") < "1530"]
    vi += [_bar(D, "1532", 71_300), _bar(D, "1540", 71_300)]
    assert kr_bars.minute_regular_bar(vi, D) == (71_200, 72_300, 70_100, 71_300)
    late = minute_bars_from(frame, [D], late_close=[D])  # 15:45 trades away from the close
    assert kr_bars.minute_regular_bar(late, D) is None
    assert kr_bars.minute_regular_bar(bars, date(2026, 9, 16)) is None  # no bar that session


def test_single_minute_midpoints_never_fail_the_session():
    """§5.14 #3: single minute bars often print midpoints; only the aggregate is self-checked."""
    frame = kr_breakout_frame()
    b = bundle_from(frame, signal_date=D)
    extra = [_bar(D, "1000", 71_250), _bar(date(2026, 9, 15), "1100", 70_150)]
    noisy = dataclasses.replace(
        b, minute_bars=tuple(sorted([*b.minute_bars, *extra], key=lambda m: m.at)))
    ref = kr_bars.reference_bars(noisy, signal_date=D, realtime=True)
    for day in (date(2026, 9, 15), D):
        assert (ref[day].source, ref[day].status) == ("minute", kr_bars.OK_SESSION), day
    assert kr_bars.minute_regular_bar(noisy.minute_bars, D) == (71_200, 72_300, 70_100, 71_200)


def test_minute_bars_need_list_open_and_next_base():
    frame = kr_breakout_frame()
    b = bundle_from(frame, signal_date=D, base_override={date(2026, 9, 16): 71_100})
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True)[date(2026, 9, 15)]
    # the minute close 71,200 is not basePrice(09-16) = 71,100: the minute bar is not exact
    assert (r.source, r.close_source, r.close) == ("list", "basePrice", 71_100)
    assert "High" not in r.exact and r.high_bounds == (71_200, 72_300)
    plain = bundle_from(frame, signal_date=D)
    moved = tuple(dataclasses.replace(m, open=71_300)
                  if m.at.date() == date(2026, 9, 14) and m.at.strftime("%H%M") == "0900"
                  else m for m in plain.minute_bars)
    r = kr_bars.reference_bars(dataclasses.replace(plain, minute_bars=moved), signal_date=D,
                               realtime=True)[date(2026, 9, 14)]
    assert (r.source, r.close_source) == ("list", "basePrice")  # its open is not the list open


def test_realtime_signal_bar_must_lie_inside_its_list_range():
    """Final review F5: like a session before D, the realtime D minute bar must lie inside its
    list row's high and low (which hold every print of the day, after hours included); a D
    list high below the minute high leaves only the list open (unverifiable)."""
    frame = kr_breakout_frame()
    b = bundle_from(frame, signal_date=D)
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True)[D]
    assert (r.source, r.status, r.high) == ("minute", kr_bars.OK_SESSION, 72_300)
    # 72,000 is still >= max(O, C) = 71,200, so the row passes its own self-check
    lowered = dataclasses.replace(b, list_rows=tuple(
        dataclasses.replace(row, high=72_000) if row.session == D else row
        for row in b.list_rows))
    r = kr_bars.reference_bars(lowered, signal_date=D, realtime=True)[D]
    assert (r.status, r.source, r.close_source) == (kr_bars.UNVERIFIABLE, "list", None)
    assert (r.open, r.high, r.low, r.close, r.exact) == (71_200, None, None, None,
                                                          frozenset({"Open"}))


def test_reference_halt_and_listing_eve():
    frame = kr_breakout_frame()
    halted_day = date(2026, 8, 20)
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, halted=[halted_day]),
                               signal_date=D, realtime=True)[halted_day]
    assert r.halted and (r.open, r.high, r.low, r.close, r.volume) == (71_200,) * 4 + (0,)
    assert r.exact == ALL and r.status == kr_bars.OK_SESSION and r.independent_close
    # a session the list does not hold (before a listing, or before a list that stops early)
    # has no reference bar; the listing eve's all-zero row never reaches the bundle (P4B2-02)
    ref = kr_bars.reference_bars(bundle_from(frame, signal_date=D, list_from=date(2026, 1, 2)),
                                 signal_date=D, realtime=True)
    assert date(2026, 1, 1) not in ref and date(2026, 1, 2) in ref


def test_self_check_failure_marks_the_session_unverifiable():
    frame = kr_breakout_frame()
    b = bundle_from(frame, signal_date=D, base_override={date(2026, 8, 4): 10_000})
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    assert ref[date(2026, 8, 4)].status == kr_bars.UNVERIFIABLE  # outside basePrice's band
    assert ref[date(2026, 8, 3)].status == kr_bars.OK_SESSION
    day = date(2026, 9, 14)
    for high, status in ((72_350, kr_bars.OK_SESSION), (72_330, kr_bars.UNVERIFIABLE)):
        b = bundle_from(frame, signal_date=D, minute_sessions=3,
                        after_hours={day: (high, 70_100, 71_200)})
        assert kr_bars.reference_bars(b, signal_date=D, realtime=True)[day].status == status


def test_non_realtime_signal_close_by_era():
    frame = kr_breakout_frame(with_future=True)
    b = bundle_from(frame, signal_date=D, realtime=False)
    r = kr_bars.reference_bars(b, signal_date=D, realtime=False)[D]
    assert (r.close, r.close_source) == (71_200, "basePrice")  # basePrice(09-18) = Close(09-17)
    assert "Close" in r.exact and r.source == "list"
    assert r.high_bounds == (71_200, 72_300) and r.low_bounds == (70_100, 71_200)
    early = date(2026, 9, 10)  # D before 2026-09-14: list-exact on every column in any mode
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=early, realtime=False),
                               signal_date=early, realtime=False)[early]
    assert r.exact == ALL and r.close_source == "list"
    last = date(2026, 9, 25)  # no list session after D: D's close has no exact source
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=last, realtime=False),
                               signal_date=last, realtime=False)[last]
    assert r.status == kr_bars.UNVERIFIABLE and r.close is None and "Close" not in r.exact


def test_reference_cuts_rows_after_d():
    """P-22: correctness never rests on the fakes dropping future rows."""
    frame = kr_breakout_frame(with_future=True)
    kept = bundle_from(frame, signal_date=D, keep_future=True)
    assert max(r.session for r in kept.list_rows) == date(2026, 9, 25)
    ref = kr_bars.reference_bars(kept, signal_date=D, realtime=True)
    assert max(ref) == D
    assert ref == kr_bars.reference_bars(bundle_from(frame, signal_date=D), signal_date=D,
                                         realtime=True)
    cut = kr_bars.cut_bundle(kept, signal_date=D, realtime=True)
    assert max(r.session for r in cut.list_rows) == D
    assert max(c.session for c in cut.chart_rows) == D
    past = kr_bars.cut_bundle(bundle_from(frame, signal_date=D, realtime=False),
                              signal_date=D, realtime=False)
    assert max(r.session for r in past.list_rows) == date(2026, 9, 18)  # basePrice(D+1) only
    assert max(c.session for c in past.chart_rows) == date(2026, 9, 18)  # a step on D+1


def test_stored_list_rows_merge_into_the_reference():
    """P-24: stored rows fill the sessions the fetched pages skip; a stored row that disagrees
    with a fetched one never wins and makes the session unverifiable."""
    frame = kr_breakout_frame()
    rows = list_rows_from(frame)
    early = [_row(r) for r in rows if r.session < date(2026, 8, 3)]
    b = bundle_from(frame, signal_date=D, list_from=date(2026, 8, 3),
                    stored=_store(list_rows=early))
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True)[date(2026, 7, 23)]
    assert (r.close, r.exact, r.status) == (70_100, ALL, kr_bars.OK_SESSION)
    day = date(2026, 9, 10)
    stale = _row(dataclasses.replace(rows[-6], close=71_300))  # rows[-6] is 2026-09-10
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, stored=_store(list_rows=[stale])),
                               signal_date=D, realtime=True)[day]
    assert (r.close, r.status) == (71_200, kr_bars.UNVERIFIABLE)
    vol = _row(dataclasses.replace(rows[-6], volume=1))
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, stored=_store(list_rows=[vol])),
                               signal_date=D, realtime=True)[day]
    assert (r.volume, r.status) == (580_000, kr_bars.OK_SESSION)


def test_retro_adjusted_minute_bar_is_not_exact():
    """§5.14 #4 and #10: a pre-event minute bar the feed revised after the event is never exact,
    the eve's close is derived from basePrice(e) / f (never basePrice(e) itself), and chart
    values never become prices."""
    e, eve = date(2026, 9, 16), date(2026, 9, 15)
    framed = split_frame(kr_breakout_frame(), e, ratio=2)
    b = bundle_from(framed, signal_date=D, events={e: 0.5})
    revised = tuple(dataclasses.replace(m, open=m.open // 2, high=m.high // 2, low=m.low // 2,
                                        close=m.close // 2) if m.at.date() == eve else m
                    for m in b.minute_bars)
    ref = kr_bars.reference_bars(dataclasses.replace(b, minute_bars=revised), signal_date=D,
                                 realtime=True, events={e: Decimal("0.5")})
    r = ref[eve]
    assert (r.source, r.close_source, r.open, r.close) == ("list", "derived", 71_200, 71_200)
    assert "Close" in r.exact and not r.independent_close  # exact for the cell, not for rule 1
    chart = {c.session: c for c in b.chart_rows}
    assert chart[date(2026, 9, 10)].open == 35_600 and ref[date(2026, 9, 10)].open == 71_200


def test_non_realtime_eve_of_a_step_after_d_is_derived():
    """Design §5.3 and §5.14 #10: a non-realtime D whose next session is an event day takes the
    derived close, never basePrice(D+1) itself, so the cut keeps the D+1 chart row."""
    frame = kr_breakout_frame(with_future=True)
    step = date(2026, 9, 18)
    ref = kr_bars.reference_bars(
        bundle_from(frame, signal_date=D, realtime=False, events={step: 0.99}),
        signal_date=D, realtime=False, events={step: Decimal("0.99")})
    assert (ref[D].close, ref[D].close_source) == (71_200, "derived")


def test_next_session_is_found_by_session_not_by_position():
    """D-1 and D+1 are looked up by session: a list that skips a real session X never hands the
    session before X the basePrice of the session after X (which is the close of X)."""
    gap, before = date(2026, 9, 15), date(2026, 9, 14)
    frame = edit_frame(kr_breakout_frame(), gap, Close=71_500)
    yahoo = [ts.date() for ts in frame.index]
    # inside the minute window the skipped session's own minute bars show that it traded
    ref = kr_bars.reference_bars(bundle_from(frame, signal_date=D, list_drop=[gap]),
                                 signal_date=D, realtime=True)
    assert gap not in ref
    r = ref[before]
    assert (r.close, r.close_source, r.status) == (None, None, kr_bars.UNVERIFIABLE)
    assert "Close" not in r.exact and r.high is None
    # outside the window the caller names the sessions (the Yahoo frame's dates)
    b = bundle_from(frame, signal_date=D, minute_sessions=2, list_drop=[gap])
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True, expected_sessions=yahoo)[before]
    assert (r.close, r.close_source, r.status) == (None, None, kr_bars.UNVERIFIABLE)
    assert "Close" not in r.exact
    # a non-realtime D whose D+1 the list skips has no close either
    future = kr_breakout_frame(with_future=True)
    b = bundle_from(future, signal_date=D, realtime=False, list_drop=[date(2026, 9, 18)])
    r = kr_bars.reference_bars(b, signal_date=D, realtime=False,
                               expected_sessions=[ts.date() for ts in future.index])[D]
    assert (r.close, r.status) == (None, kr_bars.UNVERIFIABLE) and "Close" not in r.exact


def test_an_unverifiable_next_row_never_gives_an_exact_close():
    """A basePrice(d+1) from a d+1 row that fails its own self-check is not d's close, even
    inside d's band and bounds; an exact regular bar of d is still accepted on its open."""
    day, nxt = date(2026, 9, 15), date(2026, 9, 16)
    frame = edit_frame(kr_breakout_frame(), day, Low=50_000)
    # basePrice(09-16) 55,000 is inside 09-15's band (base 71,200) and its low bounds, but the
    # 09-16 row fails its own band (upper 71,500 < its high 72,300)
    b = bundle_from(frame, signal_date=D, minute_sessions=2, base_override={nxt: 55_000})
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    assert ref[nxt].status == kr_bars.UNVERIFIABLE
    r = ref[day]
    assert (r.close, r.close_source, r.status) == (None, None, kr_bars.UNVERIFIABLE)
    assert "Close" not in r.exact and r.low_bounds == (50_000, 71_200)
    b = bundle_from(frame, signal_date=D, minute_sessions=3, base_override={nxt: 55_000})
    r = kr_bars.reference_bars(b, signal_date=D, realtime=True)[day]
    assert (r.source, r.close, r.low, r.status) == ("minute", 71_200, 50_000,
                                                    kr_bars.OK_SESSION)


def test_stored_bar_that_disagrees_with_the_minute_bar_is_unverifiable():
    """Design §5.3 and §5.9: a regular bar above the list high or below the list low is never
    exact, and a stored bar that differs from tonight's exact minute bar makes the session
    unverifiable (a range row); the minute bar never silently wins or loses."""
    frame, day = kr_breakout_frame(), date(2026, 9, 15)

    def stored(high: int) -> dict:
        return _store(regular_bars=[{"session": day.isoformat(), "open": 71_200, "high": high,
                                     "low": 70_100, "close": 71_200,
                                     "fetched_at": "2026-09-15T21:30:00+09:00", "factor": "1"}])

    for high in (72_900, 72_200):  # above the list high; inside it but not the minute high
        r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, stored=stored(high)),
                                   signal_date=D, realtime=True)[day]
        assert (r.source, r.status, r.high) == ("list", kr_bars.UNVERIFIABLE, None), high
        assert r.high_bounds == (71_200, 72_300) and r.close == 71_200, high
    # alone (no minute bar of the session), a stored high above the list high is not exact
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, minute_sessions=1,
                                           stored=stored(72_900)),
                               signal_date=D, realtime=True)[day]
    assert r.source == "list" and "High" not in r.exact and r.high_bounds == (71_200, 72_300)
    # a stored bar equal to the minute bar stays the reference
    r = kr_bars.reference_bars(bundle_from(frame, signal_date=D, stored=stored(72_300)),
                               signal_date=D, realtime=True)[day]
    assert (r.source, r.status, r.high) == ("stored", kr_bars.OK_SESSION, 72_300)
