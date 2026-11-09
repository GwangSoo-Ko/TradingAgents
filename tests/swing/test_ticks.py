"""KRX/US tick grid, rounding, money units and market-typed output (spec §3.8, §3.9)."""

from __future__ import annotations

from decimal import Decimal

import numpy as np
import pytest

from tradingagents.swing.quant.ticks import (
    KRX_TICK_TABLE,
    D,
    c_ceil,
    ceil_tick,
    ceil_to_unit,
    floor_tick,
    is_on_tick,
    money_out,
    money_unit,
    n_ticks_up,
    price_out,
    tick_down,
    tick_size,
    tick_up,
    to_dec,
)


@pytest.mark.parametrize(
    ("price", "tick"),
    [(1999, 1), (2000, 5), (4995, 5), (5000, 10), (19990, 10), (20000, 50), (49950, 50),
     (50000, 100), (199900, 100), (200000, 500), (499500, 500), (500000, 1000)],
)
def test_tick_size_at_band_edges(price, tick):
    assert tick_size(price, "KR") == tick


def test_floor_and_ceil():
    assert floor_tick(2003, "KR") == 2000
    assert ceil_tick(1999.5, "KR") == 2000
    assert floor_tick(73045, "KR") == 73000
    assert floor_tick(71762.5, "KR") == 71700
    assert ceil_tick(49901, "KR") == 49950
    assert floor_tick(79185, "KR") == 79100
    assert floor_tick(80379.0243, "KR") == 80300


def test_tick_up_down_cross_bands():
    assert tick_up(1999, "KR") == 2000
    assert tick_up(2000, "KR") == 2005
    assert tick_down(2000, "KR") == 1999
    assert tick_down(5000, "KR") == 4995
    assert tick_down(20000, "KR") == 19990
    assert tick_down(50000, "KR") == 49950
    assert tick_down(200000, "KR") == 199900
    assert tick_down(500000, "KR") == 499500
    assert tick_up(4995, "KR") == 5000
    assert tick_up(72300, "KR") == 72400
    assert tick_up(71762.5, "KR") == 71800


def test_is_on_tick():
    assert is_on_tick(73000, "KR") is True
    assert is_on_tick(71750, "KR") is False
    # 2419 is a money amount (risk_per_share), never price-checked; as a price it is off-tick
    assert is_on_tick(2419, "KR") is False
    assert is_on_tick(2000, "KR") is True


def test_band_edges_are_multiples_of_next_tick():
    for (bound, _tick), (_next_bound, next_tick) in zip(
        KRX_TICK_TABLE, KRX_TICK_TABLE[1:], strict=False
    ):
        assert bound is not None
        assert bound % next_tick == 0
    assert KRX_TICK_TABLE[-1][0] is None


def test_rounding_properties_random():
    rng = np.random.default_rng(7)
    exponents = rng.uniform(0.1, 5.95, size=2000)  # log-uniform over [1.26, 891250] hits every band
    prices = [Decimal(str(round(float(10**e), 1))) for e in exponents]
    bands_hit = set()
    for p in prices:
        lo, hi = floor_tick(p, "KR"), ceil_tick(p, "KR")
        assert lo <= p <= hi, p
        assert is_on_tick(lo, "KR") and is_on_tick(hi, "KR"), p
        up, down = tick_up(p, "KR"), tick_down(p, "KR")
        assert up > p and down < p, p
        assert is_on_tick(up, "KR") and is_on_tick(down, "KR"), p
        # nothing on the grid strictly between down and p, or between p and up
        assert tick_up(down, "KR") >= p and tick_down(up, "KR") <= p, p
        bands_hit.add(tick_size(p, "KR"))
    assert bands_hit == {tick for _bound, tick in KRX_TICK_TABLE}


def test_us_ticks():
    assert tick_size(123.45, "US") == Decimal("0.01")
    assert floor_tick("119.56999999", "US") == Decimal("119.56")
    assert tick_up(121.10, "US") == Decimal("121.11")
    assert tick_size("0.5", "US") == Decimal("0.0001")
    assert tick_down(1, "US") == Decimal("0.9999")
    assert is_on_tick(119.80, "US") is True
    assert is_on_tick("119.805", "US") is False


def test_tick_functions_reject_bad_input():
    with pytest.raises(ValueError):
        tick_size(0, "KR")
    with pytest.raises(ValueError):
        tick_size(-5, "US")
    with pytest.raises(ValueError):
        tick_size(100, "JP")
    with pytest.raises(ValueError):
        tick_down(1, "KR")  # no positive KRX price below 1
    with pytest.raises(ValueError):
        n_ticks_up(100, -1, "KR")


def test_c_ceil_examples():
    assert c_ceil(73000, 30, "KR") == 219
    assert c_ceil(72800, 30, "KR") == 219  # 218.4
    assert c_ceil(68600, 30, "KR") == 206  # 205.8
    assert c_ceil("123.45", 10, "US") == Decimal("0.13")  # 0.12345
    assert c_ceil("121.77", 10, "US") == Decimal("0.13")  # 0.12177
    assert money_unit("KR") == 1 and money_unit("US") == Decimal("0.01")
    assert ceil_to_unit("0.12001", "0.01") == Decimal("0.13")


def test_price_and_money_out():
    assert price_out(73000, "KR") == 73000 and type(price_out(73000, "KR")) is int
    assert type(price_out(Decimal("73000.00000000"), "KR")) is int
    with pytest.raises(ValueError):
        price_out(Decimal("71762.5"), "KR")
    assert price_out("123.45", "US") == 123.45 and type(price_out("123.45", "US")) is float
    assert price_out(119.8, "US") == 119.8
    with pytest.raises(ValueError):
        price_out("1.234", "US")
    assert money_out(2419, "KR") == 2419 and type(money_out(2419, "KR")) is int
    assert money_out(Decimal("3.78"), "US") == 3.78
    with pytest.raises(ValueError):
        money_out("3.785", "US")


def test_to_dec_quantizes_floats():
    assert to_dec(2.2000000000000455) == Decimal("2.20000000")
    assert to_dec(71762.5) == Decimal("71762.50000000")
    assert to_dec(3) == Decimal(3)
    assert to_dec("0.13") == Decimal("0.13")
    assert D is to_dec
    # numpy scalars (pandas values in P1) go through the same paths
    assert to_dec(np.float64(2.2000000000000455)) == Decimal("2.20000000")
    assert to_dec(np.int64(73000)) == Decimal(73000)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc", "NaN", Decimal("Infinity")])
def test_to_dec_rejects_non_finite_and_text(bad):
    with pytest.raises(ValueError):
        to_dec(bad)


def test_to_dec_rejects_bool_and_objects():
    with pytest.raises(TypeError):
        to_dec(True)
    with pytest.raises(TypeError):
        to_dec(None)  # type: ignore[arg-type]


def test_n_ticks_up():
    assert n_ticks_up(70800, 3, "KR") == 71100
    assert n_ticks_up(1998, 3, "KR") == 2005
    assert n_ticks_up(73000, 0, "KR") == 73000
