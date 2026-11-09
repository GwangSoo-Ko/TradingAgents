"""The backtest source memo (spec §6.6; rulings R-31, R-48, R-72, R-79).

``swing_naver.safe_get`` is replaced by the scripted ``NaverRouter``; every build runs inside
``run_config(bt_cfg(tmp_path))``. A memo cell must equal a live cell of the same night, a memo
hit makes no request, and a failure is never stored.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime

import pytest

from tests.swing._backtest_samples import bt_cfg, plan_lines, run_bt
from tests.swing._backtest_sources import KR_CODE, DartRouter, NaverRouter
from tests.swing._fakes import ET, KR_I_FILINGS, offline_fetchers
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS
from tradingagents.dataflows import swing_dart, swing_naver
from tradingagents.dataflows.config import run_config
from tradingagents.dataflows.swing_naver import (
    BASIC_URL,
    DISCLOSURE_URL,
    NEWS_URL,
    PAGE_SIZE,
    TREND_URL,
    NoticeList,
)
from tradingagents.dataflows.swing_yahoo import EarningsRow, classify_timing
from tradingagents.swing import contract as C
from tradingagents.swing.quant import builder
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.sessions import KST, historical_as_of

KR = "005930.KS"
AS_OF = datetime(2026, 9, 17, 21, 30, tzinfo=KST)
BUDGET = {"timeout": 6.0, "max_retries": 2}
NAVER_SOURCES = ("kr_quote", "kr_flow", "kr_notices", "kr_notices_historical", "kr_news")
FIVE_DAYS = [date(2026, 9, d) for d in (14, 15, 16, 17, 18)]


@pytest.fixture
def router(monkeypatch):
    rt = NaverRouter()
    monkeypatch.setattr(swing_naver, "safe_get", rt)
    return rt


def _cell(fetchers, day: date):
    return build_quant(KR, as_of=historical_as_of(day), mode=C.MODE_ENTRY, book=None,
                       position=None, track_record="", executable=False, fetchers=fetchers,
                       realtime=False)


def _live() -> builder.QuantFetchers:
    real = builder.default_fetchers()
    return dataclasses.replace(offline_fetchers(),
                               **{name: getattr(real, name) for name in NAVER_SOURCES})


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, float, int]] = []

    def __call__(self, url, *, params=None, timeout, max_retries):
        self.calls.append((url, dict(params or {}), timeout, max_retries))
        return NaverRouter()(url, params=params, timeout=timeout, max_retries=max_retries)


def _raiser(*args, **kwargs):
    raise AssertionError("the module safe_get was called")


def test_naver_fetchers_take_a_get_keyword(monkeypatch):
    monkeypatch.setattr(swing_naver, "safe_get", _raiser)
    rec = _Recorder()
    swing_naver.get_kr_quote_status(KR, AS_OF, **BUDGET, get=rec)
    swing_naver.get_kr_investor_flow(KR, AS_OF, **BUDGET, get=rec)
    swing_naver.get_kr_exchange_notices(KR, AS_OF, window_days=30, max_pages=1, **BUDGET, get=rec)
    swing_naver.fetch_kr_news(KR, AS_OF.replace(day=10), AS_OF, max_pages=1, **BUDGET, get=rec)
    assert rec.calls == [
        (BASIC_URL.format(code=KR_CODE), {}, 6.0, 2),
        (TREND_URL.format(code=KR_CODE), {"pageSize": 21, "bizdate": "20260918"}, 6.0, 2),
        (DISCLOSURE_URL.format(code=KR_CODE), {"page": 1, "pageSize": PAGE_SIZE}, 6.0, 2),
        (NEWS_URL.format(code=KR_CODE), {"pageSize": PAGE_SIZE, "page": 1}, 6.0, 2),
    ]
    module_get = NaverRouter()
    monkeypatch.setattr(swing_naver, "safe_get", module_get)
    swing_naver.get_kr_quote_status(KR, AS_OF, **BUDGET)
    swing_naver.get_kr_investor_flow(KR, AS_OF, **BUDGET)
    swing_naver.get_kr_exchange_notices(KR, AS_OF, window_days=30, max_pages=1, **BUDGET)
    swing_naver.fetch_kr_news(KR, AS_OF.replace(day=10), AS_OF, max_pages=1, **BUDGET)
    assert [url for url, _ in module_get.calls] == [url for url, *_ in rec.calls]


def test_memo_cells_equal_live_cells(tmp_path, router):
    with run_config(bt_cfg(tmp_path)):
        memo = builder.BacktestSources(base=offline_fetchers()).fetchers()
        live = _live()
        for day in FIVE_DAYS:
            memo_state = _cell(memo, day).to_state()
            assert memo_state == _cell(live, day).to_state(), day
            assert memo_state["sources"]["kr_notices"] == "OK"
            assert memo_state["sources"]["news"] == "OK"
            assert memo_state["sources"]["kr_quote"] == "NOT_PIT"


def test_memo_request_bounds(tmp_path, router):
    with run_config(bt_cfg(tmp_path)):
        sources = builder.BacktestSources(base=offline_fetchers())
        memo = sources.fetchers()
        for day in FIVE_DAYS:
            _cell(memo, day)
        stats = sources.stats()
        assert set(stats) == set(builder.BACKTEST_SOURCE_COUNTERS)
        assert (stats["naver_basic"], stats["naver_trend"]) == (1, 5)
        assert (stats["us_earnings"], stats["identity"]) == (0, 0)
        # no prefetch here: every cell's B and I list is the base's call (one page each, P4A-13)
        assert stats["dart_pages"] == 10
        assert stats["naver_disclosure"] == router.distinct("disclosure") == 2
        assert stats["naver_news"] == router.distinct("news") == 3
        assert len(router.asked("disclosure")) == 2 and len(router.asked("news")) == 3
        memo_calls = dict(router.counts)
        router.calls.clear()
        router.counts.clear()
        live = _live()
        for day in FIVE_DAYS:
            _cell(live, day)
        assert dict(router.counts) == {"basic": 5, "trend": 5, "disclosure": 10, "news": 11}
        assert all(router.counts[k] > memo_calls[k] for k in ("basic", "disclosure", "news"))


def test_memo_never_stores_a_failure(tmp_path, monkeypatch):
    router = NaverRouter(fail={("basic", 1)})
    monkeypatch.setattr(swing_naver, "safe_get", router)
    with run_config(bt_cfg(tmp_path)):
        sources = builder.BacktestSources(base=offline_fetchers())
        memo = sources.fetchers()
        first = _cell(memo, date(2026, 9, 14))
        assert first.sources["kr_quote"] == "UNAVAILABLE"
        assert first.source_detail["kr_quote"] == "ConnectionError"
        second = _cell(memo, date(2026, 9, 15))
        assert second.sources["kr_quote"] == "NOT_PIT"
        _cell(memo, date(2026, 9, 16))
        assert sources.stats()["naver_basic"] == 2
        assert router.counts["basic"] == 2


def test_memo_never_stores_an_empty_or_unexpected_page(tmp_path, monkeypatch):
    """Ruling R-79: an empty first notice page and a news answer that is not a list (a soft
    outage) reach that cell alone; the next cell asks again and reads what a live run
    reads."""
    router = NaverRouter(bodies={("disclosure", 1): [], ("news", 1): {"error": "busy"}})
    monkeypatch.setattr(swing_naver, "safe_get", router)
    with run_config(bt_cfg(tmp_path)):
        sources = builder.BacktestSources(base=offline_fetchers())
        memo = sources.fetchers()
        first = _cell(memo, date(2026, 9, 14))
        assert (first.sources["kr_notices"], first.sources["news"]) == ("OK", "UNAVAILABLE")
        second = _cell(memo, date(2026, 9, 15)).to_state()
        page_one = [p for _, p in router.asked("disclosure") + router.asked("news")
                    if p["page"] == 1]
        assert len(page_one) == 4
        assert sources.stats()["naver_disclosure"] == router.counts["disclosure"]
        assert sources.stats()["naver_news"] == router.counts["news"]
        monkeypatch.setattr(swing_naver, "safe_get", NaverRouter())
        assert second == _cell(_live(), date(2026, 9, 15)).to_state()


def test_memo_serves_a_deep_copy(tmp_path, router, monkeypatch):
    captured = {}

    def spy(ticker, as_of, **kwargs):
        captured.update(kwargs)
        return NoticeList(notices=(), complete=True, pages_fetched=1)

    monkeypatch.setattr(swing_naver, "get_kr_exchange_notices", spy)
    sources = builder.BacktestSources(base=offline_fetchers())
    sources.fetchers().kr_notices_historical(KR, AS_OF)
    assert captured["max_pages"] == 10 and captured["window_days"] == 30
    get = captured["get"]
    url, params = DISCLOSURE_URL.format(code=KR_CODE), {"page": 1, "pageSize": PAGE_SIZE}
    first = get(url, params=params, timeout=6.0, max_retries=2).json()
    pristine = [dict(row) for row in first]
    first[0]["title"] = "투자경고종목 지정"
    first.append({"datetime": "2026-09-17T09:00:00", "title": "x"})
    assert get(url, params=params, timeout=6.0, max_retries=2).json() == pristine
    assert get(url, params=dict(params), timeout=6.0, max_retries=2).json() == pristine
    assert router.counts["disclosure"] == 1 and sources.stats()["naver_disclosure"] == 1


def test_us_earnings_and_identity_once_per_ticker():
    rows_at = [datetime(2026, 7, 29, 16, 30, tzinfo=ET), datetime(2026, 9, 15, 16, 30, tzinfo=ET),
               datetime(2026, 10, 29, 16, 30, tzinfo=ET)]
    calls = {"earnings": 0, "identity": 0}

    def earnings(ticker, as_of):
        calls["earnings"] += 1
        return [EarningsRow(when=w, timing=classify_timing(w), is_past=w < as_of) for w in rows_at]

    def identity(ticker):
        calls["identity"] += 1
        return {"company_name": "Acme Corp", "quote_type": "EQUITY", "currency": "USD"}

    sources = builder.BacktestSources(offline_fetchers(us_earnings=earnings, identity=identity))
    f = sources.fetchers()
    rows = f.us_earnings("ACME", historical_as_of(date(2026, 9, 15)))
    assert [r.is_past for r in rows] == [True, False, False]
    assert [(r.when, r.timing) for r in rows] == [(w, "AMC") for w in rows_at]
    assert [r.is_past for r in f.us_earnings("ACME", historical_as_of(date(2026, 9, 16)))] == [
        True, True, False]
    first = f.identity("ACME")
    first["company_name"] = "changed"
    assert f.identity("ACME")["company_name"] == "Acme Corp"
    assert calls == {"earnings": 1, "identity": 1}
    assert (sources.stats()["us_earnings"], sources.stats()["identity"]) == (1, 1)

    attempts = []

    def flaky(ticker):
        attempts.append(ticker)
        if len(attempts) == 1:
            raise RuntimeError("identity down")
        return {"company_name": "Acme Corp"}

    flaky_sources = builder.BacktestSources(offline_fetchers(identity=flaky))
    g = flaky_sources.fetchers()
    with pytest.raises(RuntimeError):
        g.identity("ACME")
    assert g.identity("ACME") == {"company_name": "Acme Corp"}
    assert g.identity("ACME") == {"company_name": "Acme Corp"}
    assert len(attempts) == 2 and flaky_sources.stats()["identity"] == 2


def test_backtest_sources_wiring():
    base = offline_fetchers()
    sources = builder.BacktestSources(base)
    f = sources.fetchers()
    assert sources.fetchers() is f
    assert f.live_bars is None
    assert f.kr_daily is None and f.kr_daily_store is None  # P-3: a Naver-free base stays so
    assert f.bars is base.bars and f.us_news is base.us_news and f.benchmark is base.benchmark
    assert f.monotonic is base.monotonic
    for name in (*NAVER_SOURCES, "us_earnings", "identity"):
        assert getattr(f, name) is not getattr(base, name), name
    default = builder.backtest_sources()
    assert isinstance(default, builder.BacktestSources)
    assert default.stats() == dict.fromkeys(builder.BACKTEST_SOURCE_COUNTERS, 0)
    assert builder.BACKTEST_SOURCE_COUNTERS == (
        "naver_basic", "naver_trend", "naver_disclosure", "naver_news", "dart_pages",
        "us_earnings", "identity", "naver_daily")


def test_engine_runs_on_backtest_sources(tmp_path, router, monkeypatch):
    # from P4A-13 the engine's prefetch reads OpenDART: the DART router serves the fakes' lists
    dart = DartRouter(i=KR_I_FILINGS)
    monkeypatch.setattr(swing_dart, "safe_get", dart)
    sources = builder.BacktestSources(base=offline_fetchers())
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-17", sources=sources)
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    assert [r["plan"]["plan_id"] for r in plan_lines(result)] == [
        KR_BT_QUANT_PLAN_IDS[d] for d in days]
    assert result.stats["requests"]["naver_basic"] == 1
    assert result.stats["requests"]["naver_trend"] == 4
    assert result.stats["requests"]["dart_pages"] == 2 and len(dart.list_calls()) == 2
    assert result.stats["requests"] == sources.stats()
