"""In-memory QuantFetchers fakes and Naver/DART payload builders (shared by P1-14…P1-23 tests).

Every fake honours ``as_of`` the way the real source does (bars are served in full and truncated by
``confirmed_frame``; the trend payload stops before ``as_of + 1 day``), so the same fakes serve
realtime, historical and settle tests.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.dataflows.errors import NoMarketDataError, VendorOutOfScopeError
from tradingagents.dataflows.swing_bars import SwingBars
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.dataflows.swing_naver import (
    NewsPages,
    NoticeList,
    parse_basic,
    parse_news,
    parse_trend,
)
from tradingagents.dataflows.swing_yahoo import EarningsRow, classify_timing
from tradingagents.swing import contract as C
from tradingagents.swing.quant.builder import QuantFetchers

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
KR_TICKER = "005930.KS"
US_TICKER = "ACME"
KR_INDEX = "^KS11"
US_INDEX = "SPY"
KR_I_FILINGS = (
    ("20260705", "연결재무제표기준영업(잠정)실적(공정공시)", ""),
    ("20260410", "연결재무제표기준영업(잠정)실적(공정공시)", ""),
)
KR_NEWS_ITEMS = (("202609171530", "삼성전자, 신규 라인 가동"),)


def kr_basic_payload(
    *,
    name: str = "삼성전자",
    end_type: str = "stock",
    stop: str = "TRADING",
    tradable: str = "tradable",
    over_price: str | None = "71,400",
    traded_at: str = "2026-09-17T20:00:00+09:00",
) -> dict:
    """The fields of ``m.stock.naver.com/api/stock/{code}/basic`` that ``parse_basic`` reads."""
    return {
        "stockEndType": end_type,
        "itemCode": "005930",
        "stockName": name,
        "closePrice": "71,200",
        "localTradedAt": traded_at,
        "tradeStopType": {"code": "1", "text": "운영.Trading", "name": stop},
        "tradableStatus": tradable,
        "marketSessionType": "afterMarket",
        "overMarketPriceInfo": {"tradingSessionType": "AFTER_MARKET", "overPrice": over_price},
    }


def kr_trend_payload(
    frame: pd.DataFrame, *, bizdate: date, page_size: int = 21, include_d: bool = True
) -> list[dict]:
    """Naver trend rows, newest first, for the sessions before ``bizdate``.

    ``include_d=False`` drops the newest row (the signal-day row is not published yet).
    """
    closes = [(ts.date(), int(c)) for ts, c in frame["Close"].items() if ts.date() < bizdate]
    rows = []
    for i in range(len(closes) - 1, -1, -1):
        d, c = closes[i]
        diff = c - closes[i - 1][1] if i > 0 else 0
        rows.append(
            {
                "itemCode": "005930",
                "bizdate": d.strftime("%Y%m%d"),
                "foreignerPureBuyQuant": "+12,000",
                "organPureBuyQuant": "-3,000",
                "individualPureBuyQuant": "-9,000",
                "closePrice": f"{c:,}",
                "compareToPreviousClosePrice": f"{diff:+,}",
            }
        )
    if not include_d:
        rows = rows[1:]
    return rows[:page_size]


def kr_disclosure_payload(items: Sequence[tuple[str, str]]) -> list[dict]:
    """KOSCOM notice rows: (ISO datetime, title)."""
    return [{"datetime": when, "title": title} for when, title in items]


def kr_news_payload(items: Sequence[tuple[str, str]]) -> list[dict]:
    """One Naver news cluster: (YYYYMMDDHHMM, title)."""
    return [
        {
            "total": len(items),
            "items": [
                {
                    "datetime": when,
                    "title": title,
                    "titleFull": title,
                    "officeName": "연합뉴스",
                    "body": f"{title} 본문",
                }
                for when, title in items
            ],
        }
    ]


def dart_list_payload(
    filings: Sequence[tuple[str, str, str]],
    *,
    status: str = "000",
    page_no: int = 1,
    total_page: int = 1,
) -> dict:
    """An OpenDART ``list.json`` page: (rcept_dt, report_nm, rm)."""
    rows = [
        {
            "corp_code": "00999901",
            "corp_name": "삼성전자",
            "stock_code": "005930",
            "corp_cls": "Y",
            "report_nm": nm,
            "rcept_no": f"{dt}80{i:04d}",
            "flr_nm": "삼성전자",
            "rcept_dt": dt,
            "rm": rm,
        }
        for i, (dt, nm, rm) in enumerate(filings)
    ]
    return {
        "status": status,
        "message": "정상",
        "page_no": page_no,
        "page_count": 100,
        "total_count": len(rows),
        "total_page": total_page,
        "list": rows,
    }


@dataclass
class FetchLog:
    calls: list[tuple[str, tuple, dict]] = field(default_factory=list)

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


def _recorded(log: FetchLog | None, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if log is not None:
            log.calls.append((name, args, kwargs))
        return fn(*args, **kwargs)

    return wrapper


def bars_from(frames: dict[str, pd.DataFrame]) -> Callable[..., SwingBars]:
    def bars(symbol: str, *, as_of: datetime, market: str) -> SwingBars:
        if symbol not in frames:
            raise NoMarketDataError(symbol, detail="fake: unknown symbol")
        return SwingBars(
            symbol=symbol, frame=frames[symbol].copy(), fetched_at=as_of, from_cache=False
        )

    return bars


def _out_of_scope(*args: Any, **kwargs: Any) -> Any:
    raise VendorOutOfScopeError(str(args[0]) if args else "?")


def _build(
    log: FetchLog | None, base: dict[str, Callable[..., Any]], overrides: dict[str, Any]
) -> QuantFetchers:
    merged = {**base, **overrides}
    monotonic = merged.pop("monotonic", None)
    wrapped = {name: _recorded(log, name, fn) for name, fn in merged.items()}
    if monotonic is not None:
        wrapped["monotonic"] = monotonic
    return QuantFetchers(**wrapped)


def kr_breakout_fetchers(log: FetchLog | None = None, **overrides: Any) -> QuantFetchers:
    """005930.KS breakout night (2026-09-17): every KR source OK; bars run through 2026-09-25."""
    stock, index = kr_breakout_frame(with_future=True), kr_index_frame(with_future=True)

    def kr_flow(ticker: str, as_of: datetime) -> list:
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(kr_trend_payload(stock, bizdate=bizdate), as_of)

    news = NewsPages(items=tuple(parse_news(kr_news_payload(KR_NEWS_ITEMS))), pages_fetched=1)
    i_list = DartList(
        status="OK",
        filings=tuple(parse_list(dart_list_payload(KR_I_FILINGS))),
        detail="",
        pages_fetched=1,
    )
    base = {
        "bars": bars_from({KR_TICKER: stock, KR_INDEX: index}),
        "kr_quote": lambda ticker, as_of: parse_basic("005930", kr_basic_payload()),
        "kr_flow": kr_flow,
        "kr_notices": lambda ticker, as_of: NoticeList(notices=(), complete=True, pages_fetched=1),
        "kr_news": lambda ticker, start, as_of: news,
        "dart_disclosures": lambda ticker, as_of: DartList(
            status="OK", filings=(), detail="", pages_fetched=1
        ),
        "dart_filings": lambda ticker, as_of: i_list,
        "us_earnings": _out_of_scope,
        "us_news": lambda ticker, start, end: "(no news)",
        "identity": lambda ticker: {"company_name": "삼성전자"},
        "benchmark": lambda ticker: KR_INDEX,
    }
    return _build(log, base, overrides)


def us_earnings_rows(as_of: datetime) -> list[EarningsRow]:
    rows = []
    for when in (
        datetime(2026, 7, 29, 16, 30, tzinfo=ET),
        datetime(2026, 10, 29, 16, 30, tzinfo=ET),
    ):
        rows.append(EarningsRow(when=when, timing=classify_timing(when), is_past=when < as_of))
    return rows


def us_breakout_fetchers(log: FetchLog | None = None, **overrides: Any) -> QuantFetchers:
    """ACME breakout (signal 2026-09-16); the partial 2026-09-17 bar is served and dropped."""
    base = {
        "bars": bars_from(
            {
                US_TICKER: us_breakout_frame(partial_today=True),
                US_INDEX: us_index_frame(partial_today=True),
            }
        ),
        "kr_quote": _out_of_scope,
        "kr_flow": _out_of_scope,
        "kr_notices": _out_of_scope,
        "kr_news": _out_of_scope,
        "dart_disclosures": _out_of_scope,
        "dart_filings": _out_of_scope,
        "us_earnings": lambda ticker, as_of: us_earnings_rows(as_of),
        "us_news": lambda ticker, start, end: "(no news)",
        "identity": lambda ticker: {
            "company_name": "Acme Corp",
            "quote_type": "EQUITY",
            "currency": "USD",
        },
        "benchmark": lambda ticker: US_INDEX,
    }
    return _build(log, base, overrides)


# --- P2: one fetcher set for both P1 nights (the runner tests run KR and US tickers) ---

OFFLINE_TICKER_SOURCES = ("kr_quote", "kr_flow", "kr_notices", "kr_news", "dart_disclosures",
                          "dart_filings", "us_earnings", "us_news", "identity", "benchmark")


def _by_market(kr_source: Callable[..., Any], us_source: Callable[..., Any]) -> Callable[..., Any]:
    def source(ticker: str, *args: Any, **kwargs: Any) -> Any:
        chosen = kr_source if C.market_of(ticker) == C.MARKET_KR else us_source
        return chosen(ticker, *args, **kwargs)

    return source


def offline_fetchers(log: FetchLog | None = None, **overrides: Any) -> QuantFetchers:
    """Both P1 nights in one fetcher set: the runner tests run KR and US tickers through one patch.

    Bars exist for the four fixture symbols only (any other symbol is ``NoMarketDataError``, a
    Pre-Gate ``DATA_UNAVAILABLE`` exit with no LLM call); every name in
    ``OFFLINE_TICKER_SOURCES`` answers with the KR or the US breakout fake by
    ``C.market_of(ticker)`` (its first positional argument), so ``kr_*`` on a US ticker and
    ``us_earnings`` on a KR ticker stay out of scope. ``monotonic`` keeps the ``QuantFetchers``
    default unless an override passes one.
    """
    kr, us = kr_breakout_fetchers(), us_breakout_fetchers()
    base: dict[str, Callable[..., Any]] = {
        "bars": bars_from({
            KR_TICKER: kr_breakout_frame(with_future=True),
            KR_INDEX: kr_index_frame(with_future=True),
            US_TICKER: us_breakout_frame(partial_today=True),
            US_INDEX: us_index_frame(partial_today=True),
        }),
    }
    for name in OFFLINE_TICKER_SOURCES:
        base[name] = _by_market(getattr(kr, name), getattr(us, name))
    return _build(log, base, overrides)
