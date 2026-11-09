"""Regime, relative strength and setup score (spec §3.4)."""

from __future__ import annotations

import dataclasses

import pandas as pd
import pytest

from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    kr_pullback_frame,
    us_breakout_frame,
)
from tradingagents.swing import contract as C
from tradingagents.swing.quant import regime, rs
from tradingagents.swing.quant.indicators import compute_indicators, levels_at
from tradingagents.swing.rules import RULES


def _v(close, sma20, sma50, sma200, slope, hh250):
    return {
        "close": close,
        "sma20": sma20,
        "sma50": sma50,
        "sma200": sma200,
        "slope": slope,
        "hh250": hh250,
    }


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (_v(110.0, 105.0, 100.0, 90.0, 0.01, 112.0), "UPTREND"),
        (_v(98.0, 102.0, 100.0, 90.0, 0.01, 112.0), "UPTREND_PULLBACK"),
        (_v(90.0, 92.0, 95.0, 100.0, -0.01, 100.0), "DOWNTREND"),  # drawdown 0.10
        (_v(75.0, 80.0, 95.0, 100.0, -0.01, 100.0), "BEAR"),  # drawdown 0.25
        (_v(100.0, 100.0, 100.0, 100.0, 0.0, 100.0), "RANGE"),
        # falling below a still-rising SMA50 is neither an uptrend nor a pullback above SMA200
        (_v(85.0, 95.0, 100.0, 90.0, 0.01, 112.0), "RANGE"),
    ],
)
def test_trend_states_table(values, expected):
    assert expected in C.TREND_STATES
    assert regime.trend_state(**values) == expected


@pytest.mark.parametrize(
    ("trend", "vol_pct", "gate"),
    [
        ("UPTREND", 50.0, "OPEN"),
        ("UPTREND", 80.0, "RESTRICTED"),
        ("DOWNTREND", 10.0, "RESTRICTED"),
        ("UPTREND", 95.0, "CLOSED"),
        ("BEAR", 10.0, "CLOSED"),
        ("RANGE", 79.9, "OPEN"),
    ],
)
def test_regime_gate_table(trend, vol_pct, gate):
    assert regime.regime_gate(trend, vol_pct) == gate


def test_vol_percentile_strict_rank():
    n = RULES.vol_rank_window
    decreasing = pd.Series([float(n - i) for i in range(n + 8)])
    increasing = pd.Series([float(i) for i in range(n + 8)])
    constant = pd.Series([0.2] * (n + 8))
    assert regime.vol_percentile(decreasing) == 0.0
    assert regime.vol_percentile(increasing) == 100.0
    assert regime.vol_percentile(constant) == 0.0
    assert regime.vol_percentile(pd.Series([0.1] * (n - 1))) is None
    # NaNs (indicator warm-up) are dropped before the window is taken
    padded = pd.Series([float("nan")] * 20 + [float(i) for i in range(n)])
    assert regime.vol_percentile(padded) == 100.0
    # small window literal: last 4 vs [1, 3, 2, 5] -> 3 strictly below of 4
    assert regime.vol_percentile(pd.Series([1.0, 3.0, 2.0, 5.0, 4.0]), rank_window=5) == 75.0


def test_kr_index_regime_is_open_uptrend():
    out = regime.compute_regime(compute_indicators(kr_index_frame()), "^KS11")
    assert out is not None
    assert out["index_symbol"] == "^KS11"
    assert out["trend_state"] == "UPTREND"
    assert out["vol_pct"] == 0.0
    assert out["gate"] == "OPEN"
    assert out["close"] == 2649.5
    assert out["sma20"] == 2644.75
    assert out["sma50"] == 2637.25
    assert out["sma200"] == 2599.75
    assert out["slope"] > 0
    assert out["drawdown"] == pytest.approx(1 - 2649.5 / 2654.5)
    assert set(out) == {
        "index_symbol",
        "trend_state",
        "vol_pct",
        "gate",
        "close",
        "sma20",
        "sma50",
        "sma200",
        "slope",
        "drawdown",
    }


def test_regime_is_none_when_not_evaluable():
    # 249 rows: hh250 (a 250-session max) is NaN on the last row
    assert regime.compute_regime(compute_indicators(kr_index_frame().iloc[:249]), "^KS11") is None
    # 265 rows: every level exists but only 245 rvol20 values (< 252) -> no vol rank
    assert regime.compute_regime(compute_indicators(kr_index_frame().iloc[:265]), "^KS11") is None


def test_rs_kr_breakout_is_neutral():
    out = rs.relative_strength(
        compute_indicators(kr_breakout_frame()), compute_indicators(kr_index_frame())
    )
    assert out is not None
    assert out["rel60"] == pytest.approx(0.034068724933494555, rel=1e-12)
    assert out["rs_line"] == pytest.approx(26.872994904699, rel=1e-12)
    assert out["rs_sma"] == pytest.approx(26.838214443256607, rel=1e-12)
    assert out["state"] == "NEUTRAL"
    assert set(out) == {"rel5", "rel20", "rel60", "rs_line", "rs_sma", "state"}


def test_rs_kr_pullback_is_strong():
    out = rs.relative_strength(
        compute_indicators(kr_pullback_frame()), compute_indicators(kr_index_frame())
    )
    assert out["rel60"] == pytest.approx(0.25640457557331, rel=1e-12)
    assert out["state"] == "STRONG"


def test_rs_uses_shared_dates_only_and_needs_the_sma_window():
    stock = compute_indicators(kr_breakout_frame())
    index = compute_indicators(kr_index_frame())
    # dropping the stock's last 10 rows moves "today" back to the last shared date
    out = rs.relative_strength(stock.iloc[:-10], index)
    ref = rs.relative_strength(stock.iloc[:-10], index.iloc[:-10])
    assert out == ref
    # fewer shared rows than rs_sma_window -> not evaluable
    assert rs.relative_strength(stock.iloc[-40:], index.iloc[-40:]) is None


@pytest.mark.parametrize(
    ("rel60", "line", "sma", "state"),
    [
        (0.06, 1.1, 1.0, "STRONG"),
        (0.06, 0.9, 1.0, "NEUTRAL"),
        (0.05, 1.1, 1.0, "NEUTRAL"),
        (-0.06, 0.9, 1.0, "WEAK"),
        (-0.06, 1.1, 1.0, "NEUTRAL"),
        (-0.05, 0.9, 1.0, "NEUTRAL"),
    ],
)
def test_rs_state_table(rel60, line, sma, state):
    assert rs.rs_state(rel60, line, sma) == state


def test_setup_score_examples():
    # §5.3 example: 50 + 10 (OPEN) + 10 (compression); 71,200 < 0.9 x 79,400
    assert (
        rs.setup_score(
            rs="NEUTRAL",
            gate="OPEN",
            range10_atr=1.0,
            ext_ema10_atr=0.0,
            close=71200.0,
            hh250=79400.0,
        )
        == 70
    )
    # KR breakout scenario: + 10 near the 52-week high (hh250 72,300)
    assert (
        rs.setup_score(
            rs="NEUTRAL",
            gate="OPEN",
            range10_atr=1.0,
            ext_ema10_atr=0.0,
            close=71200.0,
            hh250=72300.0,
        )
        == 80
    )
    # KR pullback: STRONG + OPEN + compression (4.0 <= 4.0) + near high (71,000 >= 70,830)
    assert (
        rs.setup_score(
            rs="STRONG",
            gate="OPEN",
            range10_atr=4.0,
            ext_ema10_atr=-1.33,
            close=71000.0,
            hh250=78700.0,
        )
        == 100
    )
    worst = rs.setup_score(
        rs="WEAK", gate="RESTRICTED", range10_atr=5.0, ext_ema10_atr=2.0, close=50.0, hh250=100.0
    )
    assert worst == 20
    assert 0 <= worst <= 100


def test_setup_score_clamps_to_0_100(monkeypatch):
    monkeypatch.setattr(rs, "RULES", dataclasses.replace(RULES, setup_score_base=95))
    assert (
        rs.setup_score(
            rs="STRONG", gate="OPEN", range10_atr=1.0, ext_ema10_atr=0.0, close=100.0, hh250=100.0
        )
        == 100
    )
    monkeypatch.setattr(rs, "RULES", dataclasses.replace(RULES, setup_score_base=5))
    assert (
        rs.setup_score(
            rs="WEAK", gate="CLOSED", range10_atr=5.0, ext_ema10_atr=3.0, close=50.0, hh250=100.0
        )
        == 0
    )


def test_setup_score_is_never_a_gate_input():
    lv = levels_at(compute_indicators(us_breakout_frame()))
    kwargs = {
        "rs": "STRONG",
        "range10_atr": lv["range10_atr"],
        "ext_ema10_atr": lv["ext_ema10_atr"],
        "close": lv["close"],
        "hh250": lv["hh250"],
    }
    restricted = rs.setup_score(gate="RESTRICTED", **kwargs)
    opened = rs.setup_score(gate="OPEN", **kwargs)
    assert restricted == 90  # 50 + 20 (STRONG) + 10 (compression) + 10 (near high), no OPEN bonus
    assert opened == 100
    assert isinstance(restricted, int)  # a rank, never a reason code


def test_setup_score_terms_sum_to_the_score():
    kw = {"range10_atr": 4.0, "ext_ema10_atr": -1.33, "close": 71000.0, "hh250": 78700.0}
    terms = rs.setup_score_terms(rs="STRONG", gate="OPEN", **kw)
    assert terms == (("base", 50), ("relative strength STRONG", 20), ("gate OPEN", 10),
                     ("range10 at most 4 ATR", 10), ("within 10% of the 250-session high", 10))
    assert rs.setup_score(rs="STRONG", gate="OPEN", **kw) == 100
    weak = rs.setup_score_terms(rs="WEAK", gate="CLOSED", range10_atr=5.0, ext_ema10_atr=3.0,
                                close=50.0, hh250=100.0)
    assert weak == (("base", 50), ("relative strength WEAK", -20),
                    ("more than 1.5 ATR above EMA10", -10))
