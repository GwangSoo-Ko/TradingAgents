"""Backtest wiring of the KR bar verification (design §5.11, §5.14 #11-#13; rulings P-3, P-8,
P-13, P-14).

``BacktestSources`` asks the base ``kr_daily`` once per ticker with no minute range and no store,
keeps only complete bundles with a chart (R-79) and never writes the store; a cell before a later
corporate action keeps raw limits and adj brackets in one unit; the random baseline draws on the
history adjusted to its own ``as_of`` and still skips halts. Naver is the in-process fake
(``tests/swing/_kr_bars_fakes.py``) or the real closure behind the scripted ``NaverRouter``.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from tests.swing._backtest_samples import bt_cfg, plan_lines, run_bt
from tests.swing._backtest_sources import DartRouter, NaverRouter
from tests.swing._eval_samples import kr_shadow_record
from tests.swing._fakes import (
    KR_I_FILINGS,
    KR_INDEX,
    KR_TICKER,
    bars_from,
    kr_breakout_fetchers,
    offline_fetchers,
)
from tests.swing._kr_bars_fakes import edit_frame, kr_daily_fetcher, split_frame
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tests.swing.test_backtest_random import KR_B_DAYS, NOW, _halted, _record, _settled
from tradingagents.dataflows import swing_dart, swing_naver
from tradingagents.dataflows.config import run_config
from tradingagents.swing import backtest, contract as C
from tradingagents.swing.quant import builder, kr_bars, sessions
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.settle import settle_all
from tradingagents.swing.store import SwingStore, operational_store_path

KR = KR_TICKER
FIRST_SESSION = date(2025, 7, 25)  # kr_breakout_frame()'s first row: every cell's ``since``
FIVE_DAYS = [date(2026, 9, d) for d in (14, 15, 16, 17, 18)]
NO_MINUTES_NO_STORE = {"minute_start": None, "minute_end": None, "use_store": False}
SPLIT_DAY = date(2026, 9, 11)  # a 1:2 split two sessions after CELL_DAY
CELL_DAY = date(2026, 9, 9)
OHLC = ["Open", "High", "Low", "Close"]


@pytest.fixture
def router(monkeypatch):
    rt = NaverRouter()
    monkeypatch.setattr(swing_naver, "safe_get", rt)
    return rt


def _cell(fetchers, day: date):
    """One quant-only backtest cell's snapshot (historical, never realtime)."""
    return build_quant(KR, as_of=historical_as_of(day), mode=C.MODE_ENTRY, book=None,
                       position=None, track_record="", executable=False, fetchers=fetchers,
                       realtime=False)


def _counting(fake, calls: list, *, fail_first: bool = False):
    """A ``QuantFetchers.kr_daily`` that records ``(ticker, kwargs)``; the first call raises
    ``ConnectionError`` when ``fail_first``."""

    def kr_daily(ticker, **kwargs):
        calls.append((ticker, kwargs))
        if fail_first and len(calls) == 1:
            raise ConnectionError("naver daily list down")
        return fake(ticker, **kwargs)

    return kr_daily


class _RecordingSources:
    """``backtest.BacktestSourcesLike`` over a ``BacktestSources`` whose run fetchers record
    what every caller (cell, settle, random baseline) passes to the memo ``kr_daily``."""

    def __init__(self, inner: builder.BacktestSources) -> None:
        self.inner = inner
        self.calls: list[tuple[str, dict]] = []
        self._fetchers: builder.QuantFetchers | None = None

    def fetchers(self) -> builder.QuantFetchers:
        if self._fetchers is None:
            run = self.inner.fetchers()

            def kr_daily(ticker, **kwargs):
                self.calls.append((ticker, kwargs))
                return run.kr_daily(ticker, **kwargs)

            self._fetchers = dataclasses.replace(run, kr_daily=kr_daily)
        return self._fetchers

    def prefetch(self, ticker: str, *, first: date, last: date) -> None:
        self.inner.prefetch(ticker, first=first, last=last)

    def retry_failed(self):
        return self.inner.retry_failed()

    def stats(self) -> dict[str, int]:
        return self.inner.stats()


def test_backtest_kr_daily_memo_once_per_ticker(tmp_path, router):
    frame = kr_breakout_frame(with_future=True)
    # P-3: a Naver-free base stays Naver-free (no wrapper around None)
    assert builder.BacktestSources(base=offline_fetchers()).fetchers().kr_daily is None

    calls: list = []
    sources = builder.BacktestSources(
        base=offline_fetchers(kr_daily=_counting(kr_daily_fetcher(frame), calls)))
    with run_config(bt_cfg(tmp_path)):
        memo = sources.fetchers()
        cells = [_cell(memo, day) for day in FIVE_DAYS]
    assert [q.kr.bars_path for q in cells] == [kr_bars.BARS_PATH_VERIFIED] * 5
    assert calls == [(KR, {"since": FIRST_SESSION, **NO_MINUTES_NO_STORE})]
    assert sources.stats()["naver_daily"] == 1
    memo.kr_daily(KR, since=date(2026, 1, 2), **NO_MINUTES_NO_STORE)  # a later since: memo hit
    memo.kr_daily("000660.KS", since=FIRST_SESSION, **NO_MINUTES_NO_STORE)  # keyed by ticker
    assert [t for t, _ in calls] == [KR, "000660.KS"] and sources.stats()["naver_daily"] == 2

    # P-8: an incomplete list or a missing chart is served to its call only, never kept
    for kw in ({"list_complete": False}, {"chart": False}):
        kept: list = []
        partial = builder.BacktestSources(base=offline_fetchers(
            kr_daily=_counting(kr_daily_fetcher(frame, **kw), kept)))
        p = partial.fetchers()
        p.kr_daily(KR, since=FIRST_SESSION, **NO_MINUTES_NO_STORE)
        p.kr_daily(KR, since=FIRST_SESSION, **NO_MINUTES_NO_STORE)
        assert len(kept) == 2 and partial.stats()["naver_daily"] == 2, kw

    # R-79: a failing base call reaches its cell alone (today's Yahoo rules) and is not kept
    flaky_calls: list = []
    flaky = builder.BacktestSources(base=offline_fetchers(
        kr_daily=_counting(kr_daily_fetcher(frame), flaky_calls, fail_first=True)))
    with run_config(bt_cfg(tmp_path)):
        g = flaky.fetchers()
        first = _cell(g, FIVE_DAYS[0])
        later = [_cell(g, day) for day in FIVE_DAYS[1:3]]
    assert (first.kr.bars_path, first.kr.bars_detail) == (kr_bars.BARS_PATH_FALLBACK,
                                                          "ConnectionError")
    assert first.source_detail["kr_daily"] == "ConnectionError"
    assert [q.kr.bars_path for q in later] == [kr_bars.BARS_PATH_VERIFIED] * 2
    assert len(flaky_calls) == 2 and flaky.stats()["naver_daily"] == 2


def test_real_kr_daily_retries_under_backtest_sources(tmp_path, monkeypatch):
    """P-8 / R-79 on the real closure: ``default_fetchers().kr_daily`` under BacktestSources asks
    Naver through the scripted router with no minute range and no store; a failed first list
    request reaches its cell alone, the next cell asks again (no memoized exception with
    ``use_store=False``), and one complete bundle then serves every later cell."""
    rt = NaverRouter(fail={("list", 1)})
    monkeypatch.setattr(swing_naver, "safe_get", rt)
    real = builder.default_fetchers()
    sources = builder.BacktestSources(base=offline_fetchers(kr_daily=real.kr_daily))
    with run_config(bt_cfg(tmp_path)):
        f = sources.fetchers()
        cells = [_cell(f, day) for day in FIVE_DAYS]
    assert (cells[0].kr.bars_path, cells[0].kr.bars_detail) == (kr_bars.BARS_PATH_FALLBACK,
                                                                "ConnectionError")
    assert [q.kr.bars_path for q in cells[1:]] == [kr_bars.BARS_PATH_VERIFIED] * 4
    # 306 sessions: the failed first page, then pages of 100, 100, 100 and 6 rows
    assert [params.get("cursor") for _, params in rt.asked("list")][:2] == [None, None]
    assert len(rt.asked("list")) == 5
    assert rt.asked("minute") == [] and len(rt.asked("chart")) == 1
    assert sources.stats()["naver_daily"] == 2
    assert not (Path(bt_cfg(tmp_path)["data_cache_dir"]) / swing_naver.KR_BARS_DIRNAME).exists()


def test_backtest_never_reads_or_writes_the_store(tmp_path, router, monkeypatch):
    monkeypatch.setattr(swing_dart, "safe_get", DartRouter(i=KR_I_FILINGS))
    fake = kr_daily_fetcher(kr_breakout_frame(with_future=True))
    base_calls: list = []
    stored: list = []
    inner = builder.BacktestSources(base=offline_fetchers(
        kr_daily=_counting(fake, base_calls),
        kr_daily_store=lambda ticker, payload: stored.append(ticker)))
    sources = _RecordingSources(inner)
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-17", sources=sources)
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    plans = plan_lines(result)
    # the fake Naver agrees with the frame: verified, nothing corrected, the same plans as today
    assert [r["plan"]["plan_id"] for r in plans] == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    assert {r["kr_bars"]["path"] for r in plans} == {kr_bars.BARS_PATH_VERIFIED}
    # every caller (4 cells, the settles' stock frames, the random baseline): no minutes, no store
    assert len(sources.calls) >= len(days)
    assert {(t, kw["minute_start"], kw["minute_end"], kw["use_store"])
            for t, kw in sources.calls} == {(KR, None, None, False)}
    assert base_calls == [(KR, {"since": FIRST_SESSION, **NO_MINUTES_NO_STORE})]
    assert result.stats["requests"]["naver_daily"] == 1
    assert inner.fetchers().kr_daily_store is None and stored == []
    assert not (Path(bt_cfg(tmp_path)["data_cache_dir"]) / swing_naver.KR_BARS_DIRNAME).exists()
    # whatever a caller asks, the base is asked for no minutes and no store
    fresh_calls: list = []
    fresh = builder.BacktestSources(base=offline_fetchers(kr_daily=_counting(fake, fresh_calls)))
    fresh.fetchers().kr_daily(KR, since=FIRST_SESSION, minute_start=date(2026, 9, 9),
                              minute_end=date(2026, 9, 17), use_store=True)
    assert fresh_calls == [(KR, {"since": FIRST_SESSION, **NO_MINUTES_NO_STORE})]


def test_cell_before_a_later_event_keeps_units(monkeypatch):
    orig = kr_breakout_frame(with_future=True)
    raw = split_frame(orig, SPLIT_DAY, ratio=2)  # what KRX printed: halved from 2026-09-11 on
    # raw adjusted to 2026-09-25 = Yahoo's back-adjusted history (prices / 2, volume x 2)
    half = split_frame(orig, orig.index[0].date(), ratio=2)
    index = kr_index_frame(with_future=True)
    naver = kr_daily_fetcher(raw, events={SPLIT_DAY: 0.5})
    as_of = historical_as_of(CELL_DAY)
    plain = _cell(kr_breakout_fetchers(), CELL_DAY)  # Yahoo-only, no split anywhere
    assert plain.limits == {"day1_upper": 92_500, "day1_lower": 49_900, "locked": False}
    assert [(b["bracket_id"], b["trigger"], b["limit"], b["stop"], b["target"])
            for b in plain.menu] == [("B1", 72_400, 73_000, 70_800, 80_300),
                                     ("B2", 72_400, 73_000, 69_700, 80_300)]
    for served in (raw, half):  # Yahoo unadjusted, then back-adjusted with Naver's factor
        f = kr_breakout_fetchers(bars=bars_from({KR: served, KR_INDEX: index}), kr_daily=naver)
        res = kr_bars.verify_with(f, KR, served, as_of=as_of, market="KR", realtime=False,
                                  use_store=False)
        assert res.path == kr_bars.BARS_PATH_VERIFIED, res.detail
        # the split lies after D: factor 1 on every row, adj == raw == KRX's prints
        assert res.events == () and res.has_adjusted_rows is False and res.base_price == 71_200
        pd.testing.assert_frame_equal(res.adj[OHLC], res.raw[OHLC])
        pd.testing.assert_frame_equal(res.raw[OHLC], orig.loc[:"2026-09-09", OHLC],
                                      check_freq=False)
        q = _cell(f, CELL_DAY)
        assert (q.kr.bars_path, q.kr.price_verified, q.kr.crosscheck_detail) == (
            kr_bars.BARS_PATH_VERIFIED, True, "OK")
        # day-1 limits from raw C(D) and the menu from adj: one unit, as the unsplit history
        assert (q.limits, q.menu, q.market_ref) == (plain.limits, plain.menu, plain.market_ref)
        assert C.HISTORY_ADJUSTED not in q.warnings
    yahoo_only = _cell(kr_breakout_fetchers(bars=bars_from({KR: half, KR_INDEX: index})),
                       CELL_DAY)
    assert yahoo_only.limits == {"day1_upper": 46_250, "day1_lower": 24_950, "locked": False}
    assert yahoo_only.market_ref["last_close"] == 35_600 and yahoo_only.kr.price_verified is False

    # the random baseline verifies once at its own as_of (2026-09-25 confirmed): the split is
    # before that session, so every draw is on the history adjusted to it
    real = backtest.random_entry_bracket
    seen: list = []

    def spy(frame, *, market, signal_date, kind):
        seen.append((signal_date, frame))
        return real(frame, market=market, signal_date=signal_date, kind=kind)

    monkeypatch.setattr(backtest, "random_entry_bracket", spy)
    one = [_record("2026-09-14")]

    def baseline(fetchers):
        seen.clear()
        return backtest.random_baseline(one, _settled(one), {KR: KR_B_DAYS}, fetchers=fetchers,
                                        end=date(2026, 9, 25), as_of=NOW)

    verified = baseline(kr_breakout_fetchers(bars=bars_from({KR: raw, KR_INDEX: index}),
                                             kr_daily=naver))
    assert [d for d, _ in seen] == [date(2026, 9, 4), date(2026, 9, 9), date(2026, 9, 3)]
    for _, frame in seen:
        pd.testing.assert_frame_equal(frame, half, check_freq=False)
    assert [(d["signal_date"], d["bracket"]["entry"]["trigger_price"],
             d["bracket"]["stop"]["price"], d["bracket"]["target"]["price"])
            for d in verified["draws"]] == [("2026-09-04", 36_200, 35_400, 40_150),
                                           ("2026-09-09", 36_200, 35_400, 40_150),
                                           ("2026-09-03", 36_200, 35_400, 40_150)]
    assert verified == baseline(kr_breakout_fetchers(bars=bars_from({KR: half,
                                                                      KR_INDEX: index})))
    unverified = baseline(kr_breakout_fetchers(bars=bars_from({KR: raw, KR_INDEX: index})))
    assert {d["bracket"]["entry"]["trigger_price"] for d in unverified["draws"]} == {72_400}


def test_verified_halt_is_still_unreadable_for_the_baseline(monkeypatch):
    """P-14: verification rewrites a halt as O=H=L=C=close, V=0, which the zero-price checks no
    longer catch; on the verified path a Volume-0 session is still never drawn and still cuts
    every walk whose window holds it."""
    halt = date(2026, 9, 8)
    true = kr_breakout_frame(with_future=True)
    index = kr_index_frame(with_future=True)
    built: list = []
    real = backtest.random_entry_bracket

    def spy(frame, *, market, signal_date, kind):
        built.append(signal_date)
        return real(frame, market=market, signal_date=signal_date, kind=kind)

    monkeypatch.setattr(backtest, "random_entry_bracket", spy)
    paths: list = []  # final review F10: the baseline's one verify is on the verified path
    real_verify = kr_bars.verify

    def verify_spy(frame, bundle, **kwargs):
        res = real_verify(frame, bundle, **kwargs)
        paths.append(res.path)
        return res

    monkeypatch.setattr(kr_bars, "verify", verify_spy)
    one = [_record("2026-09-14")]
    fx = kr_breakout_fetchers(bars=bars_from({KR: _halted(true, halt.isoformat()),
                                              KR_INDEX: index}),
                              kr_daily=kr_daily_fetcher(true, halted=[halt]))
    out = backtest.random_baseline(one, _settled(one), {KR: KR_B_DAYS}, fetchers=fx,
                                   end=date(2026, 9, 25), as_of=NOW)
    assert paths == [kr_bars.BARS_PATH_VERIFIED]
    poisoned = {d for d in KR_B_DAYS if d <= halt <= sessions.holding_window(d, 5)[1]}
    assert built and not set(built) & poisoned
    assert not {date.fromisoformat(d["signal_date"]) for d in out["draws"]} & poisoned
    assert out["header"]["no_bracket"] >= 1


def test_entry_settle_and_baseline_see_one_corrected_frame(tmp_path, monkeypatch):
    """Design §5.14 #11-#12: on one night ENTRY, settle and the random baseline verify the same
    Yahoo frame into the same corrected, as-of-adjusted frame."""
    true = kr_breakout_frame(with_future=True)
    served = edit_frame(true, date(2026, 9, 21), Close=71_600)  # a wrong old close
    fx = kr_breakout_fetchers(bars=bars_from({KR: served,
                                              KR_INDEX: kr_index_frame(with_future=True)}),
                              kr_daily=kr_daily_fetcher(true))
    seen: list = []
    real = kr_bars.verify

    def spy(frame, bundle, **kwargs):
        res = real(frame, bundle, **kwargs)
        seen.append((kwargs["signal_date"], res.path, res.adj))
        return res

    monkeypatch.setattr(kr_bars, "verify", spy)
    night = date(2026, 9, 25)
    as_of = historical_as_of(night)
    _cell(fx, night)  # ENTRY --historical
    store = SwingStore(operational_store_path(tmp_path / "results" / "swing"))
    assert store.append_plan(kr_shadow_record()) is True
    settle_all(store, as_of=as_of, fetchers=fx, run_id="0" * 32, now=as_of)  # settle DATE
    one = [_record("2026-09-14")]
    backtest.random_baseline(one, _settled(one), {KR: KR_B_DAYS}, fetchers=fx, end=night,
                             as_of=as_of)
    assert [(d, p) for d, p, _ in seen] == [(night, kr_bars.BARS_PATH_VERIFIED)] * 3
    for _, _, adj in seen[1:]:
        pd.testing.assert_frame_equal(adj, seen[0][2])
    assert seen[0][2].loc[pd.Timestamp("2026-09-21"), "Close"] == 74_800
