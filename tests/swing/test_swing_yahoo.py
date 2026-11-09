"""P1-02: US earnings timing and parsing (fake ``yfinance.Ticker``, no network)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradingagents.dataflows.errors import VendorOutOfScopeError
from tradingagents.dataflows.swing_yahoo import classify_timing, get_us_earnings

ET = ZoneInfo("America/New_York")
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))


class FakeTicker:
    def __init__(self, frame):
        self.frame = frame
        self.limits: list[int] = []

    def get_earnings_dates(self, limit=12):
        self.limits.append(limit)
        return self.frame


def _earnings_frame(stamps):
    index = pd.DatetimeIndex([pd.Timestamp(s) for s in stamps], name="Earnings Date")
    return pd.DataFrame({"EPS Estimate": [1.0] * len(stamps), "Reported EPS": [None] * len(stamps),
                         "Surprise(%)": [None] * len(stamps)}, index=index)


def test_classify_timing():
    assert classify_timing(datetime(2026, 10, 29, 6, 0, tzinfo=ET)) == "BMO"
    assert classify_timing(datetime(2026, 10, 29, 16, 30, tzinfo=ET)) == "AMC"
    assert classify_timing(datetime(2026, 10, 29, 0, 0, tzinfo=ET)) == "UNKNOWN"
    assert classify_timing(datetime(2026, 10, 29, 12, 0, tzinfo=ET)) == "UNKNOWN"
    assert classify_timing(datetime(2026, 10, 29, 16, 0, tzinfo=ET)) == "AMC"
    assert classify_timing(datetime(2026, 10, 29, 9, 29, tzinfo=ET)) == "BMO"
    # 20:30 UTC on 2026-10-29 is 16:30 EDT
    assert classify_timing(datetime(2026, 10, 29, 20, 30, tzinfo=ZoneInfo("UTC"))) == "AMC"


def test_get_us_earnings_parses_and_marks_past():
    fake = FakeTicker(_earnings_frame(["2026-10-29 16:30-04:00", "2026-07-29 16:30-04:00"]))
    seen: list[str] = []

    def factory(symbol):
        seen.append(symbol)
        return fake

    rows = get_us_earnings("ACME", AS_OF, ticker_factory=factory)

    assert seen == ["ACME"]
    assert fake.limits == [12]
    assert [r.when for r in rows] == [datetime(2026, 7, 29, 16, 30, tzinfo=ET),
                                      datetime(2026, 10, 29, 16, 30, tzinfo=ET)]
    assert [r.when.utcoffset().total_seconds() for r in rows] == [-4 * 3600, -4 * 3600]
    assert [r.is_past for r in rows] == [True, False]
    assert [r.timing for r in rows] == ["AMC", "AMC"]


def test_get_us_earnings_scope_guard():
    calls: list[str] = []

    def factory(symbol):
        calls.append(symbol)
        raise AssertionError("must not be called")

    with pytest.raises(VendorOutOfScopeError):
        get_us_earnings("005930.KS", AS_OF, ticker_factory=factory)
    assert calls == []


def test_get_us_earnings_none_is_empty():
    assert get_us_earnings("ACME", AS_OF, ticker_factory=lambda s: FakeTicker(None)) == []
    assert get_us_earnings("ACME", AS_OF,
                           ticker_factory=lambda s: FakeTicker(_earnings_frame([]))) == []


def test_default_ticker_is_resolved_at_call_time(monkeypatch):
    fake = FakeTicker(_earnings_frame(["2026-10-29 06:00-04:00"]))
    monkeypatch.setattr("yfinance.Ticker", lambda symbol: fake)
    rows = get_us_earnings("ACME", AS_OF)
    assert [(r.timing, r.is_past) for r in rows] == [("BMO", False)]
