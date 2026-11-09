"""Events and exit_before (spec §3.6)."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from tradingagents.dataflows.swing_dart import DartFiling
from tradingagents.dataflows.swing_yahoo import EarningsRow, classify_timing
from tradingagents.swing.quant import events as E
from tradingagents.swing.quant.sessions import holding_window
from tradingagents.swing.quant.types import EventItem

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
SIGNAL = date(2026, 9, 17)
EARNINGS_NAME = "연결재무제표기준영업(잠정)실적(공정공시)"


def _row(when: datetime, as_of: datetime = AS_OF) -> EarningsRow:
    return EarningsRow(when=when, timing=classify_timing(when), is_past=when < as_of)


def _filing(rcept_dt: str, name: str = EARNINGS_NAME, rm: str = "") -> DartFiling:
    d = date(int(rcept_dt[:4]), int(rcept_dt[4:6]), int(rcept_dt[6:]))
    return DartFiling(
        rcept_no=f"{rcept_dt}000001", rcept_dt=d, report_nm=name, rm=rm, corp_name="삼성전자"
    )


def _event(reaction: date, kind: str = "EARNINGS_WINDOW_EST", blocking: bool = True) -> EventItem:
    return EventItem(
        kind=kind,
        date_local=reaction,
        reaction_date=reaction,
        source="dart",
        confidence="estimated",
        blocking=blocking,
    )


def test_quarter_helpers():
    assert E.quarter_end_before(date(2026, 7, 5)) == date(2026, 6, 30)
    assert E.quarter_end_before(date(2026, 6, 30)) == date(2026, 3, 31)
    assert E.quarter_end_before(date(2026, 1, 15)) == date(2025, 12, 31)
    assert E.quarter_end_on_or_before(date(2026, 9, 30)) == date(2026, 9, 30)
    assert E.quarter_end_on_or_before(date(2026, 9, 17)) == date(2026, 6, 30)
    assert E.quarter_end_on_or_before(date(2026, 2, 1)) == date(2025, 12, 31)
    assert E.next_quarter_end(date(2026, 6, 30)) == date(2026, 9, 30)
    assert E.next_quarter_end(date(2026, 12, 31)) == date(2027, 3, 31)


def test_us_reaction_dates():
    assert E.us_reaction_date(_row(datetime(2026, 10, 29, 6, 0, tzinfo=ET))) == date(2026, 10, 29)
    assert E.us_reaction_date(_row(datetime(2026, 10, 29, 16, 30, tzinfo=ET))) == date(2026, 10, 30)
    assert E.us_reaction_date(_row(datetime(2026, 10, 29, 0, 0, tzinfo=ET))) == date(2026, 10, 29)
    assert E.us_reaction_date(_row(datetime(2026, 10, 30, 16, 30, tzinfo=ET))) == date(
        2026, 11, 2
    )  # Fri AMC
    # a UTC timestamp is read on the ET wall clock
    utc_amc = datetime(2026, 10, 29, 20, 30, tzinfo=ZoneInfo("UTC"))  # 16:30 ET
    assert E.us_reaction_date(_row(utc_amc)) == date(2026, 10, 30)


def test_us_events_unknown():
    future = _row(datetime(2026, 10, 29, 16, 30, tzinfo=ET))
    past = _row(datetime(2026, 7, 29, 16, 30, tzinfo=ET))
    assert E.us_earnings_events([future, past], as_of=AS_OF, source_ok=False) == ([], True)
    assert E.us_earnings_events([past], as_of=AS_OF, source_ok=True) == ([], True)
    events, unknown = E.us_earnings_events([future, past], as_of=AS_OF, source_ok=True)
    assert unknown is False
    assert events == [
        EventItem(
            kind="EARNINGS",
            date_local=date(2026, 10, 29),
            reaction_date=date(2026, 10, 30),
            source="yahoo",
            confidence="confirmed",
            blocking=True,
        )
    ]


def test_us_reports_already_past_at_as_of_still_block_the_first_session():
    # as_of 23:00 KST = 10:00 ET on 09-17; the US signal session is 09-16.
    assert E.us_signal_cutoff(AS_OF) == date(2026, 9, 16)
    amc_signal_day = _row(datetime(2026, 9, 16, 16, 30, tzinfo=ET))
    bmo_today = _row(datetime(2026, 9, 17, 6, 0, tzinfo=ET))
    assert amc_signal_day.is_past and bmo_today.is_past
    for row in (amc_signal_day, bmo_today):
        events, unknown = E.us_earnings_events([row], as_of=AS_OF, source_ok=True)
        assert unknown is False
        assert [e.reaction_date for e in events] == [date(2026, 9, 17)]
        exit_before, reason = E.exit_before_for(events, signal_date=date(2026, 9, 16), time_stop=5)
        assert (exit_before, reason) == (date(2026, 9, 17), "EARNINGS")
        assert E.event_too_close(exit_before, signal_date=date(2026, 9, 16), started=False) is True
    # a report that reacted on the signal session itself is already in the bars
    amc_before = _row(datetime(2026, 9, 15, 16, 30, tzinfo=ET))
    assert E.us_earnings_events([amc_before], as_of=AS_OF, source_ok=True) == ([], True)


def test_us_signal_cutoff_steps_back_over_nyse_holidays():
    # 2026-11-27 07:00 KST = 11-26 17:00 ET (Thanksgiving): the last session is 11-25
    as_of = datetime(2026, 11, 27, 7, 0, tzinfo=KST)
    assert E.us_signal_cutoff(as_of) == date(2026, 11, 25)
    amc = _row(datetime(2026, 11, 25, 16, 30, tzinfo=ET), as_of)
    events, unknown = E.us_earnings_events([amc], as_of=as_of, source_ok=True)
    assert [e.reaction_date for e in events] == [date(2026, 11, 26)]
    assert (
        E.event_too_close(events[0].reaction_date, signal_date=date(2026, 11, 25), started=False)
        is True
    )


def test_kr_estimate_spec_golden():
    filings = [_filing("20260705"), _filing("20260410")]
    est = E.kr_earnings_estimate(filings, as_of=AS_OF, signal_date=SIGNAL, source_ok=True)
    assert est == E.KrEarningsEstimate(
        target_quarter=date(2026, 9, 30),
        window=(date(2026, 10, 3), date(2026, 10, 12)),
        reaction_date=date(2026, 10, 3),
        started=False,
        unknown=False,
        basis="history",
    )
    events = E.kr_earnings_events(est)
    assert events == [
        EventItem(
            kind="EARNINGS_WINDOW_EST",
            date_local=date(2026, 10, 3),
            reaction_date=date(2026, 10, 3),
            source="dart",
            confidence="estimated",
            blocking=True,
        )
    ]
    assert E.exit_before_for(events, signal_date=SIGNAL, time_stop=5) == (None, None)
    assert E.event_too_close(None, signal_date=SIGNAL, started=est.started) is False


def test_kr_estimate_uses_earliest_filing_per_quarter_and_ignores_others():
    filings = [
        _filing("20260705"),
        _filing("20260720", "[기재정정]" + EARNINGS_NAME),
        _filing("20260410"),
        _filing("20260801", "주요사항보고서(자기주식취득결정)"),
        _filing("20260708", rm="철"),
        _filing("20260920"),
    ]  # after as_of: ignored
    est = E.kr_earnings_estimate(filings, as_of=AS_OF, signal_date=SIGNAL, source_ok=True)
    assert est.window == (date(2026, 10, 3), date(2026, 10, 12))


def test_kr_estimate_targets_unreported_quarter_in_october():
    as_of = datetime(2026, 10, 5, 23, 0, tzinfo=KST)
    est = E.kr_earnings_estimate(
        [_filing("20260705"), _filing("20260410")],
        as_of=as_of,
        signal_date=date(2026, 10, 5),
        source_ok=True,
    )
    assert est.target_quarter == date(2026, 9, 30)
    assert est.window == (date(2026, 10, 3), date(2026, 10, 12))
    assert est.started is True
    assert est.reaction_date == date(2026, 10, 6)
    assert E.event_too_close(None, signal_date=date(2026, 10, 5), started=est.started) is True


def test_kr_estimate_fallback_and_unknown():
    fallback = E.kr_earnings_estimate(
        [_filing("20260814")], as_of=AS_OF, signal_date=SIGNAL, source_ok=True
    )
    assert fallback.basis == "fallback"
    assert fallback.window == (date(2026, 11, 3), date(2026, 11, 23))
    assert fallback.reaction_date == date(2026, 11, 3)
    assert fallback.unknown is False

    old_single = E.kr_earnings_estimate(
        [_filing("20260410")], as_of=AS_OF, signal_date=SIGNAL, source_ok=True
    )
    assert old_single.unknown is True
    assert E.kr_earnings_events(old_single) == []

    as_of = datetime(2026, 7, 20, 23, 0, tzinfo=KST)
    passed = E.kr_earnings_estimate(
        [_filing("20260410"), _filing("20260115")],
        as_of=as_of,
        signal_date=date(2026, 7, 20),
        source_ok=True,
    )
    assert passed.target_quarter == date(2026, 6, 30)
    assert passed.window == (date(2026, 7, 8), date(2026, 7, 17))
    assert passed.unknown is True
    assert E.kr_earnings_events(passed) == []

    failed = E.kr_earnings_estimate(
        [_filing("20260705"), _filing("20260410")], as_of=AS_OF, signal_date=SIGNAL, source_ok=False
    )
    assert failed.unknown is True
    assert failed.window is None


def test_exit_before_inside_window():
    exit_before, reason = E.exit_before_for(
        [_event(date(2026, 9, 24))], signal_date=SIGNAL, time_stop=5
    )
    assert (exit_before, reason) == (date(2026, 9, 24), "EARNINGS_WINDOW_EST")
    assert (
        E.event_too_close(date(2026, 9, 24), signal_date=SIGNAL, started=False) is False
    )  # 09-18..09-23 = 4
    assert (
        E.event_too_close(date(2026, 9, 21), signal_date=SIGNAL, started=False) is True
    )  # 09-18 only = 1
    assert (
        E.event_too_close(date(2026, 9, 22), signal_date=SIGNAL, started=False) is False
    )  # 2 weekdays


def test_exit_before_takes_the_earliest_blocking_event():
    evs = [
        _event(date(2026, 9, 28)),
        _event(date(2026, 9, 23), kind="EARNINGS"),
        _event(date(2026, 9, 21), blocking=False),
    ]
    assert E.exit_before_for(evs, signal_date=SIGNAL, time_stop=5) == (
        date(2026, 9, 23),
        "EARNINGS",
    )


def test_events_outside_window_never_set_exit_before():
    ev = [_event(date(2026, 10, 3))]
    assert E.exit_before_for(ev, signal_date=SIGNAL, time_stop=5) == (
        None,
        None,
    )  # window ends 09-30
    assert E.exit_before_for(ev, signal_date=SIGNAL, time_stop=7) == (
        None,
        None,
    )  # window ends 10-02
    assert E.in_holding_window(date(2026, 10, 2), SIGNAL, 7) is True
    assert E.in_holding_window(date(2026, 9, 17), SIGNAL, 7) is False  # D itself is not held
    assert E.exit_before_for([_event(date(2026, 9, 17))], signal_date=SIGNAL, time_stop=5) == (
        None,
        None,
    )


@pytest.mark.parametrize("time_stop", [5, 7])
def test_spec_golden_window_ends(time_stop):
    s1, end = holding_window(SIGNAL, time_stop)
    assert s1 == date(2026, 9, 18)
    assert end == {5: date(2026, 9, 30), 7: date(2026, 10, 2)}[time_stop]
