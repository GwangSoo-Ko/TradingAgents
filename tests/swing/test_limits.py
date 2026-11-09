"""KRX daily price limits with the corrected §3.8 formula."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tradingagents.swing.quant.ticks import is_on_tick, krx_daily_limits, tick_size


@pytest.mark.parametrize(
    ("base", "expected"),
    [(272000, (190500, 353500)), (55500, (38900, 72100)), (71200, (49900, 92500))],
)
def test_krx_daily_limits_examples(base, expected):
    lower, upper = krx_daily_limits(base)
    assert (lower, upper) == expected
    assert isinstance(lower, Decimal) and isinstance(upper, Decimal)
    assert is_on_tick(lower, "KR") and is_on_tick(upper, "KR")


def test_krx_limits_cross_bands():
    # 272,000 (tick 500): the lower limit falls into the 100-tick band; 55,500 (tick 100): the 50-tick band
    for base, lower_tick in ((272000, 100), (55500, 50)):
        lower, _upper = krx_daily_limits(base)
        assert tick_size(lower, "KR") != tick_size(base, "KR")
        assert tick_size(lower, "KR") == lower_tick


def test_krx_limits_are_within_thirty_percent():
    for base in (1000, 1995, 4990, 19990, 49950, 199900, 499500, 1_250_000):
        lower, upper = krx_daily_limits(base)
        assert lower >= Decimal(base) * Decimal("0.70")
        assert upper <= Decimal(base) * Decimal("1.30")
