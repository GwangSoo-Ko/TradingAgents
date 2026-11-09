"""F1 / C-3 test samples (P4A-03, P4A-04; ruling R-68): the breakout fakes with one bogus D bar.

``bogus_bar_fetchers`` edits one row of 005930.KS (an on-tick bar the KRX band can still refuse)
and serves the Naver trend from the TRUE frame, so the delayed cross-check of the earlier sessions
passes and only the band test can fail (spec §3.2). The Naver basic is the night's fresh quote
(``kr_manage_fetchers``), so the same fetchers serve an ENTRY build and a MANAGE night.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from tests.swing._fakes import KR_INDEX, KR_TICKER, KST, bars_from, kr_trend_payload
from tests.swing._manage_samples import kr_manage_fetchers
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tradingagents.dataflows.swing_naver import Notice, NoticeList, parse_trend
from tradingagents.swing.quant.builder import QuantFetchers

BAND_COLUMNS = ("Open", "High", "Low", "Close")


def all_four(x: float) -> dict[str, float]:
    """An O=H=L=C bar at ``x``."""
    return dict.fromkeys(BAND_COLUMNS, x)


def bogus_bar_fetchers(day: str, prices: Mapping[str, float], *, volume: float | None = None,
                       notices: Sequence[tuple[str, str]] | None = None, complete: bool = True,
                       basic: dict | None = None, **fetch: Any) -> QuantFetchers:
    """``kr_manage_fetchers`` over the breakout frame with the ``day`` row edited.

    ``prices`` keys are among Open, High, Low, Close ("Close" also sets "Adj Close"); ``volume``
    sets "Volume". ``notices`` are (ISO KST datetime, title) pairs served as one
    ``NoticeList(complete=complete, pages_fetched=1)``; ``basic`` replaces fields of the night's
    fresh Naver basic; ``fetch`` overrides any other fetcher.
    """
    true = kr_breakout_frame(with_future=True)
    frame = true.copy()
    row = pd.Timestamp(day)
    for column, value in prices.items():
        if column not in BAND_COLUMNS:
            raise ValueError(f"not a band column: {column!r}")
        frame.loc[row, column] = float(value)
        if column == "Close":
            frame.loc[row, "Adj Close"] = float(value)
    if volume is not None:
        frame.loc[row, "Volume"] = float(volume)

    def kr_flow(ticker: str, as_of: datetime) -> list:
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(kr_trend_payload(true, bizdate=bizdate), as_of)

    overrides: dict[str, Any] = {
        "bars": bars_from({KR_TICKER: frame, KR_INDEX: kr_index_frame(with_future=True)}),
        "kr_flow": kr_flow,
    }
    if notices is not None:
        rows = tuple(Notice(datetime_kst=datetime.fromisoformat(when).replace(tzinfo=KST),
                            title=title) for when, title in notices)
        listing = NoticeList(notices=rows, complete=complete, pages_fetched=1)
        overrides["kr_notices"] = lambda ticker, as_of: listing
    overrides.update(fetch)
    return kr_manage_fetchers(basic=basic, **overrides)
