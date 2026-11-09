"""The backtest DART range memo (spec §6.6; rulings R-49, R-79).

``swing_dart.safe_get`` is replaced by the scripted ``DartRouter``; every call runs inside
``run_config({"data_cache_dir": <tmp>/cache})``; the grid is 2026-09-14 … 2026-09-18. Each cell
must read exactly what the live call of that night returns (the 60-day B and 730-day I windows,
the live 5 × 100 cap), from one prefetch per type made before the cells.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from pathlib import Path

import pytest
import requests

from tests.swing._backtest_sources import DartRouter, dart_rows
from tests.swing._fakes import KR_I_FILINGS, offline_fetchers
from tradingagents.dataflows import swing_dart
from tradingagents.dataflows.config import run_config
from tradingagents.dataflows.swing_dart import DartList
from tradingagents.swing import contract as C
from tradingagents.swing.quant import builder, gates
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.sessions import historical_as_of

KR = "005930.KS"
FIVE_DAYS = [date(2026, 9, d) for d in (14, 15, 16, 17, 18)]
FIRST, LAST = FIVE_DAYS[0], FIVE_DAYS[-1]
HISTORICAL = C.RunFlags("off", historical=True)


def _ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


# 30 B filings over 2026-05-01 … 2026-09-18; the two I filings of the fakes plus 10 over
# 2024-10 … 2026-09 (neutral titles: no LANDMINE, CORP_ACTION or designation keyword)
B_FILINGS = tuple((_ymd(date(2026, 9, 18) - timedelta(days=round(k * 140 / 29))),
                   f"기타경영사항(자율공시) {k + 1}", "") for k in range(30))
I_FILINGS = (*KR_I_FILINGS, *((_ymd(date(2024, 10, 15) + timedelta(days=77 * k)),
                              f"기업설명회(IR)개최(안내공시) {k + 1}", "") for k in range(10)))


@pytest.fixture
def cache(tmp_path) -> Path:
    path = tmp_path / "cache"
    with run_config({"data_cache_dir": str(path)}):
        yield path


def _route(monkeypatch, router: DartRouter) -> DartRouter:
    monkeypatch.setattr(swing_dart, "safe_get", router)
    return router


def _sources() -> builder.BacktestSources:
    """BacktestSources whose live DART calls are the real ``default_fetchers()`` ones."""
    real = builder.default_fetchers()
    base = dataclasses.replace(offline_fetchers(), dart_disclosures=real.dart_disclosures,
                               dart_filings=real.dart_filings)
    return builder.BacktestSources(base)


def _prefetched():
    sources = _sources()
    fetchers = sources.fetchers()
    sources.prefetch(KR, first=FIRST, last=LAST)
    return sources, fetchers


def _live(kind: str, cache: Path, as_of) -> DartList:
    fn, days = ((swing_dart.get_disclosures, 60) if kind == "B"
                else (swing_dart.get_exchange_filings, 730))
    return fn(KR, as_of, days=days, cache_dir=cache, timeout=6.0, max_retries=2, page_count=100,
              max_pages=5)


def _cell(fetchers, day: date):
    """A historical ENTRY build on the fakes with the memo's two DART wrappers."""
    cell = dataclasses.replace(offline_fetchers(), dart_disclosures=fetchers.dart_disclosures,
                               dart_filings=fetchers.dart_filings)
    return build_quant(KR, as_of=historical_as_of(day), mode=C.MODE_ENTRY, book=None,
                       position=None, track_record="", executable=False, fetchers=cell,
                       realtime=False)


def test_dart_memo_cells_equal_live_cells(cache, monkeypatch):
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS))
    _, f = _prefetched()
    for day in FIVE_DAYS:
        as_of = historical_as_of(day)
        before = len(router.list_calls())
        memo_b, memo_i = f.dart_disclosures(KR, as_of), f.dart_filings(KR, as_of)
        assert len(router.list_calls()) == before, f"{day}: the memo made a request"
        assert memo_b == _live("B", cache, as_of)
        assert memo_i == _live("I", cache, as_of)
        assert (memo_b.status, memo_i.status) == ("OK", "OK")
        assert len(memo_i.filings) == 12
    assert [len(f.dart_disclosures(KR, historical_as_of(d)).filings) for d in FIVE_DAYS] == [
        13, 13, 12, 12, 13]


def test_the_memo_fetches_once_before_the_cells(cache, monkeypatch):
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS))
    sources, f = _prefetched()
    assert [(c["pblntf_ty"], c["page_no"], c["page_count"], c["bgn_de"], c["end_de"])
            for c in router.list_calls()] == [
        ("B", 1, 100, "20260716", "20260918"), ("I", 1, 100, "20240914", "20260918")]
    assert [url for url, _ in router.calls].count(swing_dart.CORP_CODE_URL) == 1
    for day in FIVE_DAYS:
        f.dart_disclosures(KR, historical_as_of(day))
        f.dart_filings(KR, historical_as_of(day))
    assert len(router.list_calls()) == 2
    assert sources.stats()["dart_pages"] == 2
    assert (cache / swing_dart.CORP_CODE_FILENAME).is_file()


def test_live_cap_is_emulated(cache, monkeypatch):
    for n, status, pages in ((500, "OK", 5), (501, "PARTIAL", 6)):
        many = tuple((_ymd(date(2026, 9, 18) - timedelta(days=k % 61)),
                      f"기타경영사항(자율공시) {k + 1}", "") for k in range(n))
        _route(monkeypatch, DartRouter(b=many, i=KR_I_FILINGS))
        sources, f = _prefetched()
        assert sources.stats()["dart_pages"] == pages + 1  # the B prefetch pages + one I page
        as_of = historical_as_of(date(2026, 9, 18))
        memo = f.dart_disclosures(KR, as_of)
        assert memo == _live("B", cache, as_of)
        assert (memo.status, len(memo.filings), memo.pages_fetched) == (status, 500, 5)


def test_a_truncated_memo_marks_old_windows_partial(cache, monkeypatch):
    every5 = tuple((_ymd(date(2026, 9, 18) - timedelta(days=5 * k)),
                    f"기업설명회(IR)개최(안내공시) {k + 1}", "") for k in range(150))
    assert every5[-1][0] == "20240903"
    router = _route(monkeypatch, DartRouter(i=every5))
    monkeypatch.setattr(builder, "BACKTEST_DART_MEMO_MAX_PAGES", 1)
    _, f = _prefetched()
    assert [c["page_no"] for c in router.list_calls("I")] == [1]
    for day in FIVE_DAYS:
        listing = f.dart_filings(KR, historical_as_of(day))
        assert listing.status == "PARTIAL", day
        assert listing.filings[-1].rcept_dt == date(2025, 5, 11)
        assert len(listing.filings) == (100 if day == LAST else 99)
    monkeypatch.setattr(builder, "BACKTEST_DART_MEMO_MAX_PAGES", 20)
    _, f = _prefetched()
    for day in FIVE_DAYS:
        as_of = historical_as_of(day)
        listing = f.dart_filings(KR, as_of)
        assert listing == _live("I", cache, as_of)
        assert listing.status == "OK" and listing.pages_fetched == 2
        assert listing.filings[-1].rcept_dt >= day - timedelta(days=730)


def test_a_truncated_memo_cut_on_the_window_start_is_partial(cache, monkeypatch):
    """M9 (final fix wave): OpenDART is date-granular, so when the truncated memo's oldest kept
    filing is dated exactly on a cell's window start, other filings of that date may lie past
    the cut (here five of them): that cell is PARTIAL, never OK."""
    cut = LAST - timedelta(days=730)  # 2024-09-18: the LAST cell's I window start
    newer = tuple((_ymd(LAST - timedelta(days=7 * k)), f"기업설명회(IR)개최(안내공시) {k + 1}", "")
                  for k in range(99))
    same_day = tuple((_ymd(cut), f"기업설명회(IR)개최(안내공시) {100 + k}", "") for k in range(6))
    older = tuple((_ymd(cut - timedelta(days=1 + k)), f"기업설명회(IR)개최(안내공시) {106 + k}", "")
                  for k in range(3))  # 2024-09-17 … 2024-09-15, inside the memo's range
    router = _route(monkeypatch, DartRouter(i=(*newer, *same_day, *older)))
    monkeypatch.setattr(builder, "BACKTEST_DART_MEMO_MAX_PAGES", 1)
    _, f = _prefetched()
    assert [c["page_no"] for c in router.list_calls("I")] == [1]
    listing = f.dart_filings(KR, historical_as_of(LAST))
    assert (len(listing.filings), listing.filings[-1].rcept_dt) == (100, cut)
    assert listing.status == "PARTIAL"
    live = _live("I", cache, historical_as_of(LAST))
    assert (live.status, len(live.filings)) == ("OK", 105)  # what the cut left out


def test_rate_limited_prefetch_is_unavailable_until_retried(cache, monkeypatch):
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS,
                                            status_override={("B", 1): "020"}))
    sources, f = _prefetched()
    first = historical_as_of(FIRST)
    assert f.dart_disclosures(KR, first) == DartList("UNAVAILABLE", (), "RATE_LIMITED", 0)
    assert f.dart_filings(KR, first).status == "OK"
    q = _cell(f, FIRST)
    assert q.sources["dart"] == "UNAVAILABLE" and q.source_detail["dart"] == "RATE_LIMITED"
    assert C.DISCLOSURES_UNVERIFIED in gates.pregate(q, None, HISTORICAL).codes
    b_calls, i_calls = len(router.list_calls("B")), len(router.list_calls("I"))
    sources.retry_failed()
    assert len(router.list_calls("B")) == b_calls + 1
    assert len(router.list_calls("I")) == i_calls
    nxt = historical_as_of(FIVE_DAYS[1])
    assert f.dart_disclosures(KR, nxt) == _live("B", cache, nxt)
    q = _cell(f, FIVE_DAYS[1])
    assert q.sources["dart"] == "OK"
    assert C.DISCLOSURES_UNVERIFIED not in gates.pregate(q, None, HISTORICAL).codes
    sources.retry_failed()
    assert len(router.list_calls("B")) == b_calls + 2  # the live call above, no retry
    assert len(router.list_calls("I")) == i_calls


def test_a_prefetch_failure_is_replayed_to_each_cell(cache, monkeypatch):
    # (a) a transport failure: swing_dart classifies it itself (HTTP), the memo keeps that list
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS,
                                            errors={("I", None): requests.Timeout("scripted")}))
    sources, f = _prefetched()
    down = DartList("UNAVAILABLE", (), "HTTP", 0)
    for day in FIVE_DAYS:
        as_of = historical_as_of(day)
        assert f.dart_filings(KR, as_of) == down == _live("I", cache, as_of)
    q = _cell(f, date(2026, 9, 17))
    assert q.sources["dart"] == "UNAVAILABLE" and q.source_detail["earnings"] == "HTTP"
    router.errors.clear()
    sources.retry_failed()
    assert f.dart_filings(KR, historical_as_of(LAST)) == _live("I", cache, historical_as_of(LAST))
    assert f.dart_filings(KR, historical_as_of(LAST)).status == "OK"

    # (b) an unreadable item: list_filings raises, the memo keeps the exception
    broken = (*I_FILINGS, (None, "기업설명회(IR)개최(안내공시)", ""))
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=broken))
    sources, f = _prefetched()
    for day in FIVE_DAYS:
        with pytest.raises(KeyError):
            f.dart_filings(KR, historical_as_of(day))
        with pytest.raises(KeyError):
            _live("I", cache, historical_as_of(day))
    q = _cell(f, date(2026, 9, 17))
    assert q.sources["dart"] == "UNAVAILABLE" and q.source_detail["earnings"] == "KeyError"
    i_calls = len(router.list_calls("I"))
    router.rows["I"] = dart_rows(I_FILINGS)
    sources.retry_failed()
    assert len(router.list_calls("I")) == i_calls + 1
    assert f.dart_filings(KR, historical_as_of(LAST)).status == "OK"


def test_a_transport_failure_stops_that_dates_retries(cache, monkeypatch):
    """M2 (final fix wave): with OpenDART unreachable every retried memo costs a full timeout
    and backoff, so a date's ``retry_failed`` stops after its first transport failure (an
    UNAVAILABLE list with the HTTP kind): the memos it did not retry stay as stored (their
    cells fail closed) and are retried on the next date; the call names the stop."""
    down = requests.Timeout("scripted")
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS,
                                            errors={("B", None): down, ("I", None): down}))
    sources, f = _prefetched()
    first = historical_as_of(FIRST)
    unavailable = DartList("UNAVAILABLE", (), "HTTP", 0)
    assert f.dart_disclosures(KR, first) == f.dart_filings(KR, first) == unavailable
    b_calls, i_calls = len(router.list_calls("B")), len(router.list_calls("I"))
    phases: list = []
    real = router.__call__

    def watching(url, **kwargs):
        phases.append(getattr(sources, "phase", lambda: "no phase")())
        return real(url, **kwargs)

    monkeypatch.setattr(swing_dart, "safe_get", watching)
    stop = sources.retry_failed()
    assert (len(router.list_calls("B")), len(router.list_calls("I"))) == (b_calls + 1, i_calls)
    assert stop == builder.DartRetryStop(ticker=KR, detail="HTTP", failed=2)
    assert set(phases) == {builder.DART_RETRY_PHASE} and sources.phase() is None
    nxt = historical_as_of(FIVE_DAYS[1])
    assert f.dart_disclosures(KR, nxt) == f.dart_filings(KR, nxt) == unavailable  # fail closed
    q = _cell(f, FIVE_DAYS[1])
    assert C.DISCLOSURES_UNVERIFIED in gates.pregate(q, None, HISTORICAL).codes
    router.errors.clear()  # OpenDART is back: the next date retries every failed memo
    assert sources.retry_failed() is None
    assert (len(router.list_calls("B")), len(router.list_calls("I"))) == (b_calls + 2,
                                                                          i_calls + 1)
    last = historical_as_of(LAST)
    assert f.dart_disclosures(KR, last) == _live("B", cache, last)
    assert f.dart_filings(KR, last) == _live("I", cache, last)


def test_a_non_transport_failure_does_not_stop_the_retries(cache, monkeypatch):
    """M2: only a transport failure stops a date's retries; a rate-limited (020) answer comes
    back at once, so the next failed memo is still retried that date."""
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS, status_override={
        ("B", 1): "020", ("B", 2): "020", ("I", 1): "020"}))
    sources, _ = _prefetched()
    assert sources.retry_failed() is None
    assert (len(router.list_calls("B")), len(router.list_calls("I"))) == (2, 2)


def test_a_cell_outside_the_span_calls_the_live_source(cache, monkeypatch):
    router = _route(monkeypatch, DartRouter(b=B_FILINGS, i=I_FILINGS))
    sources, f = _prefetched()
    for day in (date(2026, 9, 21), date(2026, 9, 11)):
        as_of = historical_as_of(day)
        before = len(router.list_calls())
        got = f.dart_disclosures(KR, as_of)
        assert len(router.list_calls()) == before + 1
        assert router.list_calls()[-1]["end_de"] == _ymd(day)
        assert got == _live("B", cache, as_of)
    assert sources.stats()["dart_pages"] == 4  # two prefetch pages + two live pages


def test_a_later_filing_never_reaches_an_earlier_cell(cache, monkeypatch):
    b = (("20260916", "기타경영사항(자율공시)", ""), ("20260901", "기타경영사항(자율공시)", ""))
    _route(monkeypatch, DartRouter(b=b))
    _, f = _prefetched()
    on15 = {x.rcept_dt for x in f.dart_disclosures(KR, historical_as_of(date(2026, 9, 15))).filings}
    on16 = {x.rcept_dt for x in f.dart_disclosures(KR, historical_as_of(date(2026, 9, 16))).filings}
    assert on15 == {date(2026, 9, 1)}
    assert on16 == {date(2026, 9, 1), date(2026, 9, 16)}
