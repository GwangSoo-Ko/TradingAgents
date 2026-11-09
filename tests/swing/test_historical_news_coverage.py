"""KR historical news coverage (spec §3.5, §6.6; ruling R-29).

``fetch_kr_news`` pages newest first and stops on an empty page or on a page that reaches
before the window start; a fetch that used all ``RULES.news_max_pages`` pages without either
did not cover its window. On an old date that is the normal case, so a non-realtime build marks
such an OK fetch ``PARTIAL`` (the brief says "UNVERIFIED: news — PARTIAL …") instead of handing
the Catalyst analyst a silently truncated window; realtime builds are unchanged. Break: drop
``NewsPages.complete`` or apply the rule to a realtime build.
"""

from __future__ import annotations

from datetime import date, datetime

from tests.swing._fakes import KR_NEWS_ITEMS, KR_TICKER, kr_breakout_fetchers, kr_news_payload
from tests.swing._llm_states import GOLDEN_NOW, KST
from tradingagents.dataflows import swing_naver
from tradingagents.dataflows.swing_naver import NEWS_URL, NewsPages, fetch_kr_news, parse_news
from tradingagents.swing import contract as C
from tradingagents.swing.quant import brief
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.quant.types import QuantSnapshot

START = datetime(2026, 9, 10, 21, 30, tzinfo=KST)
AS_OF = datetime(2026, 9, 17, 21, 30, tzinfo=KST)
PARTIAL_MARKER = "UNVERIFIED: news — PARTIAL (the source did not cover its whole window)"
FIXTURE_ITEMS = tuple(parse_news(kr_news_payload(KR_NEWS_ITEMS)))


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _NewsRouter:
    """Replaces ``swing_naver.safe_get``: answers the 005930 news URL by ``params["page"]``
    from ``pages`` (page number -> (YYYYMMDDHHMM, title) items; a missing page is empty) and
    records the pages asked."""

    def __init__(self, pages: dict[int, list[tuple[str, str]]]):
        self.pages = pages
        self.asked: list[int] = []

    def __call__(self, url, *, params=None, timeout, max_retries, **kwargs):
        assert url == NEWS_URL.format(code="005930")
        page = int(params["page"])
        self.asked.append(page)
        return _Response(kr_news_payload(self.pages.get(page, [])))


def _fetch(monkeypatch, pages: dict[int, list[tuple[str, str]]]) -> tuple[NewsPages, list[int]]:
    router = _NewsRouter(pages)
    monkeypatch.setattr(swing_naver, "safe_get", router)
    got = fetch_kr_news(KR_TICKER, START, AS_OF, max_pages=5, timeout=6.0, max_retries=2)
    return got, router.asked


def _two_items(day: int) -> list[tuple[str, str]]:
    return [(f"202609{day:02d}1000", f"{day}일 기사 A"), (f"202609{day:02d}0900", f"{day}일 기사 B")]


def test_fetch_kr_news_says_whether_it_reached_the_window_start(monkeypatch):
    full = {page: _two_items(18 - page) for page in range(1, 6)}  # 09-17 … 09-13, all inside
    got, asked = _fetch(monkeypatch, full)
    assert (got.complete, got.pages_fetched, len(got.items), asked) == (False, 5, 10,
                                                                        [1, 2, 3, 4, 5])
    got, asked = _fetch(monkeypatch, {1: _two_items(17)})  # page 2 is empty
    assert (got.complete, got.pages_fetched, len(got.items), asked) == (True, 2, 2, [1, 2])
    old = {1: _two_items(17), 2: [("202609161000", "16일 기사"), ("202609091200", "9일 기사")]}
    got, asked = _fetch(monkeypatch, old)
    assert (got.complete, got.pages_fetched, asked) == (True, 2, [1, 2])
    assert [i.title for i in got.items] == ["17일 기사 A", "17일 기사 B", "16일 기사"]


def _entry(fetchers: QuantFetchers, *, realtime: bool) -> QuantSnapshot:
    as_of = GOLDEN_NOW if realtime else historical_as_of(date(2026, 9, 17))
    return build_quant(KR_TICKER, as_of=as_of, mode=C.MODE_ENTRY, book=None, position=None,
                       track_record="", executable=False, fetchers=fetchers, realtime=realtime)


def _news(*, complete: bool) -> QuantFetchers:
    return kr_breakout_fetchers(kr_news=lambda t, s, a: NewsPages(
        items=FIXTURE_ITEMS, pages_fetched=5, complete=complete))


def test_historical_entry_marks_incomplete_news_partial():
    q = _entry(_news(complete=False), realtime=False)
    assert q.quant_error is None and q.sources["news"] == C.SRC_PARTIAL
    assert PARTIAL_MARKER in brief.render_brief(q)["data_status"].splitlines()
    assert "신규 라인 가동" in q.news_text  # the pages are still rendered
    realtime = _entry(_news(complete=False), realtime=True)
    assert realtime.sources["news"] == C.SRC_OK
    assert PARTIAL_MARKER not in brief.render_brief(realtime)["data_status"]
    assert _entry(_news(complete=True), realtime=False).sources["news"] == C.SRC_OK


def test_news_pages_default_to_complete():
    assert NewsPages(items=(), pages_fetched=1).complete is True
