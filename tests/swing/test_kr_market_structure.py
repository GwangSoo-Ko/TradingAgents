"""P4B2-01: KRX midpoint prices and the extended after-hours boundaries (design §5.3, §5.5,
C1, C2). Market structure, outside SwingRules."""

from __future__ import annotations

from datetime import date, time
from decimal import Decimal

import pytest

from tradingagents.swing.quant import sessions, ticks


def test_kr_midpoint_definition():
    for v in (85_550, 72_350, 70_050, 4_202, 49_975, 50_050, 199_950, 200_250, 901_500):
        assert ticks.is_kr_midpoint(v), v
    for v in (72_300, 72_330, 4_203, 1_999, 1_234, 50_025, 0, -5, float("nan"),
              float("inf"), "x"):
        assert not ticks.is_kr_midpoint(v), v


def test_kr_price_shape_by_column_and_era():
    s = date(2026, 9, 15)
    assert ticks.kr_price_shape_ok(72_300, session=s, column="Open")
    assert not ticks.kr_price_shape_ok(72_350, session=s, column="Open")
    assert not ticks.kr_price_shape_ok(72_350, session=s, column="Close")
    assert ticks.kr_price_shape_ok(72_350, session=s, column="High")
    assert ticks.kr_price_shape_ok(72_350, session=s, column="Low")
    assert ticks.kr_price_shape_ok(72_350, session=date(2025, 3, 4), column="High")
    assert not ticks.kr_price_shape_ok(72_350, session=date(2025, 3, 3), column="High")
    assert not ticks.kr_price_shape_ok(72_330, session=s, column="High")
    for bad in (0, float("nan"), -1):
        assert not ticks.kr_price_shape_ok(bad, session=s, column="High")
    with pytest.raises(ValueError):
        ticks.kr_price_shape_ok(72_300, session=s, column="Volume")


def test_chart_factor_noise_is_two_truncation_units():
    assert ticks.chart_factor_noise(Decimal(200_000)) == Decimal(2) / Decimal(200_000)
    assert date(2025, 3, 4) == ticks.KRX_MIDPOINT_START


def test_krx_feed_times():
    assert date(2026, 9, 14) == sessions.KRX_EXTENDED_AFTER_HOURS_START
    assert (time(15, 40), time(16, 0), time(20, 0)) == (
        sessions.KR_REGULAR_SESSION_END, sessions.KR_CLOSING_PRICE_SESSION_END,
        sessions.KR_AFTER_HOURS_END)
    assert sessions.MARKET_CLOSE["KR"] < sessions.KR_REGULAR_SESSION_END
