"""P1-02: swing bar normalization, own same-day cache, yfinance cache relocation."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tests.swing._synthetic import kr_breakout_frame
from tradingagents.dataflows import swing_bars
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.dataflows.swing_bars import (
    BAR_COLUMNS,
    configure_yfinance_cache,
    load_swing_bars,
    normalize_bars,
)

KST = ZoneInfo("Asia/Seoul")
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
VALID_AFTER = datetime(2026, 9, 17, 16, 30, tzinfo=KST)


class SpyDownload:
    """Stands in for ``yfinance.download``: records kwargs, returns a copy of ``frame``."""

    def __init__(self, frame: pd.DataFrame):
        self.frame = frame
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.frame.copy()


def _clock(t: datetime):
    return lambda: t


def _load(tmp_path, spy, *, wall, valid_after=VALID_AFTER, as_of=AS_OF, lookback_days=800):
    return load_swing_bars("005930.KS", as_of=as_of, cache_dir=tmp_path, valid_after=valid_after,
                           lookback_days=lookback_days, download=spy, wall_clock=_clock(wall))


def test_normalize_bars_dedupes_sorts_drops_empty_rows():
    tz = ZoneInfo("Asia/Seoul")
    index = pd.DatetimeIndex([
        pd.Timestamp("2026-09-16", tz=tz), pd.Timestamp("2026-09-14", tz=tz),
        pd.Timestamp("2026-09-15", tz=tz), pd.Timestamp("2026-09-16", tz=tz),
        pd.Timestamp("2026-09-17", tz=tz),
    ])
    nan = float("nan")
    rows = [
        [100.0, 110.0, 90.0, 105.0, 105.0, 1000],    # 09-16, superseded by the later duplicate
        [200.0, 210.0, 190.0, 205.0, 205.0, 2000],   # 09-14
        [nan, nan, nan, nan, nan, 0],                 # 09-15 all-NaN holiday row
        [300.0, 310.0, 290.0, 305.0, 305.0, 3000],   # 09-16, last occurrence wins
        [400.0, 410.0, 390.0, 405.0, 405.0, nan],    # 09-17, only Volume NaN: kept
    ]
    columns = pd.MultiIndex.from_tuples([(c, "005930.KS") for c in BAR_COLUMNS],
                                        names=["Price", "Ticker"])
    raw = pd.DataFrame(rows, index=index, columns=columns)

    out = normalize_bars(raw)

    assert list(out.columns) == list(BAR_COLUMNS)
    assert out.index.tz is None
    assert out.index.name == "Date"
    assert list(out.index) == [pd.Timestamp("2026-09-14"), pd.Timestamp("2026-09-16"),
                               pd.Timestamp("2026-09-17")]
    assert out.loc[pd.Timestamp("2026-09-16"), "Close"] == 305.0
    assert math.isnan(out.loc[pd.Timestamp("2026-09-17"), "Volume"])
    assert all(str(t) == "float64" for t in out.dtypes)
    assert str(out.index.dtype) == "datetime64[ns]"


def test_normalize_bars_requires_adj_close():
    raw = kr_breakout_frame().drop(columns=["Adj Close"])
    with pytest.raises(NoMarketDataError):
        normalize_bars(raw)


def test_load_swing_bars_downloads_and_caches_atomically(tmp_path):
    spy = SpyDownload(kr_breakout_frame())
    wall = datetime(2026, 9, 17, 22, 0, tzinfo=KST)

    first = _load(tmp_path, spy, wall=wall)

    assert first.from_cache is False
    assert first.symbol == "005930.KS"
    assert first.fetched_at == wall.astimezone(timezone.utc)
    assert len(spy.calls) == 1
    call = spy.calls[0]
    assert call["tickers"] == "005930.KS"
    assert call["start"] == "2024-07-09"          # 2026-09-17 − 800 days
    assert call["end"] == "2026-09-19"            # max(as_of, wall) KST date + 2 days
    assert call["interval"] == "1d"
    assert call["auto_adjust"] is False
    assert call["actions"] is False
    assert call["multi_level_index"] is False
    assert call["progress"] is False and call["threads"] is False
    csv_path = tmp_path / "bars" / "005930.KS-raw.csv"
    meta_path = tmp_path / "bars" / "005930.KS-raw.meta.json"
    assert csv_path.is_file() and meta_path.is_file()
    assert not [p.name for p in (tmp_path / "bars").iterdir() if ".tmp-" in p.name]
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta == {"symbol": "005930.KS", "fetched_at": "2026-09-17T13:00:00+00:00",
                    "start": "2024-07-09", "rows": 300}

    second = _load(tmp_path, spy, wall=wall + timedelta(minutes=30),
                   valid_after=VALID_AFTER - timedelta(hours=1))

    assert len(spy.calls) == 1
    assert second.from_cache is True
    assert second.fetched_at == first.fetched_at
    pd.testing.assert_frame_equal(second.frame, first.frame, check_exact=True)
    pd.testing.assert_frame_equal(first.frame, normalize_bars(kr_breakout_frame()),
                                  check_exact=True)


def test_bars_cache_validity_and_corruption(tmp_path):
    # (a) written 15:00 KST (a --dev run), needed after the 16:30 confirm time -> refetch
    spy = SpyDownload(kr_breakout_frame())
    case_a = tmp_path / "a"
    _load(case_a, spy, wall=datetime(2026, 9, 17, 15, 0, tzinfo=KST),
          as_of=datetime(2026, 9, 17, 15, 0, tzinfo=KST),
          valid_after=datetime(2026, 9, 16, 16, 30, tzinfo=KST))
    again = _load(case_a, spy, wall=datetime(2026, 9, 17, 21, 30, tzinfo=KST),
                  as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST), valid_after=VALID_AFTER)
    assert len(spy.calls) == 2 and again.from_cache is False

    # (b) written on yesterday's wall date -> refetch
    spy = SpyDownload(kr_breakout_frame())
    case_b = tmp_path / "b"
    yesterday_valid = datetime(2026, 9, 16, 16, 30, tzinfo=KST)
    _load(case_b, spy, wall=datetime(2026, 9, 16, 22, 0, tzinfo=KST), valid_after=yesterday_valid)
    again = _load(case_b, spy, wall=datetime(2026, 9, 17, 8, 0, tzinfo=KST),
                  valid_after=yesterday_valid)
    assert len(spy.calls) == 2 and again.from_cache is False

    # (c) cached start later than the required start -> refetch
    spy = SpyDownload(kr_breakout_frame())
    case_c = tmp_path / "c"
    wall = datetime(2026, 9, 17, 22, 0, tzinfo=KST)
    _load(case_c, spy, wall=wall, lookback_days=100)
    again = _load(case_c, spy, wall=wall, lookback_days=800)
    assert len(spy.calls) == 2 and again.from_cache is False

    # (d) zero-byte CSV -> cache miss, no exception
    spy = SpyDownload(kr_breakout_frame())
    case_d = tmp_path / "d"
    _load(case_d, spy, wall=wall)
    (case_d / "bars" / "005930.KS-raw.csv").write_bytes(b"")
    again = _load(case_d, spy, wall=wall)
    assert len(spy.calls) == 2 and again.from_cache is False
    assert (case_d / "bars" / "005930.KS-raw.csv").stat().st_size > 0

    # (e) unparsable meta -> cache miss, no exception
    spy = SpyDownload(kr_breakout_frame())
    case_e = tmp_path / "e"
    _load(case_e, spy, wall=wall)
    (case_e / "bars" / "005930.KS-raw.meta.json").write_text("{", encoding="utf-8")
    again = _load(case_e, spy, wall=wall)
    assert len(spy.calls) == 2 and again.from_cache is False


def test_load_swing_bars_empty_download_raises(tmp_path):
    spy = SpyDownload(kr_breakout_frame().iloc[0:0])
    with pytest.raises(NoMarketDataError):
        _load(tmp_path, spy, wall=datetime(2026, 9, 17, 22, 0, tzinfo=KST))
    assert not (tmp_path / "bars").exists() or not list((tmp_path / "bars").iterdir())


def test_cache_path_is_under_swing_cache_and_never_long_term(tmp_path):
    spy = SpyDownload(kr_breakout_frame())
    _load(tmp_path, spy, wall=datetime(2026, 9, 17, 22, 0, tzinfo=KST))
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert written == ["bars/005930.KS-raw.csv", "bars/005930.KS-raw.meta.json"]
    assert not list(tmp_path.rglob("*YFin-data.csv"))
    with pytest.raises(ValueError):
        load_swing_bars("../evil", as_of=AS_OF, cache_dir=tmp_path, valid_after=VALID_AFTER,
                        download=spy, wall_clock=_clock(AS_OF))


def test_default_download_is_resolved_at_call_time(tmp_path, monkeypatch):
    spy = SpyDownload(kr_breakout_frame())
    monkeypatch.setattr("yfinance.download", spy)
    bars = load_swing_bars("005930.KS", as_of=AS_OF, cache_dir=tmp_path, valid_after=VALID_AFTER,
                           wall_clock=_clock(AS_OF))
    assert len(spy.calls) == 1 and bars.from_cache is False


def test_configure_yfinance_cache_moves_all_three_caches(tmp_path):
    from yfinance import cache as yf_cache

    managers = (yf_cache._TzDBManager, yf_cache._CookieDBManager, yf_cache._ISINDBManager)
    previous = [m.get_location() for m in managers]
    try:
        path = configure_yfinance_cache(tmp_path / "yf")
        assert path == tmp_path / "yf"
        assert path.is_dir()
        assert [m.get_location() for m in managers] == [str(tmp_path / "yf")] * 3
    finally:
        for manager, location in zip(managers, previous, strict=True):
            manager.set_location(location)
    assert swing_bars.YF_CACHE_DIRNAME == "yfinance"
