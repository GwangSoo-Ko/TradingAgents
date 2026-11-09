"""US earnings dates for the swing pipeline (spec §3.1 ``get_us_earnings``, §3.6).

Past rows are facts, future rows are schedules. The timing label (BMO / AMC /
UNKNOWN) comes from the America/New_York wall time Yahoo reports; a midnight
time means "time not announced". Korean tickers are out of scope and raise
before any request. Never imports ``tradingagents.swing``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from .errors import VendorOutOfScopeError
from .kr_utils import is_kr_ticker

ET = ZoneInfo("America/New_York")
TIMING_BMO = "BMO"
TIMING_AMC = "AMC"
TIMING_UNKNOWN = "UNKNOWN"
_REGULAR_OPEN = time(9, 30)
_REGULAR_CLOSE = time(16, 0)


@dataclass(frozen=True)
class EarningsRow:
    when: datetime
    timing: str
    is_past: bool


def classify_timing(when: datetime) -> str:
    """00:00 ET → UNKNOWN; before 09:30 → BMO; at or after 16:00 → AMC; otherwise UNKNOWN."""
    local = when.replace(tzinfo=ET) if when.tzinfo is None else when.astimezone(ET)
    wall = local.time()
    if wall == time(0, 0):
        return TIMING_UNKNOWN
    if wall < _REGULAR_OPEN:
        return TIMING_BMO
    if wall >= _REGULAR_CLOSE:
        return TIMING_AMC
    return TIMING_UNKNOWN


def get_us_earnings(ticker: str, as_of: datetime, *, limit: int = 12,
                    ticker_factory: Callable[[str], Any] | None = None) -> list[EarningsRow]:
    """Yahoo earnings dates for a US ticker, ascending, each marked past/future against ``as_of``."""
    if is_kr_ticker(ticker):
        raise VendorOutOfScopeError(ticker, detail="US earnings dates serve US tickers only")
    factory = ticker_factory if ticker_factory is not None else yf.Ticker
    frame = factory(ticker).get_earnings_dates(limit=limit)
    if frame is None or len(frame) == 0:
        return []
    index = pd.DatetimeIndex(frame.index)
    index = index.tz_localize(ET) if index.tz is None else index.tz_convert(ET)
    rows = []
    for stamp in sorted(index):
        when = stamp.to_pydatetime()
        rows.append(EarningsRow(when=when, timing=classify_timing(when), is_past=when < as_of))
    return rows
