"""Swing indicators (spec §3.3) — pandas only, no stockstats.

Conventions (they fix the golden numbers):

* Every level or series compared with prices is computed on the NOMINAL frame
  (Yahoo ``Close``/``High``/``Low``/``Open``: split-adjusted, not dividend-adjusted).
  Returns, RSI and realized volatility use ``Adj Close`` only.
* Wilder ATR/RSI: the seed is the simple mean of the first 14 values (true
  ranges, or gains/losses), then ``x_t = x_{t−1} + (v_t − x_{t−1})/14``. This is
  not ``ewm(adjust=False)`` run from the first bar.
* Realized volatility: the 20-session standard deviation (``ddof=1``) of daily
  log returns of the adjusted close, times √252.
* Every rolling window uses ``min_periods`` equal to its size; every column at
  row t depends only on rows ≤ t, and a pivot at i is confirmed only when
  i + ``pivot_fractal_bars`` ≤ t (look-ahead invariance).
* ``adv20_*`` use sessions D−20..D−1 (``shift(1)``): signal-day volume is
  provisional and never feeds a rule. The 260-session minimum is the builder's.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from tradingagents.swing.rules import RULES

INDICATOR_COLUMNS = ("sma20", "sma50", "sma200", "ema10", "atr14", "hh20_incl", "hh20_prev",
                     "hh15", "hh55", "hh60", "hh250", "ll10", "range10_atr", "ext_ema10_atr",
                     "clv", "sma50_slope10", "gap_adverse", "gap_p99_adverse", "adv20_value",
                     "adv20_shares", "ret_5", "ret_15", "ret_20", "ret_60", "rsi14", "rvol20")
_BAR_LEVEL_KEYS = (("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close"),
                   ("volume", "Volume"))
LEVEL_KEYS = tuple(k for k, _ in _BAR_LEVEL_KEYS) + tuple(
    c for c in INDICATOR_COLUMNS if c != "gap_adverse")
_ANNUALIZATION = math.sqrt(252)
# Display windows of ``volume_profile`` (§3.3): computed evidence for the brief, never a rule input.
VOLUME_PRIOR_SESSIONS = 5
VOLUME_BASE_SESSIONS = 20


def wilder_series(values: Sequence[float], n: int = 14) -> list[float]:
    """NaN for positions < n−1; position n−1 = mean(values[:n]); then Wilder's recursion."""
    vals = [float(v) for v in values]
    out = [math.nan] * len(vals)
    if len(vals) < n:
        return out
    x = sum(vals[:n]) / n
    out[n - 1] = x
    for i in range(n, len(vals)):
        x = x + (vals[i] - x) / n
        out[i] = x
    return out


def true_range(frame: pd.DataFrame) -> pd.Series:
    """Row 0 = H−L; afterwards max(H−L, |H−C₋₁|, |L−C₋₁|) (NaN in, NaN out)."""
    high, low, close = frame["High"], frame["Low"], frame["Close"]
    prev_close = close.shift(1)
    hl = high - low
    tr = pd.concat([hl, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(
        axis=1, skipna=False)
    first = pd.Series(np.arange(len(frame)) == 0, index=frame.index)
    return tr.where(~first, hl).rename("tr")


def atr_wilder(frame: pd.DataFrame, n: int = 14) -> pd.Series:
    return pd.Series(wilder_series(true_range(frame).tolist(), n), index=frame.index,
                     name="atr14", dtype="float64")


def rsi_wilder(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder RSI: averages seeded with the mean of diffs 1..n (at position n); NaN before n.

    ``RSI = 100 − 100/(1 + g/l)``; with ``l == 0`` it is 100.0 when ``g > 0`` else 50.0.
    """
    diffs = close.diff().tolist()[1:]
    gains = [max(d, 0.0) if not math.isnan(d) else math.nan for d in diffs]
    losses = [max(-d, 0.0) if not math.isnan(d) else math.nan for d in diffs]
    avg_gain = [math.nan] + wilder_series(gains, n)
    avg_loss = [math.nan] + wilder_series(losses, n)
    out = []
    for gain, loss in zip(avg_gain[: len(close)], avg_loss[: len(close)], strict=True):
        if math.isnan(gain) or math.isnan(loss):
            out.append(math.nan)
        elif loss == 0:
            out.append(100.0 if gain > 0 else 50.0)
        else:
            out.append(100.0 - 100.0 / (1.0 + gain / loss))
    return pd.Series(out, index=close.index, name="rsi14", dtype="float64")


def realized_vol(close: pd.Series, window: int = RULES.vol_window) -> pd.Series:
    log_ret = np.log(close / close.shift(1))
    return log_ret.rolling(window, min_periods=window).std(ddof=1) * _ANNUALIZATION


def adjusted_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Dividend-adjusted copy for return-based work: O/H/L × (Adj Close / Close), Close = Adj Close."""
    factor = frame["Adj Close"] / frame["Close"]
    return frame.assign(Open=frame["Open"] * factor, High=frame["High"] * factor,
                        Low=frame["Low"] * factor, Close=frame["Adj Close"])


def _rolling_max(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).max()


def _rolling_min(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).min()


def _rolling_mean(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def compute_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    """``frame`` plus every ``INDICATOR_COLUMNS`` column (see the module docstring)."""
    open_, high, low = frame["Open"], frame["High"], frame["Low"]
    close, volume, adj = frame["Close"], frame["Volume"], frame["Adj Close"]
    prev_close = close.shift(1)

    sma50 = _rolling_mean(close, 50)
    ema10 = close.ewm(span=10, adjust=False, min_periods=10).mean()
    atr14 = atr_wilder(frame, 14)
    bar_range = high - low
    gap_adverse = ((prev_close - open_) / prev_close).clip(lower=0.0)

    cols = {
        "sma20": _rolling_mean(close, 20),
        "sma50": sma50,
        "sma200": _rolling_mean(close, 200),
        "ema10": ema10,
        "atr14": atr14,
        "hh20_incl": _rolling_max(high, 20),
        "hh20_prev": _rolling_max(high.shift(1), 20),
        "hh15": _rolling_max(high, 15),
        "hh55": _rolling_max(high, 55),
        "hh60": _rolling_max(high, 60),
        "hh250": _rolling_max(high, 250),
        "ll10": _rolling_min(low, 10),
        "range10_atr": (_rolling_max(high, 10) - _rolling_min(low, 10)) / atr14,
        "ext_ema10_atr": (close - ema10) / atr14,
        "clv": ((close - low) / bar_range.where(bar_range != 0)).where(bar_range != 0, 0.5),
        "sma50_slope10": sma50 / sma50.shift(10) - 1.0,
        "gap_adverse": gap_adverse,
        "gap_p99_adverse": gap_adverse.rolling(RULES.gap_window,
                                               min_periods=RULES.gap_window).quantile(0.99),
        "adv20_value": _rolling_mean((close * volume).shift(1), 20),
        "adv20_shares": _rolling_mean(volume.shift(1), 20),
        "ret_5": adj / adj.shift(5) - 1.0,
        "ret_15": adj / adj.shift(15) - 1.0,
        "ret_20": adj / adj.shift(20) - 1.0,
        "ret_60": adj / adj.shift(60) - 1.0,
        "rsi14": rsi_wilder(adj, 14),
        "rvol20": realized_vol(adj, RULES.vol_window),
    }
    return frame.assign(**{name: cols[name].astype("float64") for name in INDICATOR_COLUMNS})


def _finite(left: list[float], right: list[float], value: float) -> bool:
    return not any(math.isnan(v) for v in (*left, *right, value))


def confirmed_pivots(frame: pd.DataFrame, *, lookback: int = RULES.pivot_lookback,
                     bars: int = RULES.pivot_fractal_bars) -> tuple[list[int], list[int]]:
    """Positional indices of confirmed fractal pivots with ``t − lookback < i ≤ t − bars``.

    High pivot: ``H_i > max(H_{i−bars..i−1})`` and ``H_i ≥ max(H_{i+1..i+bars})`` (left strict,
    right non-strict, so a run of equal highs pivots on its first bar). Low pivot mirrors it.
    """
    highs = frame["High"].tolist()
    lows = frame["Low"].tolist()
    t = len(frame) - 1
    pivot_highs: list[int] = []
    pivot_lows: list[int] = []
    for i in range(max(bars, t - lookback + 1), t - bars + 1):
        left_h, right_h = highs[i - bars:i], highs[i + 1:i + bars + 1]
        left_l, right_l = lows[i - bars:i], lows[i + 1:i + bars + 1]
        high_ok = _finite(left_h, right_h, highs[i])
        if high_ok and highs[i] > max(left_h) and highs[i] >= max(right_h):
            pivot_highs.append(i)
        low_ok = _finite(left_l, right_l, lows[i])
        if low_ok and lows[i] < min(left_l) and lows[i] <= min(right_l):
            pivot_lows.append(i)
    return pivot_highs, pivot_lows


def levels_at(ind: pd.DataFrame, t: int = -1) -> dict[str, float]:
    """``LEVEL_KEYS`` → float at positional row ``t`` (NaN preserved)."""
    row = ind.iloc[t]
    out = {key: float(row[col]) for key, col in _BAR_LEVEL_KEYS}
    out.update({c: float(row[c]) for c in INDICATOR_COLUMNS if c != "gap_adverse"})
    return out


def _finite_or_none(x: float) -> float | None:
    return float(x) if math.isfinite(x) else None


def volume_profile(frame: pd.DataFrame) -> dict[str, Any]:
    """Pre-signal volume evidence for the brief (§3.3): display only, never a rule input.

    Reads the nominal ``Close`` and ``Volume`` and never the signal row (its volume is
    provisional). ``prior`` holds the volumes of the ``VOLUME_PRIOR_SESSIONS`` rows before the
    last (D−1 first) and ``prior_vs_adv20`` each of them over the mean volume of exactly the
    ``VOLUME_BASE_SESSIONS`` rows before the last (the ``adv20_shares`` rule: ``None`` with fewer
    rows, a NaN among them or a mean that is not positive and finite). The up/down fields sum the
    base window's volume by whether each close is above or below its own previous close (flat
    counts as neither) and are ``None`` with fewer than ``VOLUME_BASE_SESSIONS + 2`` rows. Every
    NaN is ``None``, so the result is JSON-native.
    """
    volume = [float(v) for v in frame["Volume"].tolist()]
    close = [float(c) for c in frame["Close"].tolist()]
    before = volume[:-1]
    prior: list[float | None] = []
    for k in range(1, VOLUME_PRIOR_SESSIONS + 1):
        prior.append(_finite_or_none(before[-k]) if k <= len(before) else None)

    adv: float | None = None
    if len(before) >= VOLUME_BASE_SESSIONS:
        window = before[-VOLUME_BASE_SESSIONS:]
        mean = sum(window) / VOLUME_BASE_SESSIONS
        if all(math.isfinite(v) for v in window) and math.isfinite(mean) and mean > 0:
            adv = mean
    vs_adv = [None if adv is None or v is None else v / adv for v in prior]

    out: dict[str, Any] = {
        "prior": prior, "prior_vs_adv20": vs_adv, "up_sessions": None, "down_sessions": None,
        "up_volume": None, "down_volume": None, "up_down_ratio": None,
    }
    if len(volume) < VOLUME_BASE_SESSIONS + 2:
        return out
    ups = downs = 0
    up_volume = down_volume = 0.0
    for i in range(len(volume) - 1 - VOLUME_BASE_SESSIONS, len(volume) - 1):
        c, p, v = close[i], close[i - 1], volume[i]
        if not (math.isfinite(c) and math.isfinite(p) and math.isfinite(v)):
            continue
        if c > p:
            ups, up_volume = ups + 1, up_volume + v
        elif c < p:
            downs, down_volume = downs + 1, down_volume + v
    ratio = up_volume / down_volume if down_volume > 0 and math.isfinite(down_volume) else None
    out.update(up_sessions=ups, down_sessions=downs, up_volume=up_volume,
               down_volume=down_volume, up_down_ratio=ratio)
    return out
