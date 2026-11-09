"""Library-level fake data layer for the swing P1 subprocess contract tests.

``_bootstrap_swing.py`` installs it before ``swing_main.py`` runs when the scenario spec
carries ``swing_data``. Like ``tests/alphapulse_contract/_fake_data.py`` it replaces only
third-party boundaries, so every swing dataflows module, parser, cache and the whole graph
run for real:

* ``yfinance.download`` serves ``fixtures/bars/<file>.csv`` (rows in ``[start, end)``);
* ``yfinance.Ticker`` serves ``.info`` from ``fixtures/yahoo/instruments.json``,
  ``.get_earnings_dates`` from ``fixtures/yahoo/earnings_<SYM>.json`` and an empty news list;
* ``requests.adapters.HTTPAdapter.send`` answers the Naver and OpenDART URLs from
  ``fixtures/naver`` and ``fixtures/dart`` (the trend endpoint is generated from the bars CSV,
  honouring ``bizdate`` and ``pageSize``; P2 adds the 종목토론방 list the reused sentiment
  node reads); any other URL is a 404 recorded under ``captures.network.unrouted``;
* P4B-2 adds three Naver bar endpoints, all generated from the same bars CSV so they agree
  with the Yahoo frame ("match, no correction"): the raw daily list
  (``m.stock.naver.com/front-api/stock/domestic/price/list``, rows strictly before the cursor,
  newest first), the KRX minute bars (``.../front-api/chart/domesticPriceByTime/marketInfo``)
  and the adjusted chart (``api.stock.naver.com/chart/domestic/item/005930/day``, factor 1).
  The daily list serves rows after the scenario date too (the CSV runs past every scenario's
  signal date); ``verify`` cuts them, so they never change an output;
* ``urllib.request.OpenerDirector.open`` (P2) answers the Reddit search feed and the
  StockTwits stream that the reused sentiment node opens with ``urlopen``, from
  ``fixtures/social``; any other URL is an ``HTTPError`` 404, recorded the same way.

``configure`` fills the routing state only (the in-process route tests); ``install`` does that
and installs the patches.

``yfinance.set_tz_cache_location`` is deliberately left real (§7.1 I8): the scenario
``probe_yfinance_cache`` proves where the runner moved the cache. Nothing here imports
``tradingagents``: the fakes are in place before the fork is imported.
"""

from __future__ import annotations

import base64
import email.message
import importlib
import io
import json
import re
import urllib.error
import urllib.request
import urllib.response
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pandas as pd

from tests.alphapulse_contract import _runtime as rt

BAR_FILES = {"005930.KS": "005930.KS.csv", "^KS11": "_KS11.csv", "ACME": "ACME.csv",
             "SPY": "SPY.csv"}
BAR_COLUMNS = ("Open", "High", "Low", "Close", "Adj Close", "Volume")
KR_CODE = "005930"
NAVER_HOST = "m.stock.naver.com"
NAVER_CHART_HOST = "api.stock.naver.com"
DART_HOST = "opendart.fss.or.kr"
REDDIT_HOST = "www.reddit.com"
STOCKTWITS_HOST = "api.stocktwits.com"
# The reused sentiment node asks for one combined feed, /r/wallstreetbets+stocks+investing/...
REDDIT_SEARCH_RE = re.compile(r"/r/[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*/search\.rss")
STOCKTWITS_ACME_PATH = "/api/2/streams/symbol/ACME.json"
CORP_CODE_MEMBER = "CORPCODE.xml"
SPEC_FILENAME = "swing_spec.json"
_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
_STATE: dict[str, Any] = {}


# ---------------------------------------------------------------------------- data

def read_bars(path: Path) -> pd.DataFrame:
    """A fixture CSV as the float frame ``yfinance.download(auto_adjust=False)`` returns."""
    frame = pd.read_csv(path, index_col=0, parse_dates=True, float_precision="round_trip")
    frame.index.name = "Date"
    return frame


def trend_rows(frame: pd.DataFrame, *, bizdate: date, page_size: int) -> list[dict[str, str]]:
    """Naver ``trend`` rows (newest first) for the sessions before ``bizdate``."""
    closes = [(pd.Timestamp(ts).date(), float(c))
              for ts, c in zip(frame.index, frame["Close"], strict=True)]
    rows: list[dict[str, str]] = []
    for i in range(len(closes) - 1, 0, -1):
        day, close = closes[i]
        if day >= bizdate:
            continue
        change = close - closes[i - 1][1]
        rows.append({
            "bizdate": day.strftime("%Y%m%d"),
            "closePrice": f"{int(close):,}",
            "compareToPreviousClosePrice": f"{int(change):+,}",
            "foreignerPureBuyQuant": "+12,000",
            "organPureBuyQuant": "-3,000",
            "individualPureBuyQuant": "-9,000",
        })
        if len(rows) >= page_size:
            break
    return rows


# P4B-2 Naver bar generators. They duplicate tests/swing/_kr_bars_fakes.py (list_rows_from,
# minute_bars_from, chart_rows_from) without importing tradingagents; a harness test pins parity.

def _day(ts: Any) -> date:
    return pd.Timestamp(ts).date()


def _cursor_text(day: date) -> str:
    return base64.urlsafe_b64encode(day.strftime("%Y%m%d").encode()).decode().rstrip("=")


def list_rows_payload(frame: pd.DataFrame, *, cursor: str | None, size: int) -> dict:
    """The raw daily-list page: the ``size`` newest rows strictly before ``cursor`` (``YYYYMMDD``
    text; None = from the CSV's newest row), newest first. ``basePrice`` is the previous row's
    close (the first row: its open); ``hasNext`` says older rows remain, ``cursor`` is the next
    page's cursor (the oldest returned session, base64url without padding)."""
    bound = datetime.strptime(cursor, "%Y%m%d").date() if cursor is not None else None
    rows, prev = [], None
    for ts, row in frame.iterrows():
        base = int(row["Open"]) if prev is None else int(prev)
        prev = float(row["Close"])
        day = _day(ts)
        if bound is not None and day >= bound:
            continue
        rows.append({"tradingDateKst": day.isoformat(), "basePrice": str(base),
                     "openingPrice": str(int(row["Open"])), "highPrice": str(int(row["High"])),
                     "lowPrice": str(int(row["Low"])), "closingPrice": str(int(row["Close"])),
                     "tradingVolume": str(int(row["Volume"])), "tradingValue": "1.000"})
    page = rows[-size:][::-1]
    has_next = len(rows) > len(page)
    next_cursor = (_cursor_text(datetime.strptime(page[-1]["tradingDateKst"], "%Y-%m-%d").date())
                   if page and has_next else None)
    return {"isSuccess": True,
            "result": {"hasNext": has_next, "cursor": next_cursor, "items": page}}


def minute_payload(frame: pd.DataFrame, *, start: date, end: date) -> dict:
    """KRX minute bars of the sessions in ``[start, end]``: 09:00 (O, H, L, O), then 15:30,
    15:40 and 16:10 at the close (one share each); the 09:00 bar carries the volume less 3."""
    infos = []
    for ts, row in frame.iterrows():
        day = _day(ts)
        if not start <= day <= end or float(row["Volume"]) == 0:
            continue
        o, h, lo, c = (int(row[k]) for k in ("Open", "High", "Low", "Close"))
        prints = [((9, 0), o, h, lo, o), ((15, 30), c, c, c, c), ((15, 40), c, c, c, c),
                  ((16, 10), c, c, c, c)]
        for i, ((hh, mm), bo, bh, bl, bc) in enumerate(prints):
            at = datetime.combine(day, time(hh, mm))
            infos.append({"localDateTime": at.strftime("%Y%m%d%H%M%S"), "openPrice": bo,
                          "highPrice": bh, "lowPrice": bl, "currentPrice": bc,
                          "accumulatedTradingVolume": int(row["Volume"]) - 3 if i == 0 else 1})
    return {"isSuccess": True, "result": {"priceInfos": infos, "lastClosePrice": None}}


def chart_payload(frame: pd.DataFrame, *, start: date, end: date) -> list[dict]:
    """The adjusted chart rows in ``[start, end]`` at factor 1 (float prices and volume)."""
    return [{"localDate": _day(ts).strftime("%Y%m%d"), "openPrice": float(row["Open"]),
             "highPrice": float(row["High"]), "lowPrice": float(row["Low"]),
             "closePrice": float(row["Close"]), "accumulatedTradingVolume": float(row["Volume"])}
            for ts, row in frame.iterrows() if start <= _day(ts) <= end]


def _query_date(text: str) -> date:
    return datetime.strptime(text[:8], "%Y%m%d").date()


def corp_code_zip(xml_path: Path) -> bytes:
    """The corpCode.xml download: a zip holding one XML member (fixed timestamp)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        member = zipfile.ZipInfo(CORP_CODE_MEMBER, date_time=_ZIP_TIME)
        archive.writestr(member, xml_path.read_bytes())
    return buf.getvalue()


def _fixture(rel: str) -> Path:
    return _STATE["fixtures"] / rel


def _bars_frame() -> pd.DataFrame:
    return read_bars(_fixture("bars/" + BAR_FILES["005930.KS"]))


def _json_body(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _page(query: Mapping[str, str]) -> int:
    try:
        return int(query.get("page", "1"))
    except ValueError:
        return 1


def route(url: str) -> tuple[int, bytes, str, str | None]:
    """(status, body, content type, rule name) for one GET; rule None means unrouted."""
    parts = urlsplit(url)
    query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
    path = parts.path
    if parts.hostname == NAVER_HOST:
        if path == f"/api/stock/{KR_CODE}/basic":
            body = _fixture("naver/basic_005930.json").read_bytes()
            if _STATE.get("kr_basic"):  # P3: fields replaced (a null removes the field)
                payload = json.loads(body)
                for key, value in _STATE["kr_basic"].items():
                    if value is None:
                        payload.pop(key, None)
                    else:
                        payload[key] = value
                body = _json_body(payload)
            return 200, body, "application/json", "naver basic"
        if path == f"/api/stock/{KR_CODE}/trend":
            frame = read_bars(_fixture("bars/" + BAR_FILES["005930.KS"]))
            bizdate = (datetime.strptime(query["bizdate"], "%Y%m%d").date() if "bizdate" in query
                       else pd.Timestamp(frame.index[-1]).date())
            rows = trend_rows(frame, bizdate=bizdate, page_size=int(query.get("pageSize", "20")))
            return 200, _json_body(rows), "application/json", "naver trend"
        if path == f"/api/stock/{KR_CODE}/disclosure":
            body = (_fixture("naver/disclosure_005930.json").read_bytes() if _page(query) == 1
                    else b"[]")
            return 200, body, "application/json", "naver disclosure"
        if path == f"/api/news/stock/{KR_CODE}":
            body = _fixture("naver/news_005930.json").read_bytes() if _page(query) == 1 else b"[]"
            return 200, body, "application/json", "naver news"
        if path == "/front-api/discussion/list" and query.get("itemCode") == KR_CODE:
            body = _fixture("naver/discussion_005930.json").read_bytes()
            return 200, body, "application/json", "naver discussion"
        if path == "/front-api/stock/domestic/price/list" and query.get("code") == KR_CODE:
            try:
                cursor = query.get("cursor")
                text = None
                if cursor is not None:
                    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
                    text = datetime.strptime(raw.decode("ascii"), "%Y%m%d").strftime("%Y%m%d")
                payload = list_rows_payload(_bars_frame(), cursor=text,
                                            size=int(query.get("size", "100")))
            except ValueError:  # a cursor or size Naver would refuse is an unrouted request
                payload = None
            if payload is not None:
                return 200, _json_body(payload), "application/json", "naver daily list"
        if (path == "/front-api/chart/domesticPriceByTime/marketInfo"
                and query.get("reutersCode") == KR_CODE):
            try:
                payload = minute_payload(_bars_frame(), start=_query_date(query["startDateTime"]),
                                         end=_query_date(query["endDateTime"]))
            except (KeyError, ValueError):
                payload = None
            if payload is not None:
                return 200, _json_body(payload), "application/json", "naver minute bars"
    if parts.hostname == NAVER_CHART_HOST and path == f"/chart/domestic/item/{KR_CODE}/day":
        try:
            payload = chart_payload(_bars_frame(), start=_query_date(query["startDateTime"]),
                                    end=_query_date(query["endDateTime"]))
        except (KeyError, ValueError):
            payload = None
        if payload is not None:
            return 200, _json_body(payload), "application/json", "naver adjusted chart"
    if parts.hostname == DART_HOST:
        if path == "/api/corpCode.xml":
            return 200, _STATE["corp_zip"], "application/zip", "dart corpCode"
        if path == "/api/list.json":
            kind = query.get("pblntf_ty")
            if kind == "B":
                name = _STATE.get("dart_b_list") or (
                    "list_020.json" if _STATE["dart_b_status"] == "020" else "list_B_013.json")
                return 200, _fixture("dart/" + name).read_bytes(), "application/json", "dart list B"
            if kind == "I":
                body = _fixture("dart/list_I_005930.json").read_bytes()
                return 200, body, "application/json", "dart list I"
    with rt._lock:
        rt.CAPTURES["network"]["unrouted"].append({"method": "GET", "url": _masked(url),
                                                   "stack": rt.short_stack()})
    return 404, b"swing harness: no route for this URL", "text/plain", None


def _masked(url: str) -> str:
    return re.sub(r"crtfc_key=[^&]*", "crtfc_key=***", url)


def route_urllib(url: str) -> tuple[int, bytes, str, str | None]:
    """(status, body, content type, rule name) for one urllib GET; rule None means unrouted.

    The reused sentiment node asks Reddit for the combined feed
    ``/r/wallstreetbets+stocks+investing/search.rss`` (``"+".join(DEFAULT_SUBREDDITS)``), KR
    tickers included, and StockTwits only for US symbols (KR suffixes are short-circuited).
    """
    parts = urlsplit(url)
    if parts.hostname == REDDIT_HOST and REDDIT_SEARCH_RE.fullmatch(parts.path):
        body = _fixture("social/reddit_search.rss").read_bytes()
        return 200, body, "application/atom+xml", "reddit search"
    if parts.hostname == STOCKTWITS_HOST and parts.path == STOCKTWITS_ACME_PATH:
        body = _fixture("social/stocktwits_ACME.json").read_bytes()
        return 200, body, "application/json", "stocktwits ACME"
    with rt._lock:
        rt.CAPTURES["network"]["unrouted"].append({"method": "GET", "url": _masked(url),
                                                   "stack": rt.short_stack()})
    return 404, b"swing harness: no route for this URL", "text/plain", None


# ---------------------------------------------------------------------------- yfinance

def fake_download(tickers: Any, start: Any = None, end: Any = None, *,
                  multi_level_index: bool = True, **kwargs: Any) -> pd.DataFrame:
    symbol = tickers if isinstance(tickers, str) else " ".join(tickers)
    name = BAR_FILES.get(symbol)
    if name is None:
        frame = pd.DataFrame(columns=list(BAR_COLUMNS), index=pd.DatetimeIndex([], name="Date"))
    else:
        frame = read_bars(_fixture("bars/" + name))
        if start is not None:
            frame = frame.loc[frame.index >= pd.Timestamp(start)]
        if end is not None:
            frame = frame.loc[frame.index < pd.Timestamp(end)]
    rt.record_data_call({"lib": "yfinance", "api": "download", "symbol": symbol,
                         "start": None if start is None else str(start),
                         "end": None if end is None else str(end), "rows": len(frame),
                         "auto_adjust": kwargs.get("auto_adjust")})
    if multi_level_index:
        frame = frame.copy()
        frame.columns = pd.MultiIndex.from_tuples([(c, symbol) for c in frame.columns],
                                                  names=["Price", "Ticker"])
    return frame


class FakeTicker:
    """Offline ``yfinance.Ticker``: the three attributes swing's data path reads."""

    def __init__(self, ticker: str, session: Any = None, **_kw: Any) -> None:
        self.ticker = str(ticker).upper()

    def _log(self, api: str, **extra: Any) -> None:
        rt.record_data_call({"lib": "yfinance", "api": api, "symbol": self.ticker, **extra})

    @property
    def info(self) -> dict[str, Any]:
        self._log("Ticker.info")
        return dict(_STATE["instruments"].get(self.ticker, {}))

    def get_info(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.info

    def get_earnings_dates(self, limit: int = 12, offset: int = 0) -> pd.DataFrame | None:
        self._log("Ticker.get_earnings_dates", limit=limit)
        path = _fixture(f"yahoo/earnings_{self.ticker}.json")
        if not path.exists():
            return None
        dates = json.loads(path.read_text(encoding="utf-8"))["dates"]
        index = pd.DatetimeIndex(pd.to_datetime(dates, utc=True)).tz_convert("America/New_York")
        index.name = "Earnings Date"
        nan = [float("nan")] * len(dates)
        frame = pd.DataFrame({"EPS Estimate": nan, "Reported EPS": nan, "Surprise(%)": nan},
                             index=index)
        return frame.head(limit)

    def get_news(self, count: int = 10, tab: str = "news") -> list[dict[str, Any]]:
        self._log("Ticker.get_news", count=count)
        return []

    @property
    def news(self) -> list[dict[str, Any]]:
        return self.get_news()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        rt.record_data_call({"lib": "yfinance", "api": f"Ticker.{name}", "symbol": self.ticker,
                             "unmodelled": True})
        raise AttributeError(f"swing harness: yfinance.Ticker.{name} is not modelled")


# ---------------------------------------------------------------------------- HTTP

_REASONS = {200: "OK", 404: "Not Found"}


def _send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
    import requests
    from requests.structures import CaseInsensitiveDict

    status, body, content_type, rule = route(request.url)
    rt.record_data_call({"lib": "http", "method": request.method or "GET",
                         "url": _masked(request.url), "rule": rule, "status": status})
    resp = requests.models.Response()
    resp.status_code = status
    resp._content = body
    resp._content_consumed = True
    resp.headers = CaseInsensitiveDict({"Content-Type": content_type})
    resp.url = request.url
    resp.request = request
    resp.encoding = "utf-8"
    resp.reason = _REASONS.get(status, "Harness")
    resp.connection = self
    return resp


def _open(self, fullurl, data=None, timeout=None):
    """``OpenerDirector.open``: routed URLs from fixtures, anything else an ``HTTPError`` 404."""
    url = fullurl if isinstance(fullurl, str) else fullurl.full_url
    method = "GET" if isinstance(fullurl, str) else fullurl.get_method()
    status, body, content_type, rule = route_urllib(url)
    rt.record_data_call({"lib": "urllib", "method": method, "url": _masked(url), "rule": rule,
                         "status": status})
    headers = email.message.Message()
    headers["Content-Type"] = content_type
    if status >= 400:
        raise urllib.error.HTTPError(url, status, _REASONS.get(status, "Harness"), headers,
                                     io.BytesIO(body))
    return urllib.response.addinfourl(io.BytesIO(body), headers, url, status)


# ---------------------------------------------------------------------------- bootstrap hooks

def merged_spec(spec: Mapping[str, Any], run_dir: Path) -> dict[str, Any]:
    """``spec.json`` plus the P1 scenario keys the test left in ``<run_dir>/swing_spec.json``."""
    extra_path = Path(run_dir) / SPEC_FILENAME
    extra = json.loads(extra_path.read_text(encoding="utf-8")) if extra_path.exists() else {}
    return {**dict(spec), **extra}


def configure(spec: Mapping[str, Any], fixtures: Path) -> None:
    """Fill the routing state from ``spec`` and ``fixtures``; patches nothing."""
    fixtures = Path(fixtures)
    instruments = (fixtures / "yahoo" / "instruments.json").read_text(encoding="utf-8")
    data = spec.get("swing_data") or {}
    _STATE.update(
        fixtures=fixtures,
        dart_b_status=str(data.get("dart_b_status", "013")),
        kr_basic=dict(data.get("kr_basic") or {}),
        dart_b_list=data.get("dart_b_list"),
        instruments=json.loads(instruments),
        corp_zip=corp_code_zip(fixtures / "dart" / "corpcode.xml"),
    )


def install(spec: Mapping[str, Any], fixtures: Path) -> None:
    import yfinance
    from requests.adapters import HTTPAdapter

    configure(spec, fixtures)
    yfinance.download = fake_download
    yfinance.Ticker = FakeTicker
    for dotted, attr, fake in (("yfinance.ticker", "Ticker", FakeTicker),
                               ("yfinance.multi", "download", fake_download)):
        try:
            setattr(importlib.import_module(dotted), attr, fake)
        except Exception:  # noqa: BLE001 — a submodule layout change only loses that binding
            rt.note(f"swing harness could not rebind {dotted}.{attr}")
    HTTPAdapter.send = _send
    urllib.request.OpenerDirector.open = _open


def probe_yfinance_cache(symbols: Sequence[str] = ("ACME",)) -> None:
    """Store one tz-cache entry so the sqlite file appears wherever the runner moved the cache.

    Runs after ``swing_main`` returned; a failure is noted, never raised (it would mask the
    run's own exit code).
    """
    try:
        import yfinance.cache

        cache = yfinance.cache.get_tz_cache()
        for symbol in symbols:
            cache.store(symbol, "America/New_York")
        yfinance.cache._TzDBManager.close_db()
        rt.note(f"yfinance tz cache probed at {yfinance.cache._TzDBManager.get_location()}")
    except Exception as exc:  # noqa: BLE001
        rt.note(f"yfinance tz cache probe failed: {type(exc).__name__}: {exc}")
