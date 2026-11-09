"""Quant snapshot builder (spec §3.1–§3.13): the only swing module that calls the data layer.

``build_quant`` never raises for data problems: every source goes through ``source_call`` (status
instead of exception), the whole build runs under a ``RULES.quant_budget_s`` deadline, and any
internal error becomes ``quant_error`` (Pre-Gate ``QUANT_ERROR``) while keeping what was filled.
Fetchers are injected (``QuantFetchers``) so tests never touch the network.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

import pandas as pd

from tradingagents.agents.context import resolve_instrument_identity
from tradingagents.agents.tools import get_news
from tradingagents.dataflows import swing_bars, swing_dart, swing_naver, swing_yahoo
from tradingagents.dataflows.config import get_config
from tradingagents.dataflows.errors import VendorOutOfScopeError
from tradingagents.dataflows.swing_bars import SwingBars
from tradingagents.dataflows.swing_dart import DartList
from tradingagents.dataflows.swing_naver import (
    DailyListRow,
    KrDailyBundle,
    KrQuoteStatus,
    NewsPages,
    NoticeList,
)
from tradingagents.graph.settlement import resolve_benchmark
from tradingagents.swing import contract as C
from tradingagents.swing.book import SwingBookInput, is_long_term_holding
from tradingagents.swing.quant import (
    events as ev,
    gates,
    indicators,
    kr_bars,
    kr_signals,
    manage,
    regime,
    rs,
    sessions,
    setups,
    ticks,
)
from tradingagents.swing.quant.brackets import build_menu
from tradingagents.swing.quant.types import GateContext, QuantSnapshot, blank_snapshot
from tradingagents.swing.rules import (
    BACKTEST_DART_MEMO_MAX_PAGES,
    HISTORICAL_NOTICE_MAX_PAGES,
    KR_DAILY_LIST_MAX_PAGES,
    RULES,
)

_NO_DATA_PREFIX = "NO_DATA_AVAILABLE:"
_OHLCV = ("Open", "High", "Low", "Close", "Volume")
# F1 (spec §3.2): the signal-bar prices the KRX band test reads -- ENTRY all four, MANAGE the close
_BAND_PRICES = (("open", "Open"), ("high", "High"), ("low", "Low"), ("close", "Close"))
_BAND_CLOSE_ONLY = (("close", "Close"),)


@dataclass(frozen=True)
class QuantFetchers:
    """Injectable data sources; ``build_quant`` wraps every call in ``source_call``."""

    bars: Callable[..., SwingBars]  # (symbol, *, as_of, market)
    kr_quote: Callable[..., KrQuoteStatus]  # (ticker, as_of)
    kr_flow: Callable[..., list]  # (ticker, as_of) -> list[FlowRow]
    kr_notices: Callable[..., NoticeList]  # (ticker, as_of)
    kr_news: Callable[..., NewsPages]  # (ticker, start, as_of)
    dart_disclosures: Callable[..., DartList]  # (ticker, as_of) — B, 60 days
    dart_filings: Callable[..., DartList]  # (ticker, as_of) — I, 730 days
    us_earnings: Callable[..., list]  # (ticker, as_of) -> list[EarningsRow]
    us_news: Callable[..., str]  # (ticker, start: date, end: date)
    identity: Callable[[str], dict]  # resolve_instrument_identity
    benchmark: Callable[[str], str]  # ticker -> index symbol
    monotonic: Callable[[], float] = time.monotonic
    # (symbol, *, as_of, market) fetched from the source now, never the same-day cache: settle's
    # outage probe (F6). None -> bars
    live_bars: Callable[..., SwingBars] | None = None
    # (ticker, as_of) with rules.HISTORICAL_NOTICE_MAX_PAGES pages: the notices of a non-realtime
    # ENTRY build (spec §6.6). None -> kr_notices
    kr_notices_historical: Callable[..., NoticeList] | None = None
    # (ticker, *, since: date, minute_start: date | None, minute_end: date | None,
    # use_store: bool): the Naver daily list, KRX minute bars and adjusted chart the KR bars are
    # verified against (P4B-2 design §5.8). None -> today's Yahoo-only rules
    kr_daily: Callable[..., KrDailyBundle] | None = None
    # (ticker, payload: dict): write the KR bar store (design §5.9); its errors propagate.
    # None -> nothing is stored
    kr_daily_store: Callable[..., None] | None = None


def _cache_dir() -> Path:
    return Path(get_config()["data_cache_dir"])


def default_fetchers() -> QuantFetchers:
    """Bind the dataflows functions with RULES values; module attributes are looked up per call."""
    timeout, retries = RULES.source_timeout_s, RULES.source_max_retries

    def bars(symbol: str, *, as_of: datetime, market: str) -> SwingBars:
        valid_after = sessions.confirm_time(sessions.last_confirmed_weekday(as_of, market), market)
        return swing_bars.load_swing_bars(
            symbol, as_of=as_of, cache_dir=_cache_dir(), valid_after=valid_after
        )

    def live_bars(symbol: str, *, as_of: datetime, market: str) -> SwingBars:
        # valid_after = now: no cache written before this call is valid, so Yahoo is asked.
        return swing_bars.load_swing_bars(
            symbol, as_of=as_of, cache_dir=_cache_dir(), valid_after=datetime.now(timezone.utc)
        )

    def kr_quote(ticker: str, as_of: datetime) -> KrQuoteStatus:
        return swing_naver.get_kr_quote_status(ticker, as_of, timeout=timeout, max_retries=retries)

    def kr_flow(ticker: str, as_of: datetime) -> list:
        return swing_naver.get_kr_investor_flow(ticker, as_of, timeout=timeout, max_retries=retries)

    def kr_notices(ticker: str, as_of: datetime) -> NoticeList:
        return swing_naver.get_kr_exchange_notices(
            ticker,
            as_of,
            window_days=RULES.notice_window_days,
            max_pages=RULES.notice_max_pages,
            timeout=timeout,
            max_retries=retries,
        )

    def kr_notices_historical(ticker: str, as_of: datetime) -> NoticeList:
        return swing_naver.get_kr_exchange_notices(
            ticker,
            as_of,
            window_days=RULES.notice_window_days,
            max_pages=HISTORICAL_NOTICE_MAX_PAGES,
            timeout=timeout,
            max_retries=retries,
        )

    def kr_news(ticker: str, start: datetime, as_of: datetime) -> NewsPages:
        return swing_naver.fetch_kr_news(
            ticker,
            start,
            as_of,
            max_pages=RULES.news_max_pages,
            timeout=timeout,
            max_retries=retries,
        )

    def _dart_kw() -> dict:
        return {
            "cache_dir": _cache_dir(),
            "timeout": timeout,
            "max_retries": retries,
            "page_count": RULES.dart_page_count,
            "max_pages": RULES.dart_max_pages,
        }

    def dart_disclosures(ticker: str, as_of: datetime) -> DartList:
        return swing_dart.get_disclosures(
            ticker, as_of, days=RULES.corp_action_window_days, **_dart_kw()
        )

    def dart_filings(ticker: str, as_of: datetime) -> DartList:
        return swing_dart.get_exchange_filings(
            ticker, as_of, days=RULES.designation_window_days, **_dart_kw()
        )

    def us_earnings(ticker: str, as_of: datetime) -> list:
        return swing_yahoo.get_us_earnings(ticker, as_of)

    def us_news(ticker: str, start: date, end: date) -> str:
        return get_news.func(ticker, start.isoformat(), end.isoformat())

    def benchmark(ticker: str) -> str:
        return resolve_benchmark(ticker, get_config())

    # one Naver attempt per run and argument set, the failure included (P-8): only for the runs
    # that read the store (operational ENTRY, MANAGE, settle); use_store=False memoizes nothing
    kr_daily_memo: dict[tuple, KrDailyBundle | Exception] = {}

    def kr_daily(ticker: str, *, since: date, minute_start: date | None,
                 minute_end: date | None, use_store: bool) -> KrDailyBundle:
        key = (ticker, since, minute_start, minute_end, use_store)
        if use_store and key in kr_daily_memo:
            hit = kr_daily_memo[key]
            if isinstance(hit, Exception):
                raise hit
            return hit
        try:
            bundle = _fetch_kr_daily(ticker, since=since, minute_start=minute_start,
                                     minute_end=minute_end, use_store=use_store)
        except Exception as exc:
            if use_store:
                kr_daily_memo[key] = exc
            raise
        if use_store:
            kr_daily_memo[key] = bundle
        return bundle

    def _fetch_kr_daily(ticker: str, *, since: date, minute_start: date | None,
                        minute_end: date | None, use_store: bool) -> KrDailyBundle:
        # design §5.8, §5.9, §5.13 (P-20, P-24): list pages, then minute, then chart; the first
        # list failure propagates, a minute or chart failure leaves that part None
        stored = swing_naver.load_kr_bar_store(_cache_dir(), ticker) if use_store else None
        stored_days = [datetime.strptime(r["session"], "%Y-%m-%d").date()
                       for r in (stored or {}).get("list_rows", [])]
        fetched: dict[date, DailyListRow] = {}  # the newest page wins
        before: date | None = None  # the first page has no cursor and holds D
        pages = 0
        while True:
            page = swing_naver.get_kr_daily_list(ticker, before=before, timeout=timeout,
                                                 max_retries=retries)
            pages += 1
            for row in page.rows:
                fetched.setdefault(row.session, row)
            if fetched:
                oldest = min(fetched)
                if stored_days and max(stored_days) >= oldest:  # the pages overlap the store
                    oldest = min(oldest, min(stored_days))
                before = oldest  # an empty page keeps the cursor
            if (before is not None and before <= since) or not page.has_next:
                complete = True
                break
            if pages >= KR_DAILY_LIST_MAX_PAGES:  # read at call time
                complete = False
                break
        minute_bars: tuple | None = ()
        if minute_start is not None:
            try:
                minute_bars = tuple(swing_naver.get_kr_minute_bars(
                    ticker, start=minute_start, end=minute_end, timeout=timeout,
                    max_retries=retries))
            except Exception:  # noqa: BLE001 - a failed minute request blocks D (P-20)
                minute_bars = None
        chart_rows: tuple | None
        try:
            chart_rows = tuple(swing_naver.get_kr_adjusted_chart(
                ticker, start=since, end=datetime.now(sessions.KST).date(), timeout=timeout,
                max_retries=retries))
        except Exception:  # noqa: BLE001 - a failed chart request is the stored-event path
            chart_rows = None
        return KrDailyBundle(list_rows=tuple(fetched[d] for d in sorted(fetched)),
                             list_complete=complete, minute_bars=minute_bars,
                             chart_rows=chart_rows, stored=stored)

    def kr_daily_store(ticker: str, payload: dict) -> None:
        swing_naver.save_kr_bar_store(_cache_dir(), ticker, payload)

    return QuantFetchers(
        bars=bars,
        kr_quote=kr_quote,
        kr_flow=kr_flow,
        kr_notices=kr_notices,
        kr_news=kr_news,
        dart_disclosures=dart_disclosures,
        dart_filings=dart_filings,
        us_earnings=us_earnings,
        us_news=us_news,
        identity=resolve_instrument_identity,
        benchmark=benchmark,
        live_bars=live_bars,
        kr_notices_historical=kr_notices_historical,
        kr_daily=kr_daily,
        kr_daily_store=kr_daily_store,
    )


# --- backtest sources (spec §6.6; rulings R-48, R-72, R-79) ---------------------------------------

# SWING_STATS.requests of a backtest: real requests made through BacktestSources, by source
BACKTEST_SOURCE_COUNTERS = ("naver_basic", "naver_trend", "naver_disclosure", "naver_news",
                            "dart_pages", "us_earnings", "identity", "naver_daily")


class _MemoResponse:
    """A memoized Naver response: every ``.json()`` is a fresh deep copy of the stored body, so a
    parser can never change what the next cell reads."""

    def __init__(self, body: Any) -> None:
        self._body = body

    def json(self) -> Any:
        return copy.deepcopy(self._body)


# The swing_dart failure kind of a transport error or timeout (``swing_dart._get``)
_DART_TRANSPORT_KIND = "HTTP"
# What ``BacktestSources.phase`` reports while ``retry_failed`` runs: a timeout names it (M2)
DART_RETRY_PHASE = "DART retry"


class DartRetryStop(NamedTuple):
    """A date's ``retry_failed`` that stopped at a transport failure (final review M2): the
    ticker whose retry failed, the failure kind and how many failed memos stay as stored until
    the next date (that one included)."""

    ticker: str
    detail: str
    failed: int


def _failed_memo(stored: DartList | Exception) -> bool:
    return isinstance(stored, Exception) or stored.status == swing_dart.LIST_UNAVAILABLE


class BacktestSources:
    """The sources of one backtest run (satisfies ``backtest.BacktestSourcesLike``).

    ``fetchers()`` is ``base`` (``default_fetchers()`` when None) with the Naver basic, notice
    and news calls served by an exact-response memo keyed by ``(url, sorted params)`` (those URLs
    carry no ``as_of``, so a memo hit is the very answer a live call of the run would get, and
    every cell still runs the unchanged swing_naver parser over it); the trend call (its URL
    carries ``bizdate``) is live per cell; US earnings dates and the instrument identity are
    fetched once per ticker (the earnings rows are rebuilt per cell, ``is_past = when <
    as_of``); ``live_bars`` is None (settle's expiry probe reads the run's bars). A failing
    request or answer is re-raised and never stored, and neither is an empty or unexpected
    body (a soft outage): it is served to that call alone. ``stats()`` counts the real requests
    (``BACKTEST_SOURCE_COUNTERS``); a memo hit counts nothing.

    The KR bar bundle (P4B-2 design §5.11, rulings P-3, P-8, P-13): ``kr_daily`` stays None on a
    base without one; otherwise the base is asked once per ticker with no minute range and no
    store (whatever the caller passes), and a bundle is kept only when its list is complete and
    it has its chart, for every later call whose ``since`` is on or after the kept one. An
    incomplete or chart-less bundle is served to its call alone and an exception is never kept
    (R-79), so the next cell asks again. ``kr_daily_store`` is None: a backtest never writes the
    KR bar store.

    The DART B and I lists come from a range memo (ruling R-49): ``prefetch`` asks OpenDART once
    per type for the ticker's whole grid span (``historical_as_of(last)``, the span plus the 60 /
    730-day window, up to ``BACKTEST_DART_MEMO_MAX_PAGES`` pages) and stores the list or the
    exception; a cell inside the span gets the filings of its own window, cut the way the live
    call would (``dart_page_count`` x ``dart_max_pages`` filings, else PARTIAL) and PARTIAL when
    a truncated memo may miss part of its window; a stored exception is re-raised and a stored
    UNAVAILABLE list comes back with its detail. A cell outside the span calls the live source.
    ``retry_failed`` re-prefetches every failed type once per call, and stops at the first one
    that fails again by transport (``phase`` names the retry while it runs).
    """

    def __init__(self, base: QuantFetchers | None = None) -> None:
        self._base = base
        self._fetchers: QuantFetchers | None = None
        self._responses: dict[tuple, Any] = {}
        self._earnings: dict[str, list[tuple[datetime, str]]] = {}
        self._identities: dict[str, dict] = {}
        self._kr_daily: dict[str, tuple[date, KrDailyBundle]] = {}
        self._counts = dict.fromkeys(BACKTEST_SOURCE_COUNTERS, 0)
        self._spans: dict[str, tuple[date, date]] = {}
        self._dart: dict[tuple[str, str], DartList | Exception] = {}
        self._phase: str | None = None

    def _memo_get(self, counter: str, shape: type) -> Callable[..., Any]:
        """A memoizing ``get``: only a non-empty ``shape`` body (``dict`` for the basic, ``list``
        for a notice or news page) is stored; an empty page or another answer is served to this
        call alone, so the next cell asks again (ruling R-79)."""

        def get(url: str, *, params: Mapping[str, Any] | None = None, timeout: float,
                max_retries: int) -> _MemoResponse:
            key = (url, tuple(sorted((params or {}).items())))
            if key in self._responses:
                return _MemoResponse(self._responses[key])
            self._counts[counter] += 1
            resp = swing_naver.safe_get(url, params=params, timeout=timeout,
                                        max_retries=max_retries)
            body = resp.json()
            if isinstance(body, shape) and body:
                self._responses[key] = body
            return _MemoResponse(body)

        return get

    def _counting_get(self, counter: str) -> Callable[..., Any]:
        def get(url: str, *, params: Mapping[str, Any] | None = None, timeout: float,
                max_retries: int) -> Any:
            self._counts[counter] += 1
            return swing_naver.safe_get(url, params=params, timeout=timeout,
                                        max_retries=max_retries)

        return get

    def _build(self, base: QuantFetchers) -> QuantFetchers:
        timeout, retries = RULES.source_timeout_s, RULES.source_max_retries
        basic_get = self._memo_get("naver_basic", dict)
        trend_get = self._counting_get("naver_trend")
        notice_get = self._memo_get("naver_disclosure", list)
        news_get = self._memo_get("naver_news", list)

        def kr_quote(ticker: str, as_of: datetime) -> KrQuoteStatus:
            return swing_naver.get_kr_quote_status(ticker, as_of, timeout=timeout,
                                                   max_retries=retries, get=basic_get)

        def kr_flow(ticker: str, as_of: datetime) -> list:
            return swing_naver.get_kr_investor_flow(ticker, as_of, timeout=timeout,
                                                    max_retries=retries, get=trend_get)

        def kr_notices(ticker: str, as_of: datetime) -> NoticeList:
            return swing_naver.get_kr_exchange_notices(
                ticker, as_of, window_days=RULES.notice_window_days,
                max_pages=RULES.notice_max_pages, timeout=timeout, max_retries=retries,
                get=notice_get,
            )

        def kr_notices_historical(ticker: str, as_of: datetime) -> NoticeList:
            return swing_naver.get_kr_exchange_notices(
                ticker, as_of, window_days=RULES.notice_window_days,
                max_pages=HISTORICAL_NOTICE_MAX_PAGES, timeout=timeout, max_retries=retries,
                get=notice_get,
            )

        def kr_news(ticker: str, start: datetime, as_of: datetime) -> NewsPages:
            return swing_naver.fetch_kr_news(ticker, start, as_of,
                                             max_pages=RULES.news_max_pages, timeout=timeout,
                                             max_retries=retries, get=news_get)

        def us_earnings(ticker: str, as_of: datetime) -> list:
            if ticker not in self._earnings:
                self._counts["us_earnings"] += 1
                rows = base.us_earnings(ticker, as_of)
                self._earnings[ticker] = [(row.when, row.timing) for row in rows]
            return [swing_yahoo.EarningsRow(when=when, timing=timing, is_past=when < as_of)
                    for when, timing in self._earnings[ticker]]

        def identity(ticker: str) -> dict:
            if ticker not in self._identities:
                self._counts["identity"] += 1
                self._identities[ticker] = copy.deepcopy(base.identity(ticker))
            return copy.deepcopy(self._identities[ticker])

        def dart_disclosures(ticker: str, as_of: datetime) -> DartList:
            return self._dart_cell(swing_dart.PBLNTF_MAJOR, ticker, as_of, base.dart_disclosures)

        def dart_filings(ticker: str, as_of: datetime) -> DartList:
            return self._dart_cell(swing_dart.PBLNTF_EXCHANGE, ticker, as_of, base.dart_filings)

        base_kr_daily = base.kr_daily

        def kr_daily(ticker: str, *, since: date, minute_start: date | None,
                     minute_end: date | None, use_store: bool) -> KrDailyBundle:
            kept = self._kr_daily.get(ticker)
            if kept is not None and kept[0] <= since:
                return kept[1]
            self._counts["naver_daily"] += 1  # a failure counts too
            bundle = base_kr_daily(ticker, since=since, minute_start=None, minute_end=None,
                                   use_store=False)
            if bundle.list_complete and bundle.chart_rows is not None:
                self._kr_daily[ticker] = (since, bundle)
            return bundle

        return dataclasses.replace(
            base,
            kr_quote=kr_quote,
            kr_flow=kr_flow,
            kr_notices=kr_notices,
            kr_notices_historical=kr_notices_historical,
            kr_news=kr_news,
            dart_disclosures=dart_disclosures,
            dart_filings=dart_filings,
            us_earnings=us_earnings,
            identity=identity,
            live_bars=None,
            kr_daily=None if base_kr_daily is None else kr_daily,
            kr_daily_store=None,
        )

    @staticmethod
    def _dart_window_days(kind: str) -> int:
        """The live window of one list type: B 60 days, I 730 days (§3.5, §3.6)."""
        if kind == swing_dart.PBLNTF_MAJOR:
            return RULES.corp_action_window_days
        return RULES.designation_window_days

    def _dart_list(self, kind: str, ticker: str, as_of: datetime, *, days: int,
                   max_pages: int) -> DartList:
        """One counted ``swing_dart`` list call (``dart_pages`` += its pages)."""
        fetch = (swing_dart.get_disclosures if kind == swing_dart.PBLNTF_MAJOR
                 else swing_dart.get_exchange_filings)
        listing = fetch(ticker, as_of, days=days, cache_dir=_cache_dir(),
                        timeout=RULES.source_timeout_s, max_retries=RULES.source_max_retries,
                        page_count=RULES.dart_page_count, max_pages=max_pages)
        self._counts["dart_pages"] += listing.pages_fetched
        return listing

    def _prefetch_kind(self, ticker: str, kind: str) -> None:
        first, last = self._spans[ticker]
        try:
            value: DartList | Exception = self._dart_list(
                kind, ticker, sessions.historical_as_of(last),
                days=(last - first).days + self._dart_window_days(kind),
                max_pages=BACKTEST_DART_MEMO_MAX_PAGES,
            )
        except Exception as exc:  # stored and re-raised to every cell (never an answer)
            value = exc
        self._dart[(ticker, kind)] = value

    def _dart_cell(self, kind: str, ticker: str, as_of: datetime,
                   live: Callable[..., DartList]) -> DartList:
        """The cell's list: the live call outside the prefetched span, else the memo cut to the
        cell's window exactly as the live call would cut it."""
        end = sessions.kst_date(as_of)
        span = self._spans.get(ticker)
        if span is None or not span[0] <= end <= span[1] or (ticker, kind) not in self._dart:
            listing = live(ticker, as_of)
            self._counts["dart_pages"] += listing.pages_fetched
            return listing
        stored = self._dart[(ticker, kind)]
        if isinstance(stored, Exception):
            raise stored.with_traceback(None)
        if stored.status == swing_dart.LIST_UNAVAILABLE:
            return DartList(swing_dart.LIST_UNAVAILABLE, (), stored.detail, 0)
        start = end - timedelta(days=self._dart_window_days(kind))
        kept = tuple(f for f in stored.filings if start <= f.rcept_dt <= end)  # newest first
        cap = RULES.dart_page_count * RULES.dart_max_pages
        if len(kept) > cap:  # the live call stops after dart_max_pages pages
            return DartList(swing_dart.LIST_PARTIAL, kept[:cap], "", RULES.dart_max_pages)
        pages = min(RULES.dart_max_pages, max(1, math.ceil(len(kept) / RULES.dart_page_count)))
        truncated = stored.status == swing_dart.LIST_PARTIAL
        if truncated and (not stored.filings or start <= stored.filings[-1].rcept_dt):
            return DartList(swing_dart.LIST_PARTIAL, kept, "", pages)  # may miss old filings
        return DartList(swing_dart.LIST_OK, kept, "", pages)

    def fetchers(self) -> QuantFetchers:
        """The run's one fetcher set, built on the first call (the same object every call)."""
        if self._fetchers is None:
            base = self._base if self._base is not None else default_fetchers()
            self._fetchers = self._build(base)
        return self._fetchers

    def prefetch(self, ticker: str, *, first: date, last: date) -> None:
        """KR only: the DART B and I range memo of ``ticker`` for grid dates ``first … last``."""
        if C.market_of(ticker) != C.MARKET_KR:
            return
        self._spans[ticker] = (first, last)
        for kind in (swing_dart.PBLNTF_MAJOR, swing_dart.PBLNTF_EXCHANGE):
            self._prefetch_kind(ticker, kind)

    def retry_failed(self) -> DartRetryStop | None:
        """Re-prefetch, once, every (ticker, type) whose memo is an exception or UNAVAILABLE,
        until one comes back UNAVAILABLE by transport (final review M2): an unreachable
        OpenDART costs a full timeout and backoff per call, so that date retries nothing more.
        The memos left stay as stored (their cells fail closed) and the next call retries
        them; the stop is returned for the engine's stderr line, else None."""
        self._phase = DART_RETRY_PHASE
        try:
            for ticker, kind in [key for key, stored in self._dart.items()
                                 if _failed_memo(stored)]:
                self._prefetch_kind(ticker, kind)
                stored = self._dart[(ticker, kind)]
                if (not isinstance(stored, Exception)
                        and stored.status == swing_dart.LIST_UNAVAILABLE
                        and stored.detail == _DART_TRANSPORT_KIND):
                    failed = sum(1 for memo in self._dart.values() if _failed_memo(memo))
                    return DartRetryStop(ticker, stored.detail, failed)
        finally:
            self._phase = None
        return None

    def phase(self) -> str | None:
        """``DART_RETRY_PHASE`` while ``retry_failed`` runs, else None: the backtest timeout
        line names it (final review M2)."""
        return self._phase

    def stats(self) -> dict[str, int]:
        """Real requests made so far, per ``BACKTEST_SOURCE_COUNTERS`` name; ``naver_daily``
        counts KR bar bundle fetches, each of which can be several Naver requests."""
        return dict(self._counts)


def backtest_sources() -> BacktestSources:
    """The runner's backtest sources over ``default_fetchers()`` (looked up per call)."""
    return BacktestSources()


def source_call(
    fn: Callable[..., Any],
    *args: Any,
    deadline: float,
    monotonic: Callable[[], float],
    **kwargs: Any,
) -> tuple[str, Any, str]:
    """(status, result, detail).

    Past the deadline → (UNAVAILABLE, None, "budget"); a market-specific source asked about
    another market → (OUT_OF_SCOPE, None, "out_of_scope"); any other error → (UNAVAILABLE,
    None, <exception type>); else (OK, result, "").
    """
    if monotonic() > deadline:
        return C.SRC_UNAVAILABLE, None, "budget"
    try:
        return C.SRC_OK, fn(*args, **kwargs), ""
    except VendorOutOfScopeError:
        return C.SRC_OUT_OF_SCOPE, None, "out_of_scope"
    except Exception as exc:  # a failing source is a status, never a crash
        return C.SRC_UNAVAILABLE, None, type(exc).__name__


def peek_signal_date(ticker: str, *, as_of: datetime, fetchers: QuantFetchers | None = None) -> str:
    """Last confirmed stock session (ISO); the §3.2 weekday rule when bars are missing."""
    f = fetchers or default_fetchers()
    market = C.market_of(ticker)
    with contextlib.suppress(Exception):
        frame = sessions.confirmed_frame(
            f.bars(ticker, as_of=as_of, market=market).frame, market, as_of
        )
        if not frame.empty:
            return frame.index[-1].date().isoformat()
    return sessions.last_confirmed_weekday(as_of, market).isoformat()


def _finite(*xs: float) -> bool:
    """Every value is a finite number: None, NaN and ±inf are not (final review M8)."""
    return all(x is not None and math.isfinite(x) for x in xs)


def _nearest_tick(p: Decimal, market: str) -> Decimal:
    """Snap a reference close to the tick grid.

    Yahoo serves US prices with float32 noise (e.g. 150.8800048828125); the emitted
    ``market_ref.last_close`` must be on tick (§5.3 invariant 3). On-tick closes are unchanged.
    """
    lo, hi = ticks.floor_tick(p, market), ticks.ceil_tick(p, market)
    return lo if p - lo <= hi - p else hi


def _worst(*statuses: str) -> str:
    """The most severe status; at equal severity a non-OK one wins (P3-06: OK never hides it)."""
    return max(statuses, key=lambda s: (C.SOURCE_SEVERITY[s], s != C.SRC_OK))


_QUIET_STATUSES = frozenset({C.SRC_OK, C.SRC_NOT_USED, C.SRC_OUT_OF_SCOPE})


def _dart_detail(status: str, listing: DartList | None, call_detail: str) -> str:
    """One DART list's failure kind: the list's own ``detail`` (RATE_LIMITED, KEY_ERROR, OTHER,
    NO_CORP_CODE) when it came back, else the ``source_call`` detail; the status token if empty."""
    detail = listing.detail if listing is not None else call_detail
    return detail or status


def _float_or_none(x: Any) -> float | None:
    """A JSON-safe float: NaN/inf (a NaN signal bar) become None (the store refuses NaN)."""
    v = float(x)
    return v if math.isfinite(v) else None


def _volume_profile_or_none(stock: pd.DataFrame) -> dict | None:
    """The ENTRY brief's pre-signal volume evidence, or None: display-only evidence never fails a
    run (any other exception still reaches ``build_quant``'s ``quant_error``)."""
    try:
        return indicators.volume_profile(stock)
    except (ArithmeticError, IndexError, KeyError, TypeError, ValueError):
        return None


class _Build:
    """Mutable accumulator; ``snapshot()`` freezes whatever was filled (also after an exception)."""

    def __init__(self, ticker: str, as_of: datetime, f: QuantFetchers, base: QuantSnapshot, *,
                 mode: str = C.MODE_ENTRY, position: Mapping[str, Any] | None = None,
                 persist_kr_bars: bool = False):
        self.ticker, self.as_of, self.f, self.base = ticker, as_of, f, base
        self.mode, self.position = mode, position
        self.persist_kr_bars = persist_kr_bars
        # the Naver KR bar check of the stock frame (P4B-2), None when not configured
        self._kr_bars: kr_bars.KrBarsResult | None = None
        self.market = base.market
        self.realtime = base.realtime
        self.deadline = f.monotonic() + RULES.quant_budget_s
        self.fields: dict[str, Any] = {}
        self.sources = dict(base.sources)
        self.data = dataclasses.asdict(base.data)
        self.kr = None if base.kr is None else dataclasses.asdict(base.kr)
        self.warnings: list[str] = []
        self.signal_date = date.fromisoformat(base.signal_date)
        self.source_detail: dict[str, str] = {}

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[str, Any, str]:
        return source_call(fn, *args, deadline=self.deadline, monotonic=self.f.monotonic, **kwargs)

    def snapshot(self) -> QuantSnapshot:
        kr = None if self.kr is None else type(self.base.kr)(**self.kr)
        return dataclasses.replace(
            self.base,
            sources=self.sources,
            data=type(self.base.data)(**self.data),
            kr=kr,
            warnings=tuple(C.ordered_warnings(self.warnings)),
            source_detail=dict(self.source_detail),
            **self.fields,
        )

    def _detail(self, key: str, status: str, detail: str) -> None:
        """§3.1 SWING_STATS diagnostics: a short machine token for an UNAVAILABLE source."""
        if status == C.SRC_UNAVAILABLE:
            self.source_detail[key] = detail or status

    # -- steps -----------------------------------------------------------------------------------
    def _bars(self, symbol: str, key: str) -> pd.DataFrame | None:
        status, bars, detail = self.call(
            self.f.bars, symbol, as_of=self.as_of, market=self.market
        )
        frame = None
        if status == C.SRC_OK:
            frame = sessions.confirmed_frame(bars.frame, self.market, self.as_of)
            if frame.empty:
                status, frame, detail = C.SRC_UNAVAILABLE, None, "no_confirmed_bars"
        self.sources[key] = status
        self._detail(key, status, detail)
        return frame

    def run(self) -> None:
        if self.mode == C.MODE_MANAGE:
            self._run_manage()
            return
        index_symbol = self.f.benchmark(self.ticker)
        self.data["index_symbol"] = index_symbol
        stock = self._bars(self.ticker, "bars")
        index = self._bars(index_symbol, "index_bars")
        if stock is not None:
            self.signal_date = stock.index[-1].date()
            self.fields["signal_date"] = self.signal_date.isoformat()
        quote, flow_rows, notices, i_filings, b_filings, earnings_rows = self._sources()
        stock = self._verify_kr(stock)
        self._data_facts(stock, index, quote)
        ind = self._bar_facts(stock, flow_rows) if stock is not None else None
        if stock is not None:
            self.fields["volume_profile"] = _volume_profile_or_none(stock)
        valid = (
            ind is not None
            and index is not None
            and not self.data["stale"]
            and not self.data["bar_nan"]
            and self.data["history_sessions"] >= RULES.min_history_sessions
        )
        longest = None
        if valid:
            longest = self._analysis(ind, index, index_symbol, i_filings, earnings_rows)
        if self.market == C.MARKET_KR:
            self._kr_lists(notices, b_filings, i_filings, longest)
        if ind is not None:
            self._market_ref(ind)

    def _run_manage(self) -> None:
        """§3.14 MANAGE facts: the entry plan's numbers first, then the same sources as ENTRY
        except news and the US identity, no analysis (R-24, R-16)."""
        plan = manage.PlanFacts.from_plan(self.position["entry_plan"])
        index_symbol = self.f.benchmark(self.ticker)
        self.data["index_symbol"] = index_symbol
        stock = self._bars(self.ticker, "bars")
        index = self._bars(index_symbol, "index_bars")
        if stock is not None:
            self.signal_date = stock.index[-1].date()
            self.fields["signal_date"] = self.signal_date.isoformat()
        quote, flow_rows, notices, i_filings, b_filings, earnings_rows = self._sources()
        stock = self._verify_kr(stock)
        self._data_facts(stock, index, quote)
        ind = self._bar_facts(stock, flow_rows) if stock is not None else None
        self.fields["manage"] = self._manage_facts(plan, stock, index, i_filings, earnings_rows)
        if self.market == C.MARKET_KR:
            window = (sessions.next_weekday(self.signal_date), plan.window_end)
            self._kr_lists(notices, b_filings, i_filings, None, window=window)
        if ind is not None:
            self._market_ref(ind)

    def _manage_facts(self, plan: manage.PlanFacts, stock: pd.DataFrame | None,
                      index: pd.DataFrame | None, i_filings: tuple,
                      earnings_rows: list | None) -> dict:
        m, t, pos = self.market, self.signal_date, self.position
        fill_date = date.fromisoformat(pos["fill_date"])
        fill = ticks.D(pos["avg_fill_price"])
        source_ok = self.sources["earnings"] == C.SRC_OK
        if m == C.MARKET_KR:
            est = ev.kr_earnings_estimate(i_filings, as_of=self.as_of, signal_date=t,
                                          source_ok=source_ok)
            items, unknown = ev.kr_earnings_events(est), est.unknown
        else:
            items, unknown = ev.us_earnings_events(earnings_rows or [], as_of=self.as_of,
                                                   source_ok=source_ok)
        self.fields["events"] = tuple(e.to_state() for e in items)
        self.fields["earnings_unknown"] = bool(unknown)
        if unknown:
            self.warnings.append(C.EARNINGS_DATE_UNKNOWN)
        candidate = manage.next_blocking_reaction(items, after=t, until=plan.window_end)
        raw = None if stock is None else float(stock["Close"].iloc[-1])
        # on the tick grid, as market_ref.last_close: a float32 US close (150.8800048828125)
        # must meet a stop of 150.88 (ruling R-26)
        close = (float(_nearest_tick(ticks.D(raw), m))
                 if raw is not None and math.isfinite(raw) else None)
        index_finite = index is not None and math.isfinite(float(index["Close"].iloc[-1]))
        open_r = to_target_r = mfe = mae = None
        if close is not None:
            c_dec = ticks.D(close)
            open_r = manage.r_multiple(c_dec, base=fill, c=plan.c,
                                       risk_per_share=plan.risk_per_share)
            to_target_r = manage.r_units(plan.target - c_dec, plan.risk_per_share)
        if stock is not None:
            mfe, mae = manage.excursions(stock, fill_date=fill_date, signal_date=t, fill=fill,
                                         c=plan.c, risk_per_share=plan.risk_per_share)
        return {
            "plan_signal_date": plan.signal_date.isoformat(),
            "fill_date": fill_date.isoformat(),
            "window_end": plan.window_end.isoformat(),
            "c_ceil": ticks.money_out(plan.c, m),
            "risk_per_share": ticks.money_out(plan.risk_per_share, m),
            "sessions_held": None if index is None else manage.sessions_held(index, fill_date, t),
            "close": close,
            "index_close_finite": bool(index_finite),
            "open_r": open_r,
            "mfe_r": mfe,
            "mae_r": mae,
            "to_target_r": to_target_r,
            "events": [e.to_state() for e in items],
            "event_candidate": None if candidate is None else candidate.isoformat(),
        }

    def _sources(self) -> tuple:
        m, t, as_of = self.market, self.ticker, self.as_of
        quote = flow_rows = notices = None
        i_filings: tuple = ()
        b_filings: tuple = ()
        earnings_rows = None
        if m == C.MARKET_KR:
            st, quote, detail = self.call(self.f.kr_quote, t, as_of)
            if st == C.SRC_OK and not self.realtime:
                st = C.SRC_NOT_PIT
                self.warnings.append(C.KR_STATUS_NOT_PIT)
            self.sources["kr_quote"] = st
            self._detail("kr_quote", st, detail)
            k = self.kr
            # Realtime freshness hangs on localTradedAt (§3.2): a quote without it cannot verify
            # the session, so it is KR_STATUS_UNVERIFIED (fail closed, §3.2 / Q6), not a pass.
            k["status_verified"] = quote is not None and (
                not self.realtime or quote.local_traded_at is not None
            )
            if quote is not None:
                k["unsupported_instrument"] = kr_signals.instrument_unsupported(
                    quote.stock_end_type, quote.stock_name
                )
                self.fields["company_name"] = quote.stock_name
                if self.realtime:
                    k["halted"] = quote.halted
                    k["trade_stop_name"] = quote.trade_stop_name
                    k["tradable_status"] = quote.tradable_status
                    lta = quote.local_traded_at
                    k["local_traded_at"] = None if lta is None else lta.isoformat()
                    if lta is not None and sessions.kst_date(lta) == self.signal_date:
                        k["after_market_price"] = quote.after_market_price
            st, flow_rows, detail = self.call(self.f.kr_flow, t, as_of)
            self.sources["kr_flow"] = st
            self._detail("kr_flow", st, detail)
            if st != C.SRC_OK:
                flow_rows = None
                self.warnings.append(C.FLOW_DATA_MISSING)
            notices_fn = self.f.kr_notices
            if (not self.realtime and self.mode == C.MODE_ENTRY
                    and self.f.kr_notices_historical is not None):
                notices_fn = self.f.kr_notices_historical  # the historical page cap (§6.6)
            st, notices, detail = self.call(notices_fn, t, as_of)
            if st == C.SRC_OK and not notices.complete:
                st = C.SRC_PARTIAL
            self.sources["kr_notices"] = st
            self._detail("kr_notices", st, detail)
            if self.mode != C.MODE_MANAGE:  # MANAGE reads no news (R-24)
                start = as_of - timedelta(days=RULES.news_window_days)
                st, pages, detail = self.call(self.f.kr_news, t, start, as_of)
                if st == C.SRC_OK and not self.realtime and not pages.complete:
                    st = C.SRC_PARTIAL  # the pages never reached the window start (§6.6)
                self.sources["news"] = st
                self._detail("news", st, detail)
                self.fields["news_text"] = (
                    swing_naver.render_kr_news(pages)
                    if pages is not None
                    else f"DATA_UNAVAILABLE: news — {st}"
                )
            sb, b_list, b_call = self.call(self.f.dart_disclosures, t, as_of)
            si, i_list, i_call = self.call(self.f.dart_filings, t, as_of)
            b_status = b_list.status if b_list is not None else sb
            i_status = i_list.status if i_list is not None else si
            b_filings = b_list.filings if b_list is not None else ()
            i_filings = i_list.filings if i_list is not None else ()
            self.sources["dart"] = _worst(b_status, i_status)
            self.sources["earnings"] = i_status
            self._dart_details((b_status, b_list, b_call), (i_status, i_list, i_call))
        else:
            if self.mode != C.MODE_MANAGE:  # MANAGE needs no identity (R-24)
                _, ident, _ = self.call(self.f.identity, t)
                ident = ident or {}
                self.fields["instrument_quote_type"] = ident.get("quote_type")
                self.fields["company_name"] = ident.get("company_name")
            st, earnings_rows, detail = self.call(self.f.us_earnings, t, as_of)
            self.sources["earnings"] = st
            self._detail("earnings", st, detail)
            if self.mode == C.MODE_MANAGE:
                return quote, flow_rows, notices, i_filings, b_filings, earnings_rows
            # §3.1 / §6.6: the window is date-granular. A non-realtime as_of (d 21:30 KST =
            # d 07:30/08:30 ET) falls before the US d session, the plan's entry session, so
            # its window ends on the ET date before; realtime keeps as_of's ET date
            et_date = as_of.astimezone(sessions.ET).date()
            end = et_date if self.realtime else et_date - timedelta(days=1)
            st, text, detail = self.call(
                self.f.us_news, t, end - timedelta(days=RULES.news_window_days), end
            )
            if st == C.SRC_OK and str(text).startswith(_NO_DATA_PREFIX):
                st, detail = C.SRC_UNAVAILABLE, "no_data"
            if st == C.SRC_OK and not self.realtime:
                st = C.SRC_NOT_PIT
            self.sources["news"] = st
            self._detail("news", st, detail)
            self.fields["news_text"] = (
                str(text) if text is not None else f"DATA_UNAVAILABLE: news — {st}"
            )
        return quote, flow_rows, notices, i_filings, b_filings, earnings_rows

    def _verify_kr(self, stock: pd.DataFrame | None) -> pd.DataFrame | None:
        """The KR stock frame checked against Naver (P4B-2 design §5.2, §5.8; P-27, P-29): asked
        after every other source, so a slow Naver can only cost itself. Returns the ``adj``
        indicator frame on the verified path, else the Yahoo frame unchanged (not configured, US,
        no stock frame, or the fallback path); the index frame is never verified. Naver checks the
        rows within ``kr_bars.FRAME_LOOKBACK_DAYS`` of ``as_of`` (``lookback_frame``, final review
        F2): a same-day bar cache with an earlier start never moves ``since`` past the page cap.
        A fallback verify decides, and a failed minute request on a realtime run, reach
        ``source_detail["kr_daily"]`` (design §5.8, final review F3)."""
        if self.market != C.MARKET_KR or self.f.kr_daily is None or stock is None:
            return stock
        frame = kr_bars.lookback_frame(stock, as_of=self.as_of)
        signal_date = frame.index[-1].date()  # the confirmed Yahoo frame's D (P-29)
        minute_start, minute_end = kr_bars.minute_window(frame, realtime=self.realtime)
        status, bundle, detail = self.call(
            self.f.kr_daily, self.ticker, since=frame.index[0].date(),
            minute_start=minute_start, minute_end=minute_end, use_store=self.realtime,
        )
        if status != C.SRC_OK:
            self._detail("kr_daily", status, detail)
        result = kr_bars.verify(
            frame, bundle if status == C.SRC_OK else None, signal_date=signal_date,
            as_of=self.as_of, realtime=self.realtime, unavailable_detail=detail,
        )
        self._kr_bars = result
        if result.path == kr_bars.BARS_PATH_FALLBACK:
            self.source_detail.setdefault("kr_daily", result.detail)
        elif self.realtime and status == C.SRC_OK and bundle.minute_bars is None:
            self.source_detail.setdefault("kr_daily", "minute_unavailable")  # P-20: D is blocked
        if (self.persist_kr_bars and result.store_payload is not None
                and self.f.kr_daily_store is not None):
            # any failure, whatever its type, is a recorded store failure, never a crash (P-13)
            st, _, store_detail = self.call(self.f.kr_daily_store, self.ticker,
                                            result.store_payload)
            if st != C.SRC_OK:
                self.source_detail["kr_bars_store"] = store_detail or st
        if result.path == kr_bars.BARS_PATH_VERIFIED and result.adj is not None:
            return result.adj
        return stock

    def _dart_details(
        self, b: tuple[str, DartList | None, str], i: tuple[str, DartList | None, str]
    ) -> None:
        """§3.1: the DART failure kind (RATE_LIMITED / KEY_ERROR / OTHER / …) for SWING_STATS.

        Each side is (final status, the list when it came back, the ``source_call`` detail).
        """
        sides = [
            (name, _dart_detail(*side))
            for name, side in (("B", b), ("I", i))
            if side[0] not in _QUIET_STATUSES
        ]
        kinds = {kind for _, kind in sides}
        if len(kinds) == 1:
            self.source_detail["dart"] = kinds.pop()
        elif kinds:
            self.source_detail["dart"] = ",".join(f"{name}:{kind}" for name, kind in sides)
        if i[0] == C.SRC_UNAVAILABLE:  # KR earnings come from the same I list (§3.6)
            self.source_detail["earnings"] = _dart_detail(*i)

    def _data_facts(
        self, stock: pd.DataFrame | None, index: pd.DataFrame | None, quote: KrQuoteStatus | None
    ) -> None:
        d = self.data
        d["stock_ok"], d["index_ok"] = stock is not None, index is not None
        d["stock_last_session"] = None if stock is None else stock.index[-1].date().isoformat()
        d["index_last_session"] = None if index is None else index.index[-1].date().isoformat()
        lta = quote.local_traded_at if (quote is not None and self.realtime) else None
        manage = self.mode == C.MODE_MANAGE
        # MANAGE without localTradedAt: the KR historical rule, the last confirmed index
        # session (R-31); ENTRY blocks on KR_STATUS_UNVERIFIED instead.
        realtime = self.realtime and not (manage and lta is None)
        expected, cal = sessions.expected_last_session(
            self.market, self.as_of, realtime=realtime, local_traded_at=lta, index_frame=index
        )
        if manage and realtime and self.market == C.MARKET_KR:
            # MANAGE with localTradedAt: the later of the quote's date and the last confirmed
            # index session, so a quote older than the index (R-31's reasoning, final review
            # M1) cannot hide a stock bar the index has; ENTRY refuses such a quote (C-9).
            index_session, _ = sessions.expected_last_session(
                self.market, self.as_of, realtime=False, local_traded_at=None, index_frame=index
            )
            if index_session is not None and index_session > expected:
                expected = index_session
        if (self.market == C.MARKET_US and not self.realtime and self.mode == C.MODE_ENTRY
                and index is not None):
            # A historical US ENTRY: the last confirmed index session at as_of (spec §6.6; the
            # NYSE holiday table covers 2026-2027 only). US MANAGE keeps the weekday rule.
            expected = sessions.session_dates(index)[-1]
        self.warnings += list(cal)
        d["expected_last_session"] = None if expected is None else expected.isoformat()
        if stock is not None and index is not None and expected is not None:
            d["stale"] = expected not in sessions.session_dates(
                stock
            ) or expected not in sessions.session_dates(index)
        # §3.10 BAR_NAN: NaN in O/H/L/C/V of the last stock bar or the last index bar
        d["bar_nan"] = any(
            frame is not None and bool(frame.iloc[-1][list(_OHLCV)].isna().any())
            for frame in (stock, index)
        )
        d["history_sessions"] = 0 if stock is None else len(stock)

    def _bar_facts(self, stock: pd.DataFrame, flow_rows: list | None) -> pd.DataFrame:
        """Indicators, levels and the KR exchange facts. ``stock`` is the ``adj`` frame on the
        Naver-verified path (every level and indicator reads it); the band, ``locked``, the
        cross-check and the D bar read the corrected raw frame there (design §5.2, §5.7)."""
        m = self.market
        res = self._kr_bars
        verified = (res is not None and res.path == kr_bars.BARS_PATH_VERIFIED
                    and res.raw is not None)
        if self.kr is not None and res is not None:  # both paths, before any return (P-26)
            k = self.kr
            k["bars_path"], k["bars_detail"] = res.path, res.detail
            k["bars_audit"] = res.summary()
        ind = indicators.compute_indicators(stock)
        lv = indicators.levels_at(ind)
        self.fields["levels"] = lv
        self.fields["zero_volume_last_bar"] = bool(lv["volume"] == 0)
        # NaN stays unknown (None), but +inf (a zero Adj Close back in the window) is a surge:
        # ALERT_DESIGNATED keeps failing closed, so M8's isfinite ``_finite`` is not used here.
        rets = (lv["ret_5"], lv["ret_15"])
        self.fields["surge_proxy"] = (
            None
            if any(r is None or math.isnan(r) for r in rets)
            else kr_signals.surge_proxy(*rets)
        )
        self.fields["price_floor_ok"] = bool(lv["close"] >= RULES.price_floor[m])
        window = stock["Volume"].iloc[-(RULES.illiquid_zero_volume_sessions + 1) : -1]
        self.fields["liquidity"] = {
            "adv20_value": lv["adv20_value"],
            "adv20_shares": lv["adv20_shares"],
            "zero_volume_days": int((window == 0).sum()),
        }
        if m != C.MARKET_KR:
            self.fields["limits"] = {"day1_upper": None, "day1_lower": None, "locked": False}
            return ind
        if not _finite(lv["close"]):
            self.fields["limits"] = {"day1_upper": None, "day1_lower": None, "locked": False}
            return ind
        # the KR exchange facts' frame: the corrected raw prices on the verified path (adj(D) =
        # raw(D), so the day-1 limits and the adj levels share one unit), else Yahoo's
        bars = res.raw if verified else stock
        close = ticks.D(float(bars["Close"].iloc[-1]))
        lower, upper = ticks.krx_daily_limits(close)
        locked = False
        # F1 (spec §3.2): the signal bar must lie inside the KRX daily band of its base price.
        # Verified path: Naver's basePrice(D) (design §5.7); without the D list row there is none
        # and the band is not evaluated (SIGNAL_BAR_UNVERIFIED blocks the night, P-26).
        # Otherwise the previous stock close: no previous bar (a first listed session) passes, a
        # non-finite one is not evaluated (``unevaluable`` and the tick-history check fail it).
        in_band: bool | None = True
        out_of_band: tuple[str, ...] = ()
        base: Decimal | None = None
        if verified:
            if res.base_price is None:
                in_band = None
            else:
                base = ticks.D(res.base_price)
        else:
            prev_close = float(stock["Close"].iloc[-2]) if len(stock) >= 2 else None
            if prev_close is not None and not _finite(prev_close):
                # A non-finite (NaN or ±inf) D-1 close is a data defect (DATA_UNAVAILABLE,
                # degraded), never QUANT_ERROR (N1): the previous-day limits are unknown, so
                # ``locked`` stays False; the day-1 limits above still come from the D close.
                self.data["unevaluable"] = (*self.data["unevaluable"], "prev_close")
                in_band = None
            elif prev_close is not None:
                base = ticks.D(prev_close)
        if base is not None:
            prev_lower, prev_upper = ticks.krx_daily_limits(base)
            up_edge = prev_upper
            for _ in range(RULES.limit_locked_ticks):
                up_edge = ticks.tick_down(up_edge, m)
            locked = close >= up_edge or close <= ticks.n_ticks_up(
                prev_lower, RULES.limit_locked_ticks, m
            )
            last = bars.iloc[-1]
            checked = _BAND_CLOSE_ONLY if self.mode == C.MODE_MANAGE else _BAND_PRICES
            out_of_band = tuple(
                name for name, column in checked
                if not ticks.in_daily_band(float(last[column]), base,
                                           RULES.kr_crosscheck_tol_ticks)
            )
            in_band = not out_of_band
        self.fields["limits"] = {
            "day1_upper": ticks.price_out(upper, m),
            "day1_lower": ticks.price_out(lower, m),
            "locked": bool(locked),
        }
        if verified:
            # the strict window of the corrected frame (design §5.5); HISTORY_ADJUSTED means
            # rows before a confirmed corporate action
            recent_ok, older_off = res.recent_ok, res.has_adjusted_rows
        else:
            recent_ok, older_off = kr_signals.tick_history_check(stock)
        cross = kr_signals.kr_crosscheck(bars, flow_rows or [], signal_date=self.signal_date)
        k = self.kr
        k["price_verified"] = bool(cross.verified and recent_ok and in_band is not False)
        k["in_band"] = in_band
        k["out_of_band"] = out_of_band
        k["crosscheck_pairs"] = cross.pairs
        # P-10: a failed cross-check, the unverified signal bar, an unverified strict window,
        # an off-tick recent price, the band, else the cross-check's own detail
        if not cross.verified:
            k["crosscheck_detail"] = cross.detail
        elif verified and res.signal_bar_unverified:
            k["crosscheck_detail"] = kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED
        elif verified and res.window_unverified:
            k["crosscheck_detail"] = kr_signals.CROSSCHECK_BARS_UNVERIFIED
        elif not recent_ok:
            k["crosscheck_detail"] = "RECENT_OFF_TICK"
        elif in_band is False:
            k["crosscheck_detail"] = kr_signals.CROSSCHECK_OUT_OF_BAND
        else:
            k["crosscheck_detail"] = cross.detail
        if flow_rows is not None and not cross.d_row_present:
            self.warnings.append(C.SIGNAL_DAY_FLOW_MISSING)
        if older_off:
            self.warnings.append(C.HISTORY_ADJUSTED)
        if flow_rows and _finite(lv["adv20_shares"]) and lv["adv20_shares"] > 0:
            summary = kr_signals.flow_summary(
                flow_rows, adv20_shares=lv["adv20_shares"], signal_date=self.signal_date
            )
            k["flow"] = None if summary is None else summary.to_state()
        return ind

    def _analysis(
        self,
        ind: pd.DataFrame,
        index: pd.DataFrame,
        index_symbol: str,
        i_filings: tuple,
        earnings_rows: list | None,
    ) -> int | None:
        m, lv = self.market, self.fields["levels"]
        index_ind = indicators.compute_indicators(index)
        reg = regime.compute_regime(index_ind, index_symbol)
        rsd = rs.relative_strength(ind, index_ind)
        self.fields["regime"], self.fields["rs"] = reg, rsd
        # The data checks passed, so a non-finite input here is a data defect, not a market
        # judgment: DATA_UNAVAILABLE (degraded, claims no key), never NO_SETUP/ILLIQUID (§3.10).
        unevaluable = [
            name
            for name, bad in (
                ("regime", reg is None),
                ("relative_strength", rsd is None),
                ("liquidity", not _finite(lv["adv20_value"], lv["adv20_shares"])),
            )
            if bad
        ]
        if unevaluable:  # merged: _bar_facts may already have marked "prev_close"
            self.data["unevaluable"] = (*self.data["unevaluable"], *unevaluable)
            return None
        kinds = self.base.entry_kinds
        hits, rejected = setups.detect_setups(
            ind, market=m, rs_state=rsd["state"], regime_gate=reg["gate"], entry_kinds=kinds
        )
        if not hits and any(setups.REJECT_INSUFFICIENT in r for r in rejected.values()):
            self.data["unevaluable"] = (*self.data["unevaluable"], "setup_inputs")
            return None
        self.fields["setups"] = tuple(h.to_state(m) for h in hits)
        self.fields["rejected_setups"] = {k: tuple(v) for k, v in rejected.items()}
        source_ok = self.sources["earnings"] == C.SRC_OK
        if m == C.MARKET_KR:
            est = ev.kr_earnings_estimate(
                i_filings, as_of=self.as_of, signal_date=self.signal_date, source_ok=source_ok
            )
            items, unknown, started = ev.kr_earnings_events(est), est.unknown, est.started
        else:
            items, unknown = ev.us_earnings_events(
                earnings_rows or [], as_of=self.as_of, source_ok=source_ok
            )
            started = False
        self.fields["events"] = tuple(e.to_state() for e in items)
        self.fields["earnings_unknown"] = bool(unknown)
        if unknown:
            self.warnings.append(C.EARNINGS_DATE_UNKNOWN)
        stops = sorted({h.time_stop for h in hits})
        exit_before = {
            ts: ev.exit_before_for(items, signal_date=self.signal_date, time_stop=ts)
            for ts in stops
        }
        self.fields["exit_before_by_ts"] = {
            str(ts): {"exit_before": None if d is None else d.isoformat(), "reason": r}
            for ts, (d, r) in exit_before.items()
        }
        longest = max(stops) if stops else None
        self.fields["event_too_close"] = bool(hits) and ev.event_too_close(
            exit_before[longest][0], signal_date=self.signal_date, started=started
        )
        highs, _ = indicators.confirmed_pivots(ind)
        pivot_highs = [ticks.D(float(ind["High"].iloc[i])) for i in highs]
        lim = self.fields["limits"]
        atr = ticks.D(lv["atr14"])
        ctx = GateContext(
            market=m,
            last_close=ticks.D(lv["close"]),
            atr=atr,
            day1_upper=None if lim["day1_upper"] is None else ticks.D(lim["day1_upper"]),
            day1_lower=None if lim["day1_lower"] is None else ticks.D(lim["day1_lower"]),
            entry_kinds=tuple(kinds),
            signal_date=self.signal_date,
            menu_ids=None,
        )
        menu, candidates = build_menu(
            hits,
            atr=atr,
            market=m,
            pivot_highs=pivot_highs,
            hh55=ticks.D(lv["hh55"]),
            hh250=ticks.D(lv["hh250"]),
            exit_before_by_ts=exit_before,
            ctx=ctx,
            check=gates.check_bracket_ctx,
        )
        self.fields["menu"] = tuple(b.to_state(m) for b in menu)
        self.fields["candidates"] = tuple(candidates)
        return longest

    def _kr_lists(
        self, notices: NoticeList | None, b_filings: tuple, i_filings: tuple, longest: int | None,
        *, window: tuple[date, date] | None = None,
    ) -> None:
        k = self.kr
        if notices is not None:
            if window is None:
                ts = longest if longest is not None else max(RULES.time_stop_sessions.values())
                window = sessions.holding_window(self.signal_date, ts)
            ns = kr_signals.notice_state(
                notices.notices, as_of=self.as_of, signal_date=self.signal_date, window=window
            )
            k["halt_notice"] = ns.halt
            k["active_designations"] = tuple(ns.active_block)
            k["warn_designation"] = ns.warn
            k["ref_price_in_window"] = ns.ref_price_in_window
            k["notices"] = tuple(ns.rows)
            if ns.warn:
                self.warnings.append(C.WARN_DESIGNATION)
        ds = kr_signals.dart_state(b_filings, i_filings, as_of=self.as_of)
        k["halt_notice"] = bool(k["halt_notice"]) or ds.halt  # DART I halts count too (§3.5)
        k["landmine_recent"] = tuple(ds.landmine_recent)
        k["corp_action_recent"] = tuple(ds.corp_action_recent)
        k["long_term_designations"] = tuple(ds.long_term_designations)
        k["classified_filings"] = tuple(ds.classified)

    def _market_ref(self, ind: pd.DataFrame) -> None:
        m, lv = self.market, self.fields["levels"]
        last = ind.iloc[-1]
        reg, rsd = self.fields.get("regime"), self.fields.get("rs")
        self.fields["brief_digest"] = {
            "signal_bar": {
                "o": _float_or_none(last["Open"]),
                "h": _float_or_none(last["High"]),
                "l": _float_or_none(last["Low"]),
                "c": _float_or_none(last["Close"]),
                "v": int(last["Volume"]) if _finite(lv["volume"]) else None,
            },
            "atr14": lv["atr14"] if _finite(lv["atr14"]) else None,
            "regime_gate": None if reg is None else reg["gate"],
            "setups": [s["kind"] for s in self.fields.get("setups") or ()],
            "rs_state": None if rsd is None else rsd["state"],
        }
        if not (
            _finite(lv["atr14"], lv["adv20_shares"], lv["adv20_value"], lv["close"])
            and lv["atr14"] > 0
        ):
            return
        close = _nearest_tick(ticks.D(lv["close"]), m)
        lim = self.fields["limits"]
        self.fields["market_ref"] = {
            "last_close": ticks.price_out(close, m),
            "atr14": float(ticks.D(lv["atr14"])),
            "adv20_shares": math.floor(lv["adv20_shares"]),
            "adv20_value": float(lv["adv20_value"]),
            "tick_size": float(ticks.tick_size(close, m)),
            "day1_upper": lim["day1_upper"],
            "day1_lower": lim["day1_lower"],
            "after_market_price": None if self.kr is None else self.kr["after_market_price"],
            "price_basis": C.PRICE_BASIS_NOMINAL,
        }


def build_quant(
    ticker: str,
    *,
    as_of: datetime,
    mode: str,
    book: SwingBookInput | None,
    position: dict | None,
    track_record: str,
    executable: bool,
    fetchers: QuantFetchers | None = None,
    realtime: bool = True,
    persist_kr_bars: bool = False,
) -> QuantSnapshot:
    """The deterministic snapshot: ENTRY (``mode`` "entry") or the MANAGE facts of ``position``
    (``mode`` "manage", ``position`` = ``swing_position``). ``persist_kr_bars``: write the
    verified KR bar store through ``fetchers.kr_daily_store`` (operational runs only, P-13)."""
    f = fetchers or default_fetchers()
    market = C.market_of(ticker)
    entry_kinds = (
        tuple(book.capabilities.entry_kinds) if (executable and book is not None) else C.ENTRY_KINDS
    )
    base = blank_snapshot(
        ticker=ticker,
        as_of=as_of,
        signal_date=sessions.last_confirmed_weekday(as_of, market),
        realtime=realtime,
        executable=executable,
        entry_kinds=entry_kinds,
        long_term_holding=is_long_term_holding(book, ticker),
        track_record=track_record,
    )
    build = _Build(ticker, as_of, f, base, mode=mode, position=position,
                   persist_kr_bars=persist_kr_bars)
    try:
        build.run()
    except Exception as exc:  # an internal error is a Pre-Gate code, never a crash
        build.fields["quant_error"] = f"{type(exc).__name__}: {exc}"
    return build.snapshot()
