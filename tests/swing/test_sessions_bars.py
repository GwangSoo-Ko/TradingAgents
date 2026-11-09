"""P1-05: confirmed frames, expected last session, NYSE table, calendar warnings, holding window."""

from __future__ import annotations

import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from tests.swing._synthetic import kr_breakout_frame, kr_index_frame, us_breakout_frame
from tradingagents.swing import contract as C
from tradingagents.swing.quant.sessions import (
    NYSE_FULL_DAY_HOLIDAYS,
    NYSE_TABLE_END,
    NYSE_TABLE_START,
    confirmed_frame,
    expected_last_session,
    holding_window,
    is_nyse_holiday,
    last_confirmed_weekday,
    prev_session,
    session_dates,
    us_calendar_warnings,
)

KST = ZoneInfo("Asia/Seoul")


def _kst(*args) -> datetime:
    return datetime(*args, tzinfo=KST)


def test_confirmed_frame_drops_partial_session():
    us = us_breakout_frame(partial_today=True)
    assert us.index[-1] == pd.Timestamp("2026-09-17")
    at_night = confirmed_frame(us, "US", _kst(2026, 9, 17, 23, 0))
    assert at_night.index[-1] == pd.Timestamp("2026-09-16")
    assert len(at_night) == 300
    next_morning = confirmed_frame(us, "US", _kst(2026, 9, 18, 7, 0))
    assert next_morning.index[-1] == pd.Timestamp("2026-09-17")
    assert len(next_morning) == 301

    kr = kr_breakout_frame(with_future=True)
    assert confirmed_frame(kr, "KR", _kst(2026, 9, 17, 23, 0)).index[-1] == pd.Timestamp(
        "2026-09-17")
    assert confirmed_frame(kr, "KR", _kst(2026, 9, 17, 16, 29)).index[-1] == pd.Timestamp(
        "2026-09-16")
    assert confirmed_frame(kr, "KR", _kst(2026, 9, 17, 16, 30)).index[-1] == pd.Timestamp(
        "2026-09-17")
    assert list(confirmed_frame(kr, "KR", _kst(2026, 9, 17, 23, 0)).columns) == list(kr.columns)
    assert confirmed_frame(kr.iloc[0:0], "KR", _kst(2026, 9, 17, 23, 0)).empty
    assert session_dates(kr)[:2] == [date(2025, 7, 25), date(2025, 7, 28)]


def test_expected_last_session_kr_realtime_and_historical():
    assert expected_last_session("KR", _kst(2026, 9, 17, 23, 0), realtime=True,
                                 local_traded_at=_kst(2026, 9, 17, 20, 0),
                                 index_frame=None) == (date(2026, 9, 17), ())
    assert expected_last_session("KR", _kst(2026, 9, 17, 23, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (None, ())
    index = kr_index_frame(with_future=True)
    assert expected_last_session("KR", _kst(2026, 9, 17, 21, 30), realtime=False,
                                 local_traded_at=_kst(2026, 9, 25, 20, 0),
                                 index_frame=index) == (date(2026, 9, 17), ())
    assert expected_last_session("KR", _kst(2026, 9, 17, 16, 0), realtime=False,
                                 local_traded_at=None, index_frame=index) == (date(2026, 9, 16), ())
    assert expected_last_session("KR", _kst(2026, 9, 17, 21, 30), realtime=False,
                                 local_traded_at=None, index_frame=None) == (None, ())
    assert expected_last_session("KR", _kst(2026, 9, 17, 21, 30), realtime=False,
                                 local_traded_at=None, index_frame=index.iloc[0:0]) == (None, ())


def test_expected_last_session_us_holidays():
    # 07:00 KST on 09-08 is 18:00 ET on Labor Day (Mon 09-07)
    assert expected_last_session("US", _kst(2026, 9, 8, 7, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (date(2026, 9, 4), ())
    # 07:00 KST on 11-27 is 17:00 ET on Thanksgiving (Thu 11-26)
    assert expected_last_session("US", _kst(2026, 11, 27, 7, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (date(2026, 11, 25), ())
    # Good Friday 2027-03-26
    assert expected_last_session("US", _kst(2027, 3, 27, 7, 0), realtime=False,
                                 local_traded_at=None, index_frame=None)[0] == date(2027, 3, 25)
    # an ordinary night: US D-1
    assert expected_last_session("US", _kst(2026, 9, 17, 23, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (date(2026, 9, 16), ())
    assert len(NYSE_FULL_DAY_HOLIDAYS) == 20
    assert all(NYSE_TABLE_START <= d <= NYSE_TABLE_END and d.weekday() < 5
               for d in NYSE_FULL_DAY_HOLIDAYS)
    assert is_nyse_holiday(date(2027, 12, 24)) and not is_nyse_holiday(date(2027, 12, 31))


def test_calendar_warnings():
    assert us_calendar_warnings(_kst(2027, 11, 2, 23, 0)) == (C.CALENDAR_TABLE_EXPIRING,)
    assert us_calendar_warnings(_kst(2027, 11, 1, 14, 0)) == (C.CALENDAR_TABLE_EXPIRING,)
    assert us_calendar_warnings(_kst(2027, 11, 1, 7, 0)) == ()      # still 2027-10-31 in ET
    assert us_calendar_warnings(_kst(2028, 1, 5, 23, 0)) == (C.CALENDAR_TABLE_EXPIRED,)
    assert us_calendar_warnings(_kst(2026, 9, 17, 23, 0)) == ()
    # Sat 2028-01-01: the projected session is Fri 2027-12-31, still inside the table
    assert expected_last_session("US", _kst(2028, 1, 1, 23, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (
        date(2027, 12, 31), (C.CALENDAR_TABLE_EXPIRING,))
    assert expected_last_session("US", _kst(2028, 1, 5, 23, 0), realtime=True,
                                 local_traded_at=None, index_frame=None) == (
        date(2028, 1, 4), (C.CALENDAR_TABLE_EXPIRED,))


def test_weekday_rule_signal_without_bars(monkeypatch):
    assert last_confirmed_weekday(_kst(2026, 9, 17, 23, 0), "KR") == date(2026, 9, 17)
    assert last_confirmed_weekday(_kst(2026, 9, 17, 23, 0), "US") == date(2026, 9, 16)
    with monkeypatch.context() as mp:
        mp.setenv("TZ", "America/New_York")
        time.tzset()
        shifted = expected_last_session("US", _kst(2026, 9, 8, 7, 0), realtime=True,
                                        local_traded_at=None, index_frame=None)
    time.tzset()
    assert shifted == (date(2026, 9, 4), ())


def test_holding_window():
    assert holding_window(date(2026, 9, 17), 5) == (date(2026, 9, 18), date(2026, 9, 30))
    assert holding_window(date(2026, 9, 17), 7) == (date(2026, 9, 18), date(2026, 10, 2))
    assert holding_window(date(2026, 9, 18), 5) == (date(2026, 9, 21), date(2026, 10, 1))


def test_prev_session():
    dates = [date(2026, 9, 15), date(2026, 9, 16), date(2026, 9, 17)]
    assert prev_session(dates, date(2026, 9, 17)) == date(2026, 9, 16)
    assert prev_session(dates, date(2026, 9, 15)) is None
    assert prev_session(dates, date(2026, 9, 20)) == date(2026, 9, 17)
    assert prev_session([], date(2026, 9, 17)) is None
