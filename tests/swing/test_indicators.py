"""P1-06: indicator conventions pinned by literal outputs (§3.3)."""

from __future__ import annotations

import ast
import json
import math
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from tests.swing._synthetic import (
    append_rows,
    frame_from_columns,
    kr_breakout_frame,
    kr_pullback_frame,
    weekdays_ending,
)
from tradingagents.swing.quant.indicators import (
    INDICATOR_COLUMNS,
    LEVEL_KEYS,
    atr_wilder,
    compute_indicators,
    confirmed_pivots,
    levels_at,
    realized_vol,
    rsi_wilder,
    true_range,
    volume_profile,
    wilder_series,
)
from tradingagents.swing.rules import RULES

ROOT = Path(__file__).resolve().parents[2]
NOMINAL_COLUMNS = ("sma20", "sma50", "sma200", "ema10", "atr14", "hh20_incl", "hh20_prev", "hh15",
                   "hh55", "hh60", "hh250", "ll10", "range10_atr", "ext_ema10_atr", "clv",
                   "sma50_slope10", "gap_adverse", "gap_p99_adverse", "adv20_value",
                   "adv20_shares")


def _flat_frame(highs, lows, closes=None):
    n = len(highs)
    if closes is None:
        closes = [(h + low) / 2 for h, low in zip(highs, lows, strict=True)]
    return frame_from_columns(weekdays_ending(date(2026, 9, 17), n), closes, highs, lows, closes,
                              [1000.0] * n)


def _future_rows(start_after: date, n: int, base: float) -> list[tuple]:
    rows, d = [], start_after
    for k in range(n):
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        close = base + (500.0 if k % 2 else -500.0) + 100.0 * k
        rows.append((d, close, close + 900.0, close - 900.0, close, 650_000.0))
    return rows


def test_wilder_series_seed_and_recursion():
    out = wilder_series([1.0, 2.0, 3.0, 5.0], 2)
    assert math.isnan(out[0])
    assert out[1:] == [1.5, 2.25, 3.625]
    assert all(math.isnan(v) for v in wilder_series([1.0, 2.0], 3))


def test_wilder_atr_literal():
    r = [10.0 * (k + 1) for k in range(16)]
    frame = _flat_frame([1000.0 + x / 2 for x in r], [1000.0 - x / 2 for x in r],
                        [1000.0] * 16)
    assert true_range(frame).tolist() == r
    atr = atr_wilder(frame)
    assert all(math.isnan(v) for v in atr.iloc[:13])
    assert atr.iloc[13] == 75.0
    assert atr.iloc[14] == 80.35714285714286
    assert atr.iloc[15] == 86.04591836734694


def test_wilder_rsi_literal():
    closes = pd.Series([100.0, 102.0, 101.0, 103.0, 102.0, 104.0, 103.0, 105.0, 104.0, 106.0,
                        105.0, 107.0, 106.0, 108.0, 107.0, 109.0])
    rsi = rsi_wilder(closes)
    assert all(math.isnan(v) for v in rsi.iloc[:14])
    assert rsi.iloc[14] == 66.66666666666666
    assert rsi.iloc[15] == 69.76744186046511
    assert rsi_wilder(pd.Series([100.0] * 16)).iloc[15] == 50.0
    assert rsi_wilder(pd.Series([100.0 + i for i in range(16)])).iloc[15] == 100.0


def test_realized_vol_literal():
    closes = pd.Series([100.0 if i % 2 == 0 else 101.0 for i in range(21)])
    vol = realized_vol(closes)
    assert math.isnan(vol.iloc[19])
    assert vol.iloc[20] == pytest.approx(0.16206005771107865, rel=1e-12)


def test_kr_breakout_levels():
    lv = levels_at(compute_indicators(kr_breakout_frame()))
    assert lv["close"] == 71200.0 and lv["high"] == 72300.0 and lv["volume"] == 580000.0
    assert lv["atr14"] == 2200.0
    assert lv["sma50"] == 70780.0
    assert lv["sma200"] == 63932.5
    assert lv["sma20"] == 71200.0
    assert lv["hh20_incl"] == 72300.0
    assert lv["hh20_prev"] == 72300.0
    assert lv["hh250"] == 72300.0
    assert lv["ll10"] == 70100.0
    assert lv["range10_atr"] == 1.0
    assert lv["clv"] == 0.5
    assert lv["gap_p99_adverse"] == 0.0
    assert lv["adv20_value"] == 41296000000.0
    assert lv["adv20_shares"] == 580000.0
    assert lv["ret_5"] == 0.0
    assert lv["ret_60"] == pytest.approx(0.04552129221732737, rel=1e-12)
    assert lv["sma50_slope10"] == pytest.approx(0.007257720222000774, rel=1e-12)
    assert lv["ema10"] == pytest.approx(71198.66384322556, rel=1e-12)
    assert lv["rsi14"] == 100.0
    assert lv["rvol20"] == 0.0
    assert confirmed_pivots(kr_breakout_frame()) == ([270], [])


def test_kr_pullback_levels():
    lv = levels_at(compute_indicators(kr_pullback_frame()))
    assert lv["close"] == 71000.0
    assert lv["rsi14"] == pytest.approx(39.350079927890484, rel=1e-12)
    assert lv["sma20"] == 74625.0
    assert lv["sma50"] == 69570.0
    assert lv["sma200"] == 49942.5
    assert lv["hh15"] == 78700.0
    assert lv["range10_atr"] == 4.0
    assert lv["adv20_shares"] == 535000.0
    assert lv["atr14"] == 2200.0
    assert lv["ll10"] == 69900.0


def test_levels_at_keys_and_nan():
    lv = levels_at(compute_indicators(kr_breakout_frame().iloc[:30]))
    assert tuple(lv) == LEVEL_KEYS
    assert "gap_adverse" not in lv
    assert math.isnan(lv["sma200"]) and math.isnan(lv["hh250"])
    assert lv["sma20"] == pytest.approx(sum(44_200.0 + 100.0 * i for i in range(10, 30)) / 20)
    assert set(INDICATOR_COLUMNS) <= set(compute_indicators(kr_breakout_frame()).columns)


def test_look_ahead_invariance():
    full = kr_breakout_frame(with_future=True)
    head = compute_indicators(full.iloc[:300]).iloc[-1]
    whole = compute_indicators(full).iloc[299]
    pd.testing.assert_series_equal(head, whole, check_exact=True, check_names=False)

    for base in (kr_breakout_frame(), kr_pullback_frame()):
        last = base.index[-1].date()
        extended = append_rows(base, _future_rows(last, 30, float(base["Close"].iloc[-1])))
        assert len(extended) == 330
        pivots = confirmed_pivots(base)
        assert confirmed_pivots(extended.iloc[:300]) == pivots
        wide = confirmed_pivots(extended, lookback=RULES.pivot_lookback + 30)
        assert set(pivots[0]) <= set(wide[0])
        assert set(pivots[1]) <= set(wide[1])
    assert confirmed_pivots(kr_pullback_frame())[0][-1] == 293


def test_dividend_does_not_move_levels():
    plain = kr_pullback_frame()
    adj = plain["Adj Close"].copy()
    adj.iloc[:-50] = adj.iloc[:-50] * 0.97
    dividend = plain.assign(**{"Adj Close": adj})
    a, b = compute_indicators(plain), compute_indicators(dividend)
    for column in NOMINAL_COLUMNS:
        pd.testing.assert_series_equal(a[column], b[column], check_exact=True)
    assert a["ret_60"].iloc[-1] != b["ret_60"].iloc[-1]
    assert a["rsi14"].iloc[-1] != b["rsi14"].iloc[-1]


def test_pivot_ties_choose_first_bar():
    highs = [5.0, 6.0, 9.0, 9.0, 8.0, 7.0]
    assert confirmed_pivots(_flat_frame(highs, [h - 1.0 for h in highs])) == ([2], [])
    lows = [5.0, 4.0, 1.0, 1.0, 2.0, 3.0]
    assert confirmed_pivots(_flat_frame([low + 10.0 for low in lows], lows)) == ([], [2])
    # a peak on t−1 is not confirmed yet (needs i + 2 ≤ t)
    assert confirmed_pivots(_flat_frame([1.0, 2.0, 3.0, 9.0, 1.0], [0.5] * 5))[0] == []
    # lookback: only t − lookback < i is considered
    assert confirmed_pivots(_flat_frame(highs, [h - 1.0 for h in highs]), lookback=2) == ([], [])


def test_no_stockstats_import():
    offenders = []
    for path in (ROOT / "tradingagents" / "swing").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n.split(".")[0] == "stockstats" for n in names):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_volume_profile_values():
    pb = volume_profile(kr_pullback_frame())
    assert pb["prior"] == [400000.0] * 5
    assert [round(x, 4) for x in pb["prior_vs_adv20"]] == [0.7477] * 5
    assert (pb["up_sessions"], pb["down_sessions"]) == (15, 5)
    assert (pb["up_volume"], pb["down_volume"]) == (8700000.0, 2000000.0)
    assert round(pb["up_down_ratio"], 2) == 4.35
    bo = volume_profile(kr_breakout_frame())
    assert bo["prior_vs_adv20"] == [1.0] * 5
    assert (bo["up_sessions"], bo["down_sessions"], bo["up_down_ratio"]) == (0, 0, None)
    json.dumps(pb, allow_nan=False)
    loud = kr_pullback_frame()                       # a provisional signal row must not count
    loud.iloc[-1, loud.columns.get_loc("Volume")] = 9e9
    loud.iloc[-1, loud.columns.get_loc("Close")] = 1.0
    assert volume_profile(loud) == pb


def test_volume_profile_degenerate_frames():
    frame = kr_pullback_frame()
    short = volume_profile(frame.iloc[-10:])
    assert short["up_sessions"] is None and short["up_down_ratio"] is None
    gap = frame.copy()
    gap.iloc[-3, gap.columns.get_loc("Volume")] = float("nan")  # D−2
    assert volume_profile(gap)["prior"][1] is None
    silent = frame.assign(Volume=0.0)
    assert volume_profile(silent)["prior_vs_adv20"] == [None] * 5
    assert volume_profile(silent)["up_down_ratio"] is None
    tiny = volume_profile(frame.iloc[-3:])                  # a listing three sessions old
    assert tiny["prior"] == [400000.0, 400000.0, None, None, None]
    assert tiny["prior_vs_adv20"] == [None] * 5
    assert (tiny["up_sessions"], tiny["down_sessions"], tiny["up_volume"]) == (None, None, None)
    json.dumps(tiny, allow_nan=False)
    hole = frame.copy()
    hole.iloc[-12, hole.columns.get_loc("Volume")] = float("nan")  # in the ADV20 base only
    assert volume_profile(hole)["prior"] == [400000.0] * 5
    assert volume_profile(hole)["prior_vs_adv20"] == [None] * 5
