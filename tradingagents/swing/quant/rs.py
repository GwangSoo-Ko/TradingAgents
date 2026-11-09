"""Relative strength against the market index and the ranking-only setup score (spec §3.4).

RS uses adjusted closes (returns frame, §3.3): ``rel_n = ret_n(stock) − ret_n(index)``
for n in 5/20/60 over the dates both frames share, ``rs_line = AdjClose / IndexAdjClose``
and its ``RULES.rs_sma_window``-session SMA. The state is judged on 60 sessions because a
pullback temporarily depresses short-term RS. ``setup_score`` only orders the menu; it
never blocks anything (the spec removed the RESTRICTED score threshold).
"""

from __future__ import annotations

import math

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.rules import RULES

_RS_HORIZONS = (5, 20, 60)


def rs_state(rel60: float, rs_line: float, rs_sma: float) -> str:
    if rel60 > RULES.rs_strong_rel60 and rs_line > rs_sma:
        return C.RS_STRONG
    if rel60 < RULES.rs_weak_rel60 and rs_line < rs_sma:
        return C.RS_WEAK
    return C.RS_NEUTRAL


def relative_strength(stock_ind: pd.DataFrame, index_ind: pd.DataFrame) -> dict | None:
    """RS of the last shared date, or None when the 60-session RS or its SMA is not evaluable."""
    if stock_ind is None or index_ind is None:
        return None
    joined = pd.concat(
        [stock_ind["Adj Close"].rename("stock"), index_ind["Adj Close"].rename("index")],
        axis=1,
        join="inner",
    ).sort_index()
    if len(joined) == 0:
        return None
    rel = {}
    for n in _RS_HORIZONS:
        stock_ret = joined["stock"] / joined["stock"].shift(n) - 1
        index_ret = joined["index"] / joined["index"].shift(n) - 1
        rel[n] = float(stock_ret.iloc[-1] - index_ret.iloc[-1])
    rs_line = joined["stock"] / joined["index"]
    rs_sma = rs_line.rolling(RULES.rs_sma_window, min_periods=RULES.rs_sma_window).mean()
    line_t = float(rs_line.iloc[-1])
    sma_t = float(rs_sma.iloc[-1])
    if any(math.isnan(v) for v in (rel[60], line_t, sma_t)):
        return None
    return {
        "rel5": rel[5],
        "rel20": rel[20],
        "rel60": rel[60],
        "rs_line": line_t,
        "rs_sma": sma_t,
        "state": rs_state(rel[60], line_t, sma_t),
    }


def setup_score_terms(
    *, rs: str, gate: str, range10_atr: float, ext_ema10_atr: float, close: float, hh250: float
) -> tuple[tuple[str, int], ...]:
    """The §3.4 score as ``(label, points)`` terms: the base, then only the terms that apply.

    A comparison with a NaN is false, so a non-finite value adds no term. ``RULES`` is read at
    call time; ``setup_score`` is the clamped sum of these terms.
    """
    terms: list[tuple[str, int]] = [("base", RULES.setup_score_base)]
    if rs == C.RS_STRONG:
        terms.append((f"relative strength {C.RS_STRONG}", RULES.setup_score_rs))
    elif rs == C.RS_WEAK:
        terms.append((f"relative strength {C.RS_WEAK}", -RULES.setup_score_rs))
    if gate == C.GATE_OPEN:
        terms.append((f"gate {C.GATE_OPEN}", RULES.setup_score_open))
    if range10_atr <= RULES.bo_range10_atr_max:
        terms.append(
            (f"range10 at most {RULES.bo_range10_atr_max:g} ATR", RULES.setup_score_compression)
        )
    if ext_ema10_atr > RULES.setup_score_ext_atr:
        terms.append(
            (
                f"more than {RULES.setup_score_ext_atr:g} ATR above EMA10",
                RULES.setup_score_extension,
            )
        )
    if close >= (1 - RULES.setup_score_near_high_frac) * hh250:
        terms.append(
            (
                f"within {RULES.setup_score_near_high_frac:.0%} of the 250-session high",
                RULES.setup_score_near_high,
            )
        )
    return tuple(terms)


def setup_score(
    *, rs: str, gate: str, range10_atr: float, ext_ema10_atr: float, close: float, hh250: float
) -> int:
    """§3.4 score, clamped to 0..100; every weight and threshold comes from
    ``RULES.setup_score_*``."""
    terms = setup_score_terms(
        rs=rs,
        gate=gate,
        range10_atr=range10_atr,
        ext_ema10_atr=ext_ema10_atr,
        close=close,
        hh250=hh250,
    )
    return int(min(100, max(0, sum(value for _, value in terms))))
