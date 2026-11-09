"""The historical KOSCOM notice page cap (spec §3.5, §6.6; rulings R-02, R-28).

A realtime build pages the KOSCOM notices up to ``RULES.notice_max_pages`` (3) inside the
30-day window; an old date needs more pages to reach the window start, so a non-realtime ENTRY
build (a backtest cell, ``entry --historical``) uses ``QuantFetchers.kr_notices_historical``,
bound by ``default_fetchers`` to ``rules.HISTORICAL_NOTICE_MAX_PAGES`` (10) pages. MANAGE and
realtime ENTRY keep the 3-page fetcher, and the constant lives outside ``SwingRules`` (a
realtime plan never reads it), so ``rules_hash`` does not move. Break: read the historical
fetcher in a realtime or MANAGE build, or add the cap as a ``SwingRules`` field.
"""

from __future__ import annotations

from datetime import date

from tests.swing._fakes import KR_TICKER, kr_breakout_fetchers
from tests.swing._llm_states import GOLDEN_NOW
from tests.swing._manage_samples import N3, kr_manage_fetchers, manage_snapshot
from tradingagents.dataflows import swing_naver
from tradingagents.dataflows.swing_naver import NoticeList
from tradingagents.swing import contract as C, rules
from tradingagents.swing.quant import builder
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.rules import rules_as_dict, rules_hash


def _entry(fetchers: QuantFetchers, *, realtime: bool) -> None:
    as_of = GOLDEN_NOW if realtime else historical_as_of(date(2026, 9, 17))
    q = build_quant(KR_TICKER, as_of=as_of, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=fetchers, realtime=realtime)
    assert q.quant_error is None and q.sources["kr_notices"] == C.SRC_OK


def test_default_fetchers_bind_the_historical_cap(monkeypatch):
    calls: list[tuple] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return NoticeList(notices=(), complete=True, pages_fetched=1)

    monkeypatch.setattr(swing_naver, "get_kr_exchange_notices", recorder)
    f = builder.default_fetchers()
    f.kr_notices_historical("005930.KS", GOLDEN_NOW)
    f.kr_notices("005930.KS", GOLDEN_NOW)
    assert calls == [
        (("005930.KS", GOLDEN_NOW),
         {"window_days": 30, "max_pages": 10, "timeout": 6.0, "max_retries": 2}),
        (("005930.KS", GOLDEN_NOW),
         {"window_days": 30, "max_pages": 3, "timeout": 6.0, "max_retries": 2}),
    ]


def test_only_a_non_realtime_entry_build_reads_the_historical_cap():
    calls: list[str] = []

    def fetcher(tag: str):
        def fn(ticker, as_of):
            calls.append(tag)
            return NoticeList(notices=(), complete=True, pages_fetched=1)

        return fn

    both = {"kr_notices": fetcher("rt"), "kr_notices_historical": fetcher("hist")}
    _entry(kr_breakout_fetchers(**both), realtime=True)
    assert calls == ["rt"]
    calls.clear()
    _entry(kr_breakout_fetchers(**both), realtime=False)
    assert calls == ["hist"]
    calls.clear()
    q = manage_snapshot(N3, fetchers=kr_manage_fetchers(**both))
    assert q.quant_error is None and calls == ["rt"]
    calls.clear()
    _entry(kr_breakout_fetchers(kr_notices=fetcher("rt")), realtime=False)  # no historical one
    assert calls == ["rt"]


def test_historical_cap_is_outside_swing_rules():
    assert rules.HISTORICAL_NOTICE_MAX_PAGES == 10
    assert "historical_notice_max_pages" not in {k.casefold() for k in rules_as_dict()}
    assert rules_hash() == "0dca08ac3a8a"
    assert len(rules_as_dict()) == 104
