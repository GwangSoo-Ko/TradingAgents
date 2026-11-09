"""Index regime: trend state, realized-vol percentile and the regime gate (spec §3.4).

Every input is a value on the index bars: close and SMAs come from the nominal
frame, the slope is the index's ``sma50_slope10`` and the volatility is the
index's 20-session realized volatility of adjusted closes (``rvol20``, §3.3).
"""

from __future__ import annotations

import math

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.rules import RULES

UPTREND, UPTREND_PULLBACK, DOWNTREND, BEAR, RANGE = C.TREND_STATES

_REGIME_INPUTS = ("Close", "sma20", "sma50", "sma200", "sma50_slope10", "hh250")


def trend_state(
    *, close: float, sma20: float, sma50: float, sma200: float, slope: float, hh250: float
) -> str:
    """The §3.4 trend table. BEAR is checked before DOWNTREND (it is a DOWNTREND with a drawdown)."""
    down = close < sma50 < sma200 and slope < 0
    if down and close < sma200 and 1 - close / hh250 >= RULES.bear_drawdown:
        return BEAR
    if down:
        return DOWNTREND
    if close > sma20 and close > sma50 > sma200 and slope > 0:
        return UPTREND
    if sma50 > sma200 and slope > 0 and close <= sma20 and close > sma200:
        return UPTREND_PULLBACK
    return RANGE


def vol_percentile(rvol: pd.Series, *, rank_window: int = RULES.vol_rank_window) -> float | None:
    """Strictly-below rank of the latest value among the previous ``rank_window − 1`` values.

    ``w`` is the last ``rank_window`` non-NaN values; the result is
    ``100 · count(w[:-1] < w[-1]) / (rank_window − 1)``. An all-equal history gives 0.0.
    Fewer than ``rank_window`` values → None (not evaluable).
    """
    values = rvol.dropna().tolist()
    if len(values) < rank_window:
        return None
    window = values[-rank_window:]
    last = window[-1]
    below = sum(1 for v in window[:-1] if v < last)
    return 100.0 * below / (rank_window - 1)


def regime_gate(trend: str, vol_pct: float) -> str:
    if trend == BEAR or vol_pct >= RULES.vol_closed_pct:
        return C.GATE_CLOSED
    if trend == DOWNTREND or vol_pct >= RULES.vol_restricted_pct:
        return C.GATE_RESTRICTED
    return C.GATE_OPEN


def compute_regime(index_ind: pd.DataFrame, index_symbol: str) -> dict | None:
    """Regime of the last index row, or None when any input is NaN or the vol rank is not evaluable."""
    if index_ind is None or len(index_ind) == 0:
        return None
    row = index_ind.iloc[-1]
    values = {name: float(row[name]) for name in _REGIME_INPUTS}
    if any(math.isnan(v) for v in values.values()):
        return None
    vol_pct = vol_percentile(index_ind["rvol20"])
    if vol_pct is None:
        return None
    close = values["Close"]
    trend = trend_state(
        close=close,
        sma20=values["sma20"],
        sma50=values["sma50"],
        sma200=values["sma200"],
        slope=values["sma50_slope10"],
        hh250=values["hh250"],
    )
    return {
        "index_symbol": index_symbol,
        "trend_state": trend,
        "vol_pct": vol_pct,
        "gate": regime_gate(trend, vol_pct),
        "close": close,
        "sma20": values["sma20"],
        "sma50": values["sma50"],
        "sma200": values["sma200"],
        "slope": values["sma50_slope10"],
        "drawdown": 1 - close / values["hh250"],
    }
