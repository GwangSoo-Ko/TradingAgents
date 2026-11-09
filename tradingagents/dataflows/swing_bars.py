"""Daily OHLCV bars for the swing pipeline (spec §3.1 "OHLCV 캐시", "yfinance 자체 캐시").

``load_swing_bars`` downloads raw Yahoo bars with ``auto_adjust=False`` (so
``Close`` is the nominal, split-adjusted close and ``Adj Close`` carries the
dividend adjustment) and keeps its own same-day cache under
``<swing_cache>/bars/<SAFE>-raw.csv`` (+ ``.meta.json``). Every write goes to a
temp file in the same directory and is moved into place with ``os.replace``.
The long-term pipeline's ``{sym}-YFin-data.csv`` is never opened (I4).

``configure_yfinance_cache`` moves yfinance's own sqlite caches (tz, cookie,
isin) to ``<swing_cache>/yfinance``; the swing runner calls it once, before
any yfinance use (I8).

This module holds no policy numbers and never imports ``tradingagents.swing``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from .errors import NoMarketDataError
from .symbols import safe_ticker_component

BAR_COLUMNS = ("Open", "High", "Low", "Close", "Adj Close", "Volume")
PRICE_COLUMNS = ("Open", "High", "Low", "Close")
DEFAULT_LOOKBACK_DAYS = 800
BARS_DIRNAME = "bars"
YF_CACHE_DIRNAME = "yfinance"  # documented location: <swing_cache>/yfinance
_KST = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True)
class SwingBars:
    symbol: str
    frame: pd.DataFrame
    fetched_at: datetime
    from_cache: bool


def configure_yfinance_cache(cache_dir: str | os.PathLike) -> Path:
    """Point yfinance's tz/cookie/isin sqlite caches at ``cache_dir`` and return it."""
    path = Path(cache_dir)
    path.mkdir(parents=True, exist_ok=True)
    yf.set_tz_cache_location(str(path))
    return path


def normalize_bars(raw: pd.DataFrame, *, symbol: str = "?") -> pd.DataFrame:
    """Normalize a Yahoo daily frame to the swing frame convention.

    MultiIndex columns keep level 0; the six ``BAR_COLUMNS`` are required; the
    index becomes naive midnight exchange-local dates (unit ns, name ``Date``),
    sorted, with duplicate dates resolved to the last row; rows whose
    Open/High/Low/Close are all NaN are dropped (a partially-NaN row is kept so
    the Pre-Gate still sees ``BAR_NAN``); every column is float64.
    """
    frame = raw.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    missing = [c for c in BAR_COLUMNS if c not in frame.columns]
    if missing:
        raise NoMarketDataError(symbol, detail=f"bar columns missing: {', '.join(missing)}")
    index = pd.DatetimeIndex(frame.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    index = index.normalize().as_unit("ns")
    data = {c: pd.to_numeric(frame[c], errors="coerce").to_numpy(dtype="float64") for c in BAR_COLUMNS}
    out = pd.DataFrame(data, index=pd.DatetimeIndex(index, name="Date"), columns=list(BAR_COLUMNS))
    out = out.sort_index(kind="mergesort")
    out = out[~out.index.duplicated(keep="last")]
    return out.dropna(how="all", subset=list(PRICE_COLUMNS))


def _cache_paths(cache_dir: Path, symbol: str) -> tuple[Path, Path]:
    stem = f"{safe_ticker_component(symbol)}-raw"
    bars_dir = Path(cache_dir) / BARS_DIRNAME
    return bars_dir / f"{stem}.csv", bars_dir / f"{stem}.meta.json"


def _read_cache(csv_path: Path, meta_path: Path, *, symbol: str, valid_after: datetime,
                wall: datetime, required_start: date) -> tuple[pd.DataFrame, datetime] | None:
    """The cached frame when the cache is valid, else None (never raises)."""
    try:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
        fetched_at = datetime.fromisoformat(meta["fetched_at"])
        start = date.fromisoformat(meta["start"])
        if fetched_at.tzinfo is None or meta.get("symbol") != symbol:
            return None
        if fetched_at < valid_after:
            return None
        if fetched_at.astimezone(_KST).date() != wall.astimezone(_KST).date():
            return None
        if start > required_start:
            return None
        with open(csv_path, encoding="utf-8", newline="") as fh:
            raw = pd.read_csv(fh, index_col=0, parse_dates=True, float_precision="round_trip")
        frame = normalize_bars(raw, symbol=symbol)
        if frame.empty or len(frame) != int(meta["rows"]):
            return None
        return frame, fetched_at
    except (OSError, ValueError, KeyError, TypeError, NoMarketDataError):
        return None


def _atomic_write_text(path: Path, write: Callable[[object], None]) -> None:
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            write(fh)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def load_swing_bars(symbol: str, *, as_of: datetime, cache_dir: Path, valid_after: datetime,
                    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
                    download: Callable[..., pd.DataFrame] | None = None,
                    wall_clock: Callable[[], datetime] | None = None) -> SwingBars:
    """Raw daily bars for ``symbol`` covering ``lookback_days`` before ``as_of``.

    The same-day cache is used only when it was written after ``valid_after``
    (the expected session's confirm time), on the same Asia/Seoul wall date as
    now, and reaches back to the required start. The full normalized history
    is returned; truncation at ``as_of`` belongs to ``quant.sessions.confirmed_frame``.
    """
    wall = (wall_clock or (lambda: datetime.now(timezone.utc)))()
    as_of_date = as_of.astimezone(_KST).date()
    wall_date = wall.astimezone(_KST).date()
    required_start = as_of_date - timedelta(days=lookback_days)
    csv_path, meta_path = _cache_paths(cache_dir, symbol)

    cached = _read_cache(csv_path, meta_path, symbol=symbol, valid_after=valid_after, wall=wall,
                         required_start=required_start)
    if cached is not None:
        return SwingBars(symbol=symbol, frame=cached[0], fetched_at=cached[1], from_cache=True)

    fetch = download if download is not None else yf.download
    end = max(as_of_date, wall_date) + timedelta(days=2)
    raw = fetch(tickers=symbol, start=required_start.isoformat(), end=end.isoformat(),
                interval="1d", auto_adjust=False, actions=False, progress=False, threads=False,
                multi_level_index=False)
    if raw is None or len(raw) == 0:
        raise NoMarketDataError(symbol, detail="yfinance returned no rows")
    frame = normalize_bars(raw, symbol=symbol)
    if frame.empty:
        raise NoMarketDataError(symbol, detail="yfinance returned no rows")

    fetched_at = wall.astimezone(timezone.utc)
    meta = {"symbol": symbol, "fetched_at": fetched_at.isoformat(),
            "start": required_start.isoformat(), "rows": len(frame)}
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(csv_path, frame.to_csv)
    _atomic_write_text(meta_path, lambda fh: json.dump(meta, fh, sort_keys=True))
    return SwingBars(symbol=symbol, frame=frame, fetched_at=fetched_at, from_cache=False)
