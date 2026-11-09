"""Naver mobile-finance sources for the swing pipeline (spec §3.1, §3.2, §3.5).

Four undocumented ``m.stock.naver.com`` JSON endpoints, each called through
``rate_limit.safe_get`` with the caller's timeout/retry budget (the swing
builder passes ``RULES.source_timeout_s`` / ``RULES.source_max_retries``), or
through the caller's ``get`` (a backtest's response memo) when one is given:

* ``basic`` — quote status (halt, tradability, after-market price, ``localTradedAt``);
* ``trend`` — investor flow rows; Naver ``closePrice`` includes after-hours
  trades and is never read as the regular close — only the cross-check base
  ``closePrice − compareToPreviousClosePrice`` (the previous official close) is used;
* ``disclosure`` — KOSCOM exchange notices, paged until the window is covered;
* ``news/stock`` — Korean news with a minute-precision ``as_of`` cutoff.

Three more endpoints verify the Yahoo daily bars of a KR stock (bar verification,
design §5.1, Appendix A):

* ``front-api/stock/domestic/price/list`` — the raw (unadjusted) daily list, newest
  first, up to ``DAILY_LIST_PAGE_SIZE`` rows a page, paged back with a ``cursor``
  (``daily_list_cursor``); every row carries the session's ``basePrice`` (the previous
  adjusted close, the corporate-action factor source). From 2026-09-14 its high, low
  and close include KRX after-hours prints (the regular session ends at 15:30, the
  extended session runs to 20:00), so they never overwrite a Yahoo value on their own;
* ``front-api/chart/domesticPriceByTime/marketInfo`` — KRX minute bars, retained for
  about ``MINUTE_RETENTION_SESSIONS`` sessions (``accumulatedTradingVolume`` is the
  bar's own volume);
* ``api.stock.naver.com/chart/domestic/item/{code}/day`` — the adjusted daily chart.

Numbers arrive as strings with thousands separators and explicit signs and
datetimes arrive naive (KST); both are normalized here. Every public fetcher
raises ``VendorOutOfScopeError`` for a non-KR ticker before any request.

The bar store is one JSON file per ticker, ``<cache>/kr_bars/<TICKER>.json``, written
atomically and read back only when its whole shape matches (anything else reads as no
store): ``{"v": 1, "list_rows": [{session, base_price, open, high, low, close, volume}],
"regular_bars": [{session, open, high, low, close, fetched_at, factor}], "events":
[{session, factor, method}], "events_through": "YYYY-MM-DD" | null}``. Dates are ISO
strings, prices are ints and factors are ``Decimal`` strings. This module owns that
schema; the swing package builds and interprets the payloads.
Never imports ``tradingagents.swing``.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .errors import VendorOutOfScopeError
from .kr_utils import is_kr_ticker, to_krx_code
from .rate_limit import safe_get
from .symbols import safe_ticker_component

NAVER_API = "https://m.stock.naver.com/api"
BASIC_URL = NAVER_API + "/stock/{code}/basic"
TREND_URL = NAVER_API + "/stock/{code}/trend"
DISCLOSURE_URL = NAVER_API + "/stock/{code}/disclosure"
NEWS_URL = NAVER_API + "/news/stock/{code}"
FRONT_API = "https://m.stock.naver.com/front-api"
DAILY_LIST_URL = FRONT_API + "/stock/domestic/price/list"
MINUTE_URL = FRONT_API + "/chart/domesticPriceByTime/marketInfo"
ADJUSTED_CHART_URL = "https://api.stock.naver.com/chart/domestic/item/{code}/day"
DAILY_LIST_PAGE_SIZE = 100  # feed fact: Naver answers 400 above it
MINUTE_RETENTION_SESSIONS = 7  # feed fact: the minute feed keeps about the last 7 sessions
KR_BARS_DIRNAME = "kr_bars"
KR_BAR_STORE_VERSION = 1
TRADE_STOP_OK = "TRADING"
TRADABLE_OK = "tradable"
STOCK_END_TYPE_STOCK = "stock"
KST = ZoneInfo("Asia/Seoul")
DEFAULT_FLOW_SESSIONS = 21
TREND_PENDING_CLOSE = "-"  # the newest trend row's close pair before Naver fills it
PAGE_SIZE = 20
NO_NEWS_TEXT = "(no Korean news in the window)"

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_COMPACT_MINUTE_RE = re.compile(r"^[0-9]{12}$")
_COMPACT_SECOND_RE = re.compile(r"^[0-9]{14}$")
_NONE_MARKERS = frozenset({"", "-", "N/A"})


def naver_int(value: Any) -> int:
    """``"-1,234,567"`` → -1234567, ``"+500"`` → 500, ``71200`` → 71200; anything else → ValueError."""
    if isinstance(value, bool):
        raise ValueError(f"not a Naver integer: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if _INT_RE.match(text):
            return int(text)
    raise ValueError(f"not a Naver integer: {value!r}")


def naver_int_or_none(value: Any) -> int | None:
    """Like ``naver_int`` but ``None``, ``""``, ``"-"`` and ``"N/A"`` mean "no value"."""
    if value is None or (isinstance(value, str) and value.strip() in _NONE_MARKERS):
        return None
    return naver_int(value)


def naver_datetime(value: Any) -> datetime:
    """``"YYYYMMDDHHMM"`` or ISO text (or a datetime) as an Asia/Seoul-aware datetime.

    Naive values are KST wall times; aware values are converted to KST. The
    process time zone is never consulted.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if _COMPACT_MINUTE_RE.match(text):
            parsed = datetime.strptime(text, "%Y%m%d%H%M")
        elif _COMPACT_SECOND_RE.match(text):
            parsed = datetime.strptime(text, "%Y%m%d%H%M%S")
        else:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
    else:
        raise ValueError(f"not a Naver datetime: {value!r}")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=KST)
    return parsed.astimezone(KST)


def naver_float(value: Any) -> float:
    """``"1,234.5"`` → 1234.5, ``7`` → 7.0; a bool, ``None``, text or a non-finite number →
    ValueError."""
    if isinstance(value, bool):
        raise ValueError(f"not a Naver number: {value!r}")
    number: float
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip().replace(",", ""))
        except ValueError:
            raise ValueError(f"not a Naver number: {value!r}") from None
    else:
        raise ValueError(f"not a Naver number: {value!r}")
    if not math.isfinite(number):
        raise ValueError(f"not a finite Naver number: {value!r}")
    return number


@dataclass(frozen=True)
class KrQuoteStatus:
    code: str
    stock_name: str | None
    stock_end_type: str | None
    trade_stop_name: str | None
    tradable_status: str | None
    after_market_price: int | None
    local_traded_at: datetime | None
    market_session_type: str | None

    @property
    def halted(self) -> bool:
        """Fail-closed: anything but TRADING + tradable (including a missing field) is halted."""
        return self.trade_stop_name != TRADE_STOP_OK or self.tradable_status != TRADABLE_OK


@dataclass(frozen=True)
class FlowRow:
    """One trend row. The close pair is ``None`` only on the newest row of a payload whose close
    pair Naver has not filled yet (``parse_trend``); such a row gives no cross-check pair."""

    bizdate: date
    foreign_net: int
    institution_net: int
    individual_net: int
    close_price: int | None
    compare_to_prev_close: int | None


@dataclass(frozen=True)
class Notice:
    datetime_kst: datetime
    title: str


@dataclass(frozen=True)
class NoticeList:
    notices: tuple[Notice, ...]
    complete: bool
    pages_fetched: int


@dataclass(frozen=True)
class NewsItem:
    datetime_kst: datetime
    title: str
    office: str
    body: str


@dataclass(frozen=True)
class NewsPages:
    items: tuple[NewsItem, ...]
    pages_fetched: int
    # the pages reached the window start (an empty page, or an item older than ``start``)
    complete: bool = True


@dataclass(frozen=True)
class DailyListRow:
    """One raw daily row. A halted row has ``open == high == low == 0`` and ``volume == 0``."""
    session: date
    base_price: int
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class DailyListPage:
    rows: tuple[DailyListRow, ...]  # ascending by session
    has_next: bool


@dataclass(frozen=True)
class MinuteBar:
    at: datetime  # KST-aware
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class ChartRow:
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class KrDailyBundle:
    """What one ``kr_daily`` call hands the verifier.

    ``list_rows`` are the fetched pages only (ascending, one per session, the newest page
    wins); the stored rows stay in ``stored``. ``list_complete``: the fetched and stored rows
    together reach the requested ``since``, or the pages reached the listing start.
    ``minute_bars`` is ``None`` when the minute request failed and ``()`` when no range was
    asked or the window held no bars; ``chart_rows`` is ``None`` when the chart request failed;
    ``stored`` is the store payload as loaded (``v`` included) or ``None``.
    """
    list_rows: tuple[DailyListRow, ...]
    list_complete: bool
    minute_bars: tuple[MinuteBar, ...] | None
    chart_rows: tuple[ChartRow, ...] | None
    stored: dict | None


def _text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _require_list(payload: Any, what: str) -> Sequence[Any]:
    if not isinstance(payload, list):
        raise ValueError(f"Naver {what} payload is not a list: {type(payload).__name__}")
    return payload


def _code_for(ticker: str, source: str) -> str:
    if not is_kr_ticker(ticker):
        raise VendorOutOfScopeError(ticker, detail=f"Naver {source} serves Korean tickers only")
    return to_krx_code(ticker)


def parse_basic(code: str, payload: Mapping[str, Any]) -> KrQuoteStatus:
    if not isinstance(payload, Mapping):
        raise ValueError("Naver basic payload is not an object")
    trade_stop = payload.get("tradeStopType")
    over_market = payload.get("overMarketPriceInfo")
    traded_at = _text_or_none(payload.get("localTradedAt"))
    trade_stop_name = None
    if isinstance(trade_stop, Mapping):
        trade_stop_name = _text_or_none(trade_stop.get("name"))
    after_market_price = None
    if isinstance(over_market, Mapping):
        after_market_price = naver_int_or_none(over_market.get("overPrice"))
    return KrQuoteStatus(
        code=code,
        stock_name=_text_or_none(payload.get("stockName")),
        stock_end_type=_text_or_none(payload.get("stockEndType")),
        trade_stop_name=trade_stop_name,
        tradable_status=_text_or_none(payload.get("tradableStatus")),
        after_market_price=after_market_price,
        local_traded_at=None if traded_at is None else naver_datetime(traded_at),
        market_session_type=_text_or_none(payload.get("marketSessionType")),
    )


def _pending_close(value: Any) -> bool:
    return isinstance(value, str) and value.strip() == TREND_PENDING_CLOSE


def parse_trend(payload: Sequence[Mapping[str, Any]], as_of: datetime) -> list[FlowRow]:
    """Flow rows dated on or before ``as_of``'s KST date, ascending, one per date.

    Naver publishes a session's flows before its close pair: on the signal night (seen at
    22:3x KST, 2026-11-09) the newest row has its flows and ``"-"`` in both ``closePrice`` and
    ``compareToPreviousClosePrice``. That row keeps its flows with a ``None`` close pair. The
    placeholder on any older row, in only one of the two fields, or any other blank marker is
    a broken payload (``ValueError``), and the flows are always read strictly.
    """
    cutoff = as_of.astimezone(KST).date()
    kept: list[tuple[date, Mapping[str, Any]]] = []
    for item in _require_list(payload, "trend"):
        bizdate = datetime.strptime(str(item["bizdate"]).strip(), "%Y%m%d").date()
        if bizdate <= cutoff:
            kept.append((bizdate, item))
    newest = max((d for d, _ in kept), default=None)
    by_date: dict[date, FlowRow] = {}
    for bizdate, item in kept:
        close, compare = item["closePrice"], item["compareToPreviousClosePrice"]
        if bizdate == newest and _pending_close(close) and _pending_close(compare):
            close_price = compare_to_prev_close = None
        else:
            close_price, compare_to_prev_close = naver_int(close), naver_int(compare)
        by_date[bizdate] = FlowRow(
            bizdate=bizdate,
            foreign_net=naver_int(item["foreignerPureBuyQuant"]),
            institution_net=naver_int(item["organPureBuyQuant"]),
            individual_net=naver_int(item["individualPureBuyQuant"]),
            close_price=close_price,
            compare_to_prev_close=compare_to_prev_close,
        )
    return [by_date[d] for d in sorted(by_date)]


def parse_notices(payload: Sequence[Mapping[str, Any]]) -> list[Notice]:
    return [Notice(datetime_kst=naver_datetime(item["datetime"]),
                   title=str(item.get("title") or "").strip())
            for item in _require_list(payload, "disclosure")]


def parse_news(payload: Sequence[Mapping[str, Any]]) -> list[NewsItem]:
    """Flatten the ``[{total, items: [...]}, ...]`` clusters into news items."""
    items: list[NewsItem] = []
    for cluster in _require_list(payload, "news"):
        if not isinstance(cluster, Mapping):
            continue
        for art in cluster.get("items") or []:
            title = str(art.get("titleFull") or art.get("title") or "").replace("\n", " ").strip()
            if not title:
                continue
            items.append(NewsItem(
                datetime_kst=naver_datetime(art["datetime"]),
                title=title,
                office=str(art.get("officeName") or "").strip(),
                body=str(art.get("body") or "").replace("\n", " ").strip(),
            ))
    return items


def get_kr_quote_status(ticker: str, as_of: datetime, *, timeout: float, max_retries: int,
                        get: Callable[..., Any] | None = None) -> KrQuoteStatus:
    """Naver ``basic`` for a KR ticker. Time-dependent fields are realtime-only; the caller decides."""
    code = _code_for(ticker, "basic")
    resp = (get or safe_get)(BASIC_URL.format(code=code), params=None, timeout=timeout,
                             max_retries=max_retries)
    return parse_basic(code, resp.json())


def get_kr_investor_flow(ticker: str, as_of: datetime, *, sessions: int = DEFAULT_FLOW_SESSIONS,
                         timeout: float, max_retries: int,
                         get: Callable[..., Any] | None = None) -> list[FlowRow]:
    """Investor flow rows up to ``as_of`` (Naver returns rows strictly before ``bizdate``)."""
    code = _code_for(ticker, "trend")
    bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
    resp = (get or safe_get)(TREND_URL.format(code=code),
                             params={"pageSize": sessions, "bizdate": bizdate.strftime("%Y%m%d")},
                             timeout=timeout, max_retries=max_retries)
    return parse_trend(resp.json(), as_of)


def get_kr_exchange_notices(ticker: str, as_of: datetime, *, window_days: int, max_pages: int,
                            timeout: float, max_retries: int,
                            get: Callable[..., Any] | None = None) -> NoticeList:
    """KOSCOM notices in ``[as_of − window_days, as_of]``, newest first, with window coverage."""
    code = _code_for(ticker, "disclosure")
    start = as_of - timedelta(days=window_days)
    kept: list[Notice] = []
    complete = False
    pages = 0
    for page in range(1, max_pages + 1):
        resp = (get or safe_get)(DISCLOSURE_URL.format(code=code),
                                 params={"page": page, "pageSize": PAGE_SIZE},
                                 timeout=timeout, max_retries=max_retries)
        pages = page
        items = parse_notices(resp.json())
        kept.extend(n for n in items if start <= n.datetime_kst <= as_of)
        if len(items) < PAGE_SIZE or min(n.datetime_kst for n in items) < start:
            complete = True
            break
    kept.sort(key=lambda n: n.datetime_kst, reverse=True)
    return NoticeList(notices=tuple(kept), complete=complete, pages_fetched=pages)


def fetch_kr_news(ticker: str, start: datetime, as_of: datetime, *, max_pages: int,
                  timeout: float, max_retries: int,
                  get: Callable[..., Any] | None = None) -> NewsPages:
    """Korean news with ``start ≤ datetime ≤ as_of`` (minute precision), newest first."""
    code = _code_for(ticker, "news")
    kept: list[NewsItem] = []
    pages = 0
    complete = False
    for page in range(1, max_pages + 1):
        resp = (get or safe_get)(NEWS_URL.format(code=code),
                                 params={"pageSize": PAGE_SIZE, "page": page},
                                 timeout=timeout, max_retries=max_retries)
        pages = page
        items = parse_news(resp.json())
        if not items:
            complete = True
            break
        kept.extend(i for i in items if start <= i.datetime_kst <= as_of)
        if min(i.datetime_kst for i in items) < start:
            complete = True
            break
    kept.sort(key=lambda i: i.datetime_kst, reverse=True)
    return NewsPages(items=tuple(kept), pages_fetched=pages, complete=complete)


def render_kr_news(pages: NewsPages) -> str:
    if not pages.items:
        return NO_NEWS_TEXT
    return "\n".join(
        f"- {i.datetime_kst:%Y-%m-%d %H:%M} KST | {i.office} | {i.title} — {i.body[:200]}"
        for i in pages.items
    )


# --- bar verification feeds (design §5.1, Appendix A) ---------------------------------------


def daily_list_cursor(day: date) -> str:
    """The list's ``cursor``: the unpadded url-safe base64 of ``YYYYMMDD`` (rows before ``day``)."""
    return base64.urlsafe_b64encode(day.strftime("%Y%m%d").encode()).decode().rstrip("=")


def _require_envelope(payload: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError(f"Naver {what} payload is not an object")
    if payload.get("isSuccess") is not True:
        raise ValueError(f"Naver {what} answered isSuccess={payload.get('isSuccess')!r}")
    result = payload.get("result")
    if not isinstance(result, Mapping):
        raise ValueError(f"Naver {what} payload has no result object")
    return result


def parse_daily_list(payload: Any) -> DailyListPage:
    """One list page as ascending rows. An empty ``items`` list is a failure (an unknown code
    answers 200 with no items); all-zero rows (the listing eve) are dropped; the first row
    of a session wins."""
    result = _require_envelope(payload, "daily list")
    items = result.get("items")
    has_next = result.get("hasNext")
    if not isinstance(items, list) or not items:
        raise ValueError("Naver daily list has no items")
    if not isinstance(has_next, bool):
        raise ValueError("Naver daily list has no hasNext flag")
    by_session: dict[date, DailyListRow] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("Naver daily list item is not an object")
        try:
            session = datetime.strptime(str(item["tradingDateKst"]).strip(), "%Y-%m-%d").date()
            row = DailyListRow(
                session=session,
                base_price=naver_int(item["basePrice"]),
                open=naver_int(item["openingPrice"]),
                high=naver_int(item["highPrice"]),
                low=naver_int(item["lowPrice"]),
                close=naver_int(item["closingPrice"]),
                volume=naver_int(item["tradingVolume"]),
            )
        except KeyError as exc:
            raise ValueError(f"Naver daily list item lacks {exc}") from None
        if not any((row.base_price, row.open, row.high, row.low, row.close, row.volume)):
            continue
        by_session.setdefault(session, row)
    return DailyListPage(rows=tuple(by_session[d] for d in sorted(by_session)),
                         has_next=has_next)


def parse_minute_bars(payload: Any) -> list[MinuteBar]:
    """KRX minute bars ascending. An empty ``priceInfos`` is no bars, not an error."""
    result = _require_envelope(payload, "minute")
    infos = result.get("priceInfos")
    if not isinstance(infos, list):
        raise ValueError("Naver minute payload has no priceInfos list")
    bars: list[MinuteBar] = []
    for item in infos:
        if not isinstance(item, Mapping):
            raise ValueError("Naver minute bar is not an object")
        try:
            at = datetime.strptime(str(item["localDateTime"]).strip(),
                                   "%Y%m%d%H%M%S").replace(tzinfo=KST)
            bars.append(MinuteBar(
                at=at,
                open=naver_int(item["openPrice"]),
                high=naver_int(item["highPrice"]),
                low=naver_int(item["lowPrice"]),
                close=naver_int(item["currentPrice"]),
                volume=naver_int(item["accumulatedTradingVolume"]),
            ))
        except KeyError as exc:
            raise ValueError(f"Naver minute bar lacks {exc}") from None
    bars.sort(key=lambda b: b.at)
    return bars


def parse_adjusted_chart(payload: Any) -> list[ChartRow]:
    """The adjusted chart rows ascending (a list, or an object with ``priceInfos``); empty fails."""
    items = payload.get("priceInfos") if isinstance(payload, Mapping) else payload
    if not isinstance(items, list) or not items:
        raise ValueError("Naver adjusted chart has no rows")
    rows: list[ChartRow] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("Naver adjusted chart row is not an object")
        try:
            rows.append(ChartRow(
                session=datetime.strptime(str(item["localDate"]).strip(), "%Y%m%d").date(),
                open=naver_float(item["openPrice"]),
                high=naver_float(item["highPrice"]),
                low=naver_float(item["lowPrice"]),
                close=naver_float(item["closePrice"]),
                volume=naver_float(item["accumulatedTradingVolume"]),
            ))
        except KeyError as exc:
            raise ValueError(f"Naver adjusted chart row lacks {exc}") from None
    rows.sort(key=lambda r: r.session)
    return rows


def get_kr_daily_list(ticker: str, *, before: date | None = None, timeout: float,
                      max_retries: int, get: Callable[..., Any] | None = None) -> DailyListPage:
    """One page of the raw daily list: the newest rows, or the rows before ``before``."""
    code = _code_for(ticker, "daily list")
    params: dict[str, Any] = {"code": code, "size": DAILY_LIST_PAGE_SIZE}
    if before is not None:
        params["cursor"] = daily_list_cursor(before)
    resp = (get or safe_get)(DAILY_LIST_URL, params=params, timeout=timeout,
                             max_retries=max_retries)
    return parse_daily_list(resp.json())


def get_kr_minute_bars(ticker: str, *, start: date, end: date, timeout: float, max_retries: int,
                       get: Callable[..., Any] | None = None) -> list[MinuteBar]:
    """KRX minute bars from the start of ``start`` to the end of ``end`` (KST)."""
    code = _code_for(ticker, "minute bars")
    params = {"chartInfoType": "item", "reutersCode": code, "timeFrame": "minute",
              "startDateTime": f"{start:%Y%m%d}000000", "endDateTime": f"{end:%Y%m%d}235959",
              "exchangeType": "KRX"}
    resp = (get or safe_get)(MINUTE_URL, params=params, timeout=timeout, max_retries=max_retries)
    return parse_minute_bars(resp.json())


def get_kr_adjusted_chart(ticker: str, *, start: date, end: date, timeout: float,
                          max_retries: int,
                          get: Callable[..., Any] | None = None) -> list[ChartRow]:
    """The adjusted daily chart rows between ``start`` and ``end`` (KST dates)."""
    code = _code_for(ticker, "adjusted chart")
    params = {"startDateTime": f"{start:%Y%m%d}0000", "endDateTime": f"{end:%Y%m%d}2359"}
    resp = (get or safe_get)(ADJUSTED_CHART_URL.format(code=code), params=params,
                             timeout=timeout, max_retries=max_retries)
    return parse_adjusted_chart(resp.json())


# --- the bar store ----------------------------------------------------------------------------

_STORE_KEYS = frozenset({"v", "list_rows", "regular_bars", "events", "events_through"})
_LIST_ROW_INT_KEYS = ("base_price", "open", "high", "low", "close", "volume")
_BAR_INT_KEYS = ("open", "high", "low", "close")
_EVENT_METHODS = frozenset({"exact", "chart_stable"})


def kr_bar_store_path(cache_dir: Path, ticker: str) -> Path:
    return Path(cache_dir) / KR_BARS_DIRNAME / f"{safe_ticker_component(ticker)}.json"


def _store_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _store_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _store_factor(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return Decimal(value).is_finite()
    except ArithmeticError:
        return False


def _store_aware_datetime(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _rows(payload: Mapping[str, Any], key: str) -> list[Mapping[str, Any]] | None:
    rows = payload.get(key)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return None
    return rows


def _store_shape_ok(payload: Any) -> bool:
    if not isinstance(payload, dict) or set(payload) != _STORE_KEYS:
        return False
    if not _store_int(payload["v"]) or payload["v"] != KR_BAR_STORE_VERSION:
        return False
    through = payload["events_through"]
    if through is not None and not _store_date(through):
        return False
    list_rows = _rows(payload, "list_rows")
    bars = _rows(payload, "regular_bars")
    events = _rows(payload, "events")
    if list_rows is None or bars is None or events is None:
        return False
    for row in list_rows:
        if set(row) != {"session", *_LIST_ROW_INT_KEYS} or not _store_date(row["session"]):
            return False
        if not all(_store_int(row[k]) for k in _LIST_ROW_INT_KEYS):
            return False
    for bar in bars:
        if set(bar) != {"session", *_BAR_INT_KEYS, "fetched_at", "factor"}:
            return False
        if not _store_date(bar["session"]) or not all(_store_int(bar[k]) for k in _BAR_INT_KEYS):
            return False
        if not _store_aware_datetime(bar["fetched_at"]) or not _store_factor(bar["factor"]):
            return False
    for event in events:
        if set(event) != {"session", "factor", "method"}:
            return False
        if not _store_date(event["session"]) or not _store_factor(event["factor"]):
            return False
        if event["method"] not in _EVENT_METHODS:
            return False
    return True


def load_kr_bar_store(cache_dir: Path, ticker: str) -> dict | None:
    """The stored payload, or ``None`` when the file is missing, unreadable, not JSON, or not
    exactly the schema above (a wrong version included). Never raises."""
    try:
        text = kr_bar_store_path(cache_dir, ticker).read_text(encoding="utf-8")
        payload = json.loads(text)
        return payload if _store_shape_ok(payload) else None
    except Exception:  # noqa: BLE001 - a store that cannot be read is no store
        return None


def save_kr_bar_store(cache_dir: Path, ticker: str, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` (stamped with ``v``) atomically; the caller records an error."""
    path = kr_bar_store_path(cache_dir, ticker)
    text = json.dumps({**payload, "v": KR_BAR_STORE_VERSION}, sort_keys=True, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
