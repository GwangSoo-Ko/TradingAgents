"""Session clocks, weekday projection and date parsing (spec §3.2, §5.3, §5.4, §2.8)."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import pytest

from tradingagents.swing.quant.sessions import (
    EARLIEST_RUN_DATE,
    ET,
    KST,
    add_weekdays,
    confirm_time,
    entry_stale_after,
    first_session_open,
    historical_as_of,
    is_weekday,
    kst_date,
    last_confirmed_weekday,
    manage_stale_after,
    next_weekday,
    parse_aware_iso,
    parse_date_arg,
    prev_weekday,
    weekdays_between,
)


def _kst(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(KST)


def test_confirm_time():
    assert confirm_time(date(2026, 9, 17), "KR").isoformat() == "2026-09-17T16:30:00+09:00"
    assert confirm_time(date(2026, 9, 17), "US").isoformat() == "2026-09-17T16:30:00-04:00"
    # US winter time: 16:00 EST + 30 min
    assert confirm_time(date(2026, 12, 1), "US").isoformat() == "2026-12-01T16:30:00-05:00"


@pytest.mark.parametrize(
    ("as_of", "market", "expected"),
    [
        ("2026-09-17T23:00:00+09:00", "KR", date(2026, 9, 17)),
        ("2026-09-17T23:00:00+09:00", "US", date(2026, 9, 16)),
        ("2026-09-18T07:00:00+09:00", "US", date(2026, 9, 17)),
        ("2026-09-17T16:29:00+09:00", "KR", date(2026, 9, 16)),
        ("2026-09-17T16:30:00+09:00", "KR", date(2026, 9, 17)),
        ("2026-09-19T10:00:00+09:00", "KR", date(2026, 9, 18)),  # Saturday
        ("2026-09-21T09:00:00+09:00", "KR", date(2026, 9, 18)),  # Monday morning
    ],
)
def test_last_confirmed_weekday(as_of, market, expected):
    assert last_confirmed_weekday(_kst(as_of), market) == expected


def test_last_confirmed_weekday_rejects_naive_and_unknown_market():
    with pytest.raises(ValueError):
        last_confirmed_weekday(datetime(2026, 9, 17, 23, 0), "KR")
    with pytest.raises(ValueError):
        last_confirmed_weekday(_kst("2026-09-17T23:00:00+09:00"), "JP")
    with pytest.raises(ValueError):
        kst_date(datetime(2026, 9, 17, 23, 0))


def test_weekday_arithmetic():
    assert is_weekday(date(2026, 9, 18)) and not is_weekday(date(2026, 9, 19))
    assert next_weekday(date(2026, 9, 18)) == date(2026, 9, 21)
    assert prev_weekday(date(2026, 9, 21)) == date(2026, 9, 18)
    assert add_weekdays(date(2026, 9, 18), 0) == date(2026, 9, 18)
    assert add_weekdays(date(2026, 9, 18), 8) == date(2026, 9, 30)
    assert add_weekdays(date(2026, 9, 18), 10) == date(2026, 10, 2)
    assert weekdays_between(date(2026, 9, 18), date(2026, 9, 22)) == 2
    assert weekdays_between(date(2026, 9, 18), date(2026, 9, 18)) == 0
    assert weekdays_between(date(2026, 9, 22), date(2026, 9, 18)) == 0
    with pytest.raises(ValueError):
        add_weekdays(date(2026, 9, 18), -1)


def test_entry_stale_after():
    assert entry_stale_after(date(2026, 9, 17), "KR").isoformat() == "2026-09-21T23:59:59+09:00"
    assert entry_stale_after(date(2026, 9, 16), "US").isoformat() == "2026-09-20T23:59:59-04:00"


def test_manage_stale_after_and_first_open():
    assert manage_stale_after(date(2026, 9, 17), "KR").isoformat() == "2026-09-18T09:00:00+09:00"
    assert manage_stale_after(date(2026, 9, 18), "KR").isoformat() == "2026-09-21T09:00:00+09:00"
    assert manage_stale_after(date(2026, 9, 16), "US").isoformat() == "2026-09-17T09:30:00-04:00"
    assert first_session_open(date(2026, 9, 17), "KR") == manage_stale_after(date(2026, 9, 17), "KR")


def test_historical_as_of():
    assert historical_as_of(date(2026, 9, 17)).isoformat() == "2026-09-17T21:30:00+09:00"


def test_earliest_run_date_is_past_the_kst_anomalies():
    # The runner refuses an earlier DATE: Asia/Seoul had LMT (+08:27:52) before 1908 and DST in
    # 1987-88, and year 1 overflows US conversions. From the bound on, KST is plain +09:00.
    assert date(1990, 1, 1) == EARLIEST_RUN_DATE
    assert historical_as_of(EARLIEST_RUN_DATE).isoformat() == "1990-01-01T21:30:00+09:00"
    assert historical_as_of(date(1907, 1, 2)).utcoffset() != timedelta(hours=9)


def test_kst_date():
    assert kst_date(datetime(2026, 9, 17, 15, 30, tzinfo=timezone.utc)) == date(2026, 9, 18)
    assert kst_date(datetime(2026, 9, 17, 10, 0, tzinfo=ET)) == date(2026, 9, 17)


@pytest.mark.parametrize("value", ["20260917", "2026-09-17"])
def test_parse_date_arg_accepts_two_forms(value):
    assert parse_date_arg(value) == date(2026, 9, 17)


@pytest.mark.parametrize(
    "value",
    ["2026-W38-4", "2026-261", "20260917T00", "２０２６０９１７", "2026-9-17", " 2026-09-17",
     "2026-02-30", "20260230", "", "20260917\n", "2026-09-17\n", "２０２６-09-17"],
)
def test_parse_date_arg_is_interpreter_independent(value):
    # 3.11+ date.fromisoformat reads several of these; the swing parser refuses all of them
    with pytest.raises(ValueError):
        parse_date_arg(value)


def test_parse_aware_iso():
    assert parse_aware_iso("2026-09-17T23:00:00+09:00") == datetime(2026, 9, 17, 23, 0, tzinfo=KST)
    utc = parse_aware_iso("2026-09-17T14:00:00Z")
    assert utc.utcoffset() == timedelta(0)
    assert utc == datetime(2026, 9, 17, 23, 0, tzinfo=KST)
    half = parse_aware_iso("2026-09-17T23:00:00.5+09:00")
    assert half.microsecond == 500000
    assert parse_aware_iso("2026-09-17T23:00:00.123456-04:00").microsecond == 123456


@pytest.mark.parametrize(
    "text",
    ["2026-09-17T23:00:00", "2026-09-17 23:00:00+09:00", "1789776000", "",
     "2026-09-17T23:00+09:00", "2026-09-17T23:00:00+0900", "2026-09-17T23:00:00.1234567+09:00",
     "２０２６-09-17T23:00:00+09:00", "2026-09-17T23:00:00+09:00\n", "2026-13-17T23:00:00+09:00"],
)
def test_parse_aware_iso_rejects(text):
    with pytest.raises(ValueError):
        parse_aware_iso(text)


@pytest.fixture
def new_york_process_tz(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_no_process_tz_dependence(new_york_process_tz):
    assert time.strftime("%Z") in {"EST", "EDT"}
    as_of = _kst("2026-09-17T23:00:00+09:00")
    assert last_confirmed_weekday(as_of, "KR") == date(2026, 9, 17)
    assert last_confirmed_weekday(as_of, "US") == date(2026, 9, 16)
    assert entry_stale_after(date(2026, 9, 17), "KR").isoformat() == "2026-09-21T23:59:59+09:00"
    assert entry_stale_after(date(2026, 9, 16), "US").isoformat() == "2026-09-20T23:59:59-04:00"
    assert historical_as_of(date(2026, 9, 17)).isoformat() == "2026-09-17T21:30:00+09:00"
    assert kst_date(as_of) == date(2026, 9, 17)
