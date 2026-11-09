"""Deterministic synthetic daily-bar frames for the swing quant tests (P1-02 … P1-22).

Every frame follows the swing frame convention: a sorted, unique ``DatetimeIndex``
of naive midnight exchange-local dates (unit ``ns``, name ``Date``) and exactly
the six float64 columns ``Open, High, Low, Close, Adj Close, Volume``.
The numbers are chosen so the golden values in the quant tests are exact:
KR prices are multiples of 100 (on the KRX tick grid in every band they use).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import pandas as pd

BAR_COLUMNS = ("Open", "High", "Low", "Close", "Adj Close", "Volume")
KR_LAST_DATE = date(2026, 9, 17)
US_LAST_DATE = date(2026, 9, 16)
N_ROWS = 300
KR_FUTURE_ROWS = (
    (date(2026, 9, 18), 71300.0, 72600.0, 71000.0, 72400.0, 700_000.0),
    (date(2026, 9, 21), 72500.0, 75000.0, 72300.0, 74800.0, 700_000.0),
    (date(2026, 9, 22), 74900.0, 77500.0, 74500.0, 77200.0, 700_000.0),
    (date(2026, 9, 23), 77300.0, 80500.0, 77000.0, 80000.0, 700_000.0),
    (date(2026, 9, 24), 80000.0, 80800.0, 79500.0, 80200.0, 700_000.0),
    (date(2026, 9, 25), 80200.0, 80900.0, 79800.0, 80500.0, 700_000.0),
)
US_PARTIAL_ROW = (date(2026, 9, 17), 120.00, 120.50, 119.80, 120.20, 900_000.0)


def weekdays_ending(end: date, n: int) -> list[date]:
    """The ``n`` weekdays (Mon–Fri) on or before ``end``, ascending."""
    out: list[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def frame_from_columns(dates, opens, highs, lows, closes, volumes, adj_closes=None) -> pd.DataFrame:
    """Build a swing bar frame; ``Adj Close`` defaults to ``Close``."""
    index = pd.DatetimeIndex(pd.to_datetime(list(dates))).as_unit("ns")
    index.name = "Date"
    adj = closes if adj_closes is None else adj_closes
    data = {
        "Open": list(opens),
        "High": list(highs),
        "Low": list(lows),
        "Close": list(closes),
        "Adj Close": list(adj),
        "Volume": list(volumes),
    }
    return pd.DataFrame(data, index=index, columns=list(BAR_COLUMNS)).astype("float64")


def append_rows(frame: pd.DataFrame, rows: Sequence[tuple]) -> pd.DataFrame:
    """Append ``(date, O, H, L, C, V)`` rows (``Adj Close = C``) to a copy of ``frame``."""
    if not rows:
        return frame.copy()
    extra = frame_from_columns(
        [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
        [r[3] for r in rows], [r[4] for r in rows], [r[5] for r in rows],
    )
    return pd.concat([frame, extra])


def _kr_dates() -> list[date]:
    return weekdays_ending(KR_LAST_DATE, N_ROWS)


def _us_dates() -> list[date]:
    return weekdays_ending(US_LAST_DATE, N_ROWS)


def kr_breakout_frame(*, with_future: bool = False) -> pd.DataFrame:
    """300 KR sessions ending 2026-09-17: a 100-KRW/day climb, then a 30-session flat base at 71,200."""
    closes = [44_200.0 + 100.0 * i if i < 270 else 71_200.0 for i in range(N_ROWS)]
    opens = [closes[0] - 100.0] + closes[:-1]
    frame = frame_from_columns(
        _kr_dates(), opens, [c + 1_100.0 for c in closes], [c - 1_100.0 for c in closes],
        closes, [580_000.0] * N_ROWS,
    )
    return append_rows(frame, KR_FUTURE_ROWS) if with_future else frame


def kr_pullback_frame() -> pd.DataFrame:
    """300 KR sessions ending 2026-09-17: flat 40,000, a 400-KRW/day climb to 77,600, six 1,100 down days."""
    closes: list[float] = []
    for i in range(N_ROWS):
        if i < 200:
            closes.append(40_000.0)
        elif i <= 293:
            closes.append(40_000.0 + 400.0 * (i - 199))
        else:
            closes.append(77_600.0 - 1_100.0 * (i - 293))
    opens = [closes[0]] + closes[:-1]
    volumes = [580_000.0 if i < 294 else 400_000.0 for i in range(N_ROWS)]
    return frame_from_columns(
        _kr_dates(), opens, [c + 1_100.0 for c in closes], [c - 1_100.0 for c in closes],
        closes, volumes,
    )


def us_breakout_frame(*, partial_today: bool = False) -> pd.DataFrame:
    """300 US sessions ending 2026-09-16: a 10-cent/day climb, then a flat base at 120.00."""
    closes = [round(120.00 - 0.10 * (269 - i), 2) if i < 270 else 120.00 for i in range(N_ROWS)]
    opens = [round(closes[0] - 0.10, 2)] + closes[:-1]
    frame = frame_from_columns(
        _us_dates(), opens, [round(c + 1.10, 2) for c in closes],
        [round(c - 1.10, 2) for c in closes], closes, [2_500_000.0] * N_ROWS,
    )
    return append_rows(frame, [US_PARTIAL_ROW]) if partial_today else frame


def index_linear_frame(dates: Sequence[date], *, base: float, step: float,
                       half_range: float) -> pd.DataFrame:
    """A linear index: close_i = base + step·i, Open = previous close, High/Low = close ± half_range."""
    closes = [base + step * i for i in range(len(dates))]
    opens = [closes[0] - step] + closes[:-1] if closes else []
    return frame_from_columns(
        dates, opens, [c + half_range for c in closes], [c - half_range for c in closes],
        closes, [1_000_000.0] * len(closes),
    )


def kr_index_frame(*, with_future: bool = False) -> pd.DataFrame:
    """^KS11 stand-in on the KR dates (including the six future dates when ``with_future``)."""
    dates = _kr_dates() + ([r[0] for r in KR_FUTURE_ROWS] if with_future else [])
    return index_linear_frame(dates, base=2500.0, step=0.5, half_range=5.0)


def us_index_frame(*, partial_today: bool = False) -> pd.DataFrame:
    """SPY stand-in on the US dates (plus 2026-09-17 when ``partial_today``)."""
    dates = _us_dates() + ([US_PARTIAL_ROW[0]] if partial_today else [])
    return index_linear_frame(dates, base=500.0, step=0.1, half_range=1.0)
