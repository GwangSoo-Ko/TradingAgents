"""P4B2-06: the ``default_fetchers()`` Naver KR bar bundle (``kr_daily``) and its store write
(design §5.8, §5.9, §5.13; rulings P-8, P-20, P-24).

``swing_naver.safe_get`` is replaced by ``KrBarsRouter``, which answers the daily list, the KRX
minute bars and the adjusted chart of ``005930`` from ``FRAME`` (700 weekday sessions,
2024-01-12 … 2026-09-17; the first list page ends at 2026-09-17) through
``_kr_bars_fakes.kr_bars_body``. Every call runs inside ``run_config({"data_cache_dir":
<tmp>/cache})`` (the ``cache`` fixture).
"""

from __future__ import annotations

import copy
import dataclasses
import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from tests.swing._fakes import kr_breakout_fetchers, offline_fetchers, us_breakout_fetchers
from tests.swing._kr_bars_fakes import kr_bars_body, list_rows_from
from tests.swing._synthetic import frame_from_columns, kr_breakout_frame, weekdays_ending
from tradingagents.dataflows import swing_bars, swing_naver
from tradingagents.dataflows.config import run_config
from tradingagents.swing import rules
from tradingagents.swing.quant import builder, kr_bars
from tradingagents.swing.quant.sessions import KST

KR = "005930.KS"
CODE = "005930"
LAST = date(2026, 9, 17)
SINCE = date(2024, 8, 1)
MINUTE = {"minute_start": date(2026, 9, 9), "minute_end": date(2026, 9, 17)}
MINUTE_PARAMS = {"chartInfoType": "item", "reutersCode": CODE, "timeFrame": "minute",
                 "startDateTime": "20260909000000", "endDateTime": "20260917235959",
                 "exchangeType": "KRX"}
# daily_list_cursor of FRAME sessions 600, 500, 400, 300, 200 (2026-05-01, 2025-12-12,
# 2025-07-25, 2025-03-07, 2024-10-18)
CUR_600, CUR_500, CUR_400, CUR_300, CUR_200 = (
    "MjAyNjA1MDE", "MjAyNTEyMTI", "MjAyNTA3MjU", "MjAyNTAzMDc", "MjAyNDEwMTg")


def _router_frame() -> pd.DataFrame:
    """700 KR sessions ending 2026-09-17: 400 flat sessions, then ``kr_breakout_frame()``."""
    recent = kr_breakout_frame()
    older = weekdays_ending(recent.index[0].date() - timedelta(days=1), 400)
    n = len(older)
    flat = frame_from_columns(older, [44_100.0] * n, [45_200.0] * n, [43_000.0] * n,
                              [44_100.0] * n, [580_000.0] * n)
    return pd.concat([flat, recent])


FRAME = _router_frame()
ROWS = tuple(list_rows_from(FRAME))  # ascending DailyListRow, ROWS[i] <-> FRAME.iloc[i]
SESSIONS = [r.session for r in ROWS]


class _Resp:
    status_code = 200

    def __init__(self, body) -> None:
        self._body = body

    def json(self):
        return copy.deepcopy(self._body)


class KrBarsRouter:
    """``swing_naver.safe_get`` over ``FRAME``. ``fail`` holds ``(kind, call number)`` pairs
    (1-based per kind): a ``chart`` failure raises ``requests.HTTPError`` (an exhausted 500),
    the others ``requests.ConnectionError``. Any other URL is an ``AssertionError``."""

    def __init__(self) -> None:
        self.kinds = {swing_naver.DAILY_LIST_URL: "list", swing_naver.MINUTE_URL: "minute",
                      swing_naver.ADJUSTED_CHART_URL.format(code=CODE): "chart"}
        self.fail: set[tuple[str, int]] = set()
        self.calls: list[tuple[str, dict, float, int]] = []
        self.counts: Counter = Counter()

    def __call__(self, url, *, params=None, timeout, max_retries):
        params = dict(params or {})
        self.calls.append((url, params, timeout, max_retries))
        if url not in self.kinds:
            raise AssertionError(f"KrBarsRouter: unexpected URL {url!r}")
        kind = self.kinds[url]
        self.counts[kind] += 1
        if (kind, self.counts[kind]) in self.fail:
            exc = requests.HTTPError if kind == "chart" else requests.ConnectionError
            raise exc(f"KrBarsRouter: {kind} call {self.counts[kind]} fails")
        if kind == "list":
            assert params["code"] == CODE and params["size"] == swing_naver.DAILY_LIST_PAGE_SIZE
        if kind == "minute":
            assert params["reutersCode"] == CODE
        return _Resp(kr_bars_body(kind, params, FRAME))

    def asked(self, kind: str) -> list[dict]:
        """The params of every call of one kind, in order."""
        return [params for url, params, *_ in self.calls if self.kinds.get(url) == kind]

    def cursors(self) -> list[str | None]:
        return [params.get("cursor") for params in self.asked("list")]

    def reset(self) -> None:
        self.calls.clear()
        self.counts.clear()


@pytest.fixture
def router(monkeypatch) -> KrBarsRouter:
    rt = KrBarsRouter()
    monkeypatch.setattr(swing_naver, "safe_get", rt)
    return rt


@pytest.fixture
def cache(tmp_path) -> Path:
    path = tmp_path / "cache"
    with run_config({"data_cache_dir": str(path)}):
        yield path


def _store_row(r) -> dict:
    """A stored list row: the ``DailyListRow`` fields, ``session`` as ``YYYY-MM-DD``."""
    return {**dataclasses.asdict(r), "session": r.session.isoformat()}


def _store(cache: Path, rows) -> dict:
    """Save a store holding ``rows`` (``save_kr_bar_store`` stamps ``v``) and return it as
    loaded."""
    swing_naver.save_kr_bar_store(cache, KR, {"list_rows": [_store_row(r) for r in rows],
                                              "regular_bars": [], "events": [],
                                              "events_through": None})
    return swing_naver.load_kr_bar_store(cache, KR)


def _minute_days(bundle) -> list[date]:
    return sorted({bar.at.date() for bar in bundle.minute_bars})


def test_kr_daily_cold_cache_pages_back_to_since(router, cache):
    f = builder.default_fetchers()
    b = f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    # 2024-08-01 lies on the sixth page (2024-05-31 … 2024-10-17); hasNext is still True there
    assert router.cursors() == [None, CUR_600, CUR_500, CUR_400, CUR_300, CUR_200]
    assert b.list_complete is True and b.stored is None
    assert b.list_rows == ROWS[100:] and b.list_rows[0].session == date(2024, 5, 31)
    assert b.list_rows[-1].session == LAST  # the first page (no cursor) holds D (§5.14 #5)
    assert router.asked("minute") == [MINUTE_PARAMS]
    assert _minute_days(b) == SESSIONS[-7:]
    [chart] = router.asked("chart")
    assert chart["startDateTime"] == "202408010000" and chart["endDateTime"].endswith("2359")
    assert chart["endDateTime"] >= "202609172359"  # today in KST
    assert [c.session for c in b.chart_rows] == [d for d in SESSIONS if d >= SINCE]
    assert {(t, r) for _, _, t, r in router.calls} == {(6.0, 2)}
    assert len(router.calls) == 8
    assert f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE) is b  # memo hit (P-8)
    assert len(router.calls) == 8


def test_kr_daily_page_cap_leaves_the_list_incomplete(router, cache, monkeypatch):
    monkeypatch.setattr(builder, "KR_DAILY_LIST_MAX_PAGES", 3)  # read at call time
    b = builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert router.cursors() == [None, CUR_600, CUR_500]
    assert b.list_complete is False and b.list_rows == ROWS[400:]


def test_list_page_cap_is_a_backtest_constant():
    assert builder.KR_DAILY_LIST_MAX_PAGES == rules.KR_DAILY_LIST_MAX_PAGES == 8
    pages = swing_bars.DEFAULT_LOOKBACK_DAYS * 5 / 7 / swing_naver.DAILY_LIST_PAGE_SIZE
    assert math.ceil(pages) + 2 == rules.KR_DAILY_LIST_MAX_PAGES
    assert rules.backtest_constants()["KR_DAILY_LIST_MAX_PAGES"] == 8


def test_kr_daily_pages_to_overlap(router, cache):
    # the store ends 2025-10-03 (session 450), 150 sessions before the first page's oldest row
    # (2026-05-01, session 600): cursor pages from the fetched oldest row until they overlap
    _store(cache, ROWS[100:451])
    b = builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert router.cursors() == [None, CUR_600, CUR_500]
    assert b.list_complete is True and b.list_rows == ROWS[400:]  # fetched rows only (P-24)
    assert [r["session"] for r in b.stored["list_rows"]][0] == "2024-05-31"
    # a store that overlaps but starts after since (2025-03-07): paging goes on from its oldest
    router.reset()
    _store(cache, ROWS[300:451])
    b = builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert router.cursors() == [None, CUR_600, CUR_500, CUR_300, CUR_200]
    assert b.list_complete is True and b.list_rows == ROWS[100:300] + ROWS[400:]


def test_kr_daily_warm_cache_one_list_page(router, cache):
    stored = list(ROWS[100:699])  # since … D-1 (2026-09-16)
    stored[-1] = dataclasses.replace(stored[-1], volume=1)  # kr_bars lets the fetched row win
    payload = _store(cache, stored)
    b = builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert router.asked("list") == [{"code": CODE, "size": 100}]
    assert b.stored == payload and b.stored["v"] == 1 and b.list_complete is True
    assert b.list_rows == ROWS[600:]
    assert b.list_rows[-2].volume == 580_000 and b.stored["list_rows"][-1]["volume"] == 1
    assert router.asked("minute") == [MINUTE_PARAMS] and len(router.asked("chart")) == 1


def test_kr_daily_stops_at_the_first_list_failure_and_memoizes_it(router, cache):
    router.fail = {("list", 1)}
    f = builder.default_fetchers()
    for _ in range(2):
        with pytest.raises(requests.ConnectionError):
            f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert len(router.calls) == 1  # the second call re-raised the memoized failure
    assert router.asked("minute") == [] and router.asked("chart") == []
    # the memo is keyed by the arguments and held per default_fetchers() instance
    other = f.kr_daily(KR, since=SINCE, use_store=True, minute_start=date(2026, 9, 10),
                       minute_end=LAST)
    assert other.list_complete is True and len(router.asked("list")) == 7
    fresh = builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert fresh.list_rows == other.list_rows and len(router.asked("list")) == 13


def test_kr_daily_a_cursor_page_failure_propagates(router, cache):
    router.fail = {("list", 2)}  # never a partial list
    with pytest.raises(requests.ConnectionError):
        builder.default_fetchers().kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert len(router.asked("list")) == 2
    assert router.asked("minute") == [] and router.asked("chart") == []


def test_kr_daily_minute_failure_is_none_not_an_error(router, cache):
    """P-20 (design C12): a failed minute request keeps the bundle; verify then blocks D."""
    router.fail = {("minute", 1)}
    f = builder.default_fetchers()
    b = f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert b.minute_bars is None and len(router.asked("minute")) == 1
    assert b.list_complete is True and b.list_rows == ROWS[100:]
    assert b.chart_rows is not None and len(router.asked("chart")) == 1
    assert f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE) is b


def test_kr_daily_chart_failure_is_none_not_an_error(router, cache):
    router.fail = {("chart", 1)}
    f = builder.default_fetchers()
    b = f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE)
    assert b.chart_rows is None and len(router.asked("chart")) == 1
    assert b.list_complete is True and b.list_rows == ROWS[100:]
    assert _minute_days(b) == SESSIONS[-7:]
    assert f.kr_daily(KR, since=SINCE, use_store=True, **MINUTE) is b  # the bundle is memoized
    assert len(router.asked("chart")) == 1


def test_kr_daily_non_realtime_skips_the_minute_request_the_store_and_the_memo(router, cache):
    _store(cache, ROWS[100:451])  # read, it would stop the paging at the third page
    f = builder.default_fetchers()
    kwargs = {"since": SINCE, "minute_start": None, "minute_end": None, "use_store": False}
    b = f.kr_daily(KR, **kwargs)
    assert router.asked("minute") == [] and b.minute_bars == ()
    assert b.stored is None
    assert router.cursors() == [None, CUR_600, CUR_500, CUR_400, CUR_300, CUR_200]
    assert b.list_complete is True and b.list_rows == ROWS[100:]
    assert len(router.asked("chart")) == 1
    again = f.kr_daily(KR, **kwargs)  # P-8: no memo with use_store=False (the backtest retries)
    assert again is not b and again.list_rows == b.list_rows
    assert len(router.asked("list")) == 12 and len(router.asked("chart")) == 2


def test_kr_daily_store_writes_the_payload(cache):
    payload = {"list_rows": [_store_row(ROWS[-2])], "regular_bars": [], "events": [],
               "events_through": None}
    f = builder.default_fetchers()
    assert f.kr_daily_store(KR, payload) is None
    assert swing_naver.kr_bar_store_path(cache, KR) == cache / "kr_bars" / "005930.KS.json"
    assert swing_naver.load_kr_bar_store(cache, KR) == {**payload, "v": 1}
    with pytest.raises(ValueError):  # allow_nan=False; the caller records the failure
        f.kr_daily_store(KR, {**payload, "events_through": float("nan")})
    assert swing_naver.load_kr_bar_store(cache, KR) == {**payload, "v": 1}  # kept
    assert sorted(p.name for p in (cache / "kr_bars").iterdir()) == ["005930.KS.json"]


def test_existing_fakes_have_no_kr_daily():
    fakes = (kr_breakout_fetchers(), us_breakout_fetchers(), offline_fetchers())
    assert all(fx.kr_daily is None and fx.kr_daily_store is None for fx in fakes)
    names = [fld.name for fld in dataclasses.fields(builder.QuantFetchers)]
    assert names[-2:] == ["kr_daily", "kr_daily_store"]
    real = builder.default_fetchers()
    assert callable(real.kr_daily) and callable(real.kr_daily_store)


def test_kr_daily_looks_up_the_naver_getters_at_call_time(monkeypatch):
    """Carry-forward (pre-flight, P4B2-06): the closure reads ``swing_naver.get_kr_daily_list``
    as a module attribute on each call, like the other ``default_fetchers()`` closures."""

    class Sentinel(Exception):
        pass

    def boom(*args, **kwargs):
        raise Sentinel("patched get_kr_daily_list")

    f = builder.default_fetchers()  # built before the patch
    monkeypatch.setattr(swing_naver, "get_kr_daily_list", boom)
    with pytest.raises(Sentinel):
        f.kr_daily(KR, since=SINCE, minute_start=None, minute_end=None, use_store=False)


def test_same_day_bar_cache_never_moves_since_past_the_lookback(tmp_path):
    """Final review F2, the reported shape: after an old-``as_of`` load (a backtest's first KR
    cell, an old ``--historical`` run) the same-day bar cache starts in 2023, and a later
    ``load_swing_bars`` of the same wall date serves that frame; ``verify_with`` still asks Naver
    only for the last ``FRAME_LOOKBACK_DAYS`` before its own ``as_of``."""
    days = pd.bdate_range("2022-06-01", "2026-09-30")
    served = pd.DataFrame({"Open": 70_000.0, "High": 70_500.0, "Low": 69_500.0,
                           "Close": 70_000.0, "Adj Close": 70_000.0, "Volume": 1_000.0},
                          index=days)

    def download(*, tickers, start, end, **kwargs):
        return served.loc[start:end].copy()

    wall = datetime(2026, 9, 17, 23, 30, tzinfo=KST)
    kw = {"cache_dir": tmp_path, "valid_after": datetime(2000, 1, 1, tzinfo=timezone.utc),
          "download": download, "wall_clock": lambda: wall}
    early = swing_bars.load_swing_bars(KR, as_of=datetime(2025, 6, 2, 21, 30, tzinfo=KST), **kw)
    as_of = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
    late = swing_bars.load_swing_bars(KR, as_of=as_of, **kw)
    assert not early.from_cache and late.from_cache
    assert late.frame.index[0] == early.frame.index[0] and late.frame.index[0].year == 2023
    calls = []

    def kr_daily(ticker, **kwargs):
        calls.append(kwargs)
        raise ConnectionError("fake: recorded only")

    kr_bars.verify_with(SimpleNamespace(kr_daily=kr_daily), KR, late.frame, as_of=as_of,
                        market="KR", realtime=True, use_store=True)
    floor = as_of.date() - timedelta(days=swing_bars.DEFAULT_LOOKBACK_DAYS)
    assert [c["since"] >= floor for c in calls] == [True]
    assert calls[0]["since"] == min(ts.date() for ts in days if ts.date() >= floor)
