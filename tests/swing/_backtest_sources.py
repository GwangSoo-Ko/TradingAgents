"""Scripted HTTP sources for the backtest source-memo tests (rulings R-48, R-49, R-68, R-79).

``NaverRouter`` replaces ``swing_naver.safe_get``: it answers the four Naver endpoints of
``005930`` from in-memory data (the basic payload, trend rows cut from a bar frame at
``bizdate``, and newest-first notice and news lists paged by ``page`` / ``pageSize``) and the
three P4B-2 bar endpoints (the daily list paged by ``size`` / ``cursor``, the KRX minute bars and
the adjusted chart, kinds ``list`` / ``minute`` / ``chart``, served from ``bars_frame`` through
``_kr_bars_fakes.kr_bars_body``), records every call, can fail chosen calls with
``requests.ConnectionError`` and can answer chosen calls with a scripted body (``bodies``). Any
other URL or code is an ``AssertionError``.

``DartRouter`` replaces ``swing_dart.safe_get``: it answers ``corpCode.xml`` (a zip mapping
``005930`` to ``00126380``) and ``list.json`` per ``pblntf_ty`` over scripted filings, honouring
``bgn_de``, ``end_de``, ``page_no`` and ``page_count`` (newest first by ``(rcept_dt,
rcept_no)``, ``total_page`` from the filtered count; each filing keeps one ``rcept_no``
whatever the window), and can answer chosen calls with an OpenDART status or an exception.
"""

from __future__ import annotations

import copy
import io
import math
import zipfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

import pandas as pd
import requests

from tests.swing._fakes import (
    kr_basic_payload,
    kr_disclosure_payload,
    kr_news_payload,
    kr_trend_payload,
)
from tests.swing._kr_bars_fakes import kr_bars_body
from tests.swing._synthetic import kr_breakout_frame
from tradingagents.dataflows.swing_dart import CORP_CODE_URL, DART_API, LIST_PATH
from tradingagents.dataflows.swing_naver import (
    ADJUSTED_CHART_URL,
    BASIC_URL,
    DAILY_LIST_URL,
    DISCLOSURE_URL,
    MINUTE_URL,
    NEWS_URL,
    TREND_URL,
)

KR_CODE = "005930"
ROUTER_KINDS = {
    BASIC_URL.format(code=KR_CODE): "basic",
    TREND_URL.format(code=KR_CODE): "trend",
    DISCLOSURE_URL.format(code=KR_CODE): "disclosure",
    NEWS_URL.format(code=KR_CODE): "news",
    DAILY_LIST_URL: "list",
    MINUTE_URL: "minute",
    ADJUSTED_CHART_URL.format(code=KR_CODE): "chart",
}
KR_BARS_KINDS = frozenset({"list", "minute", "chart"})


class RouterResponse:
    """What ``safe_get`` returns: ``.json()`` is a fresh copy of the scripted body."""

    def __init__(self, body: Any) -> None:
        self._body = body
        self.status_code = 200

    def json(self) -> Any:
        return copy.deepcopy(self._body)


def _spread(first: datetime, last: datetime, n: int) -> list[datetime]:
    """``n`` instants from ``last`` back to ``first`` (newest first), whole minutes."""
    if n == 1:
        return [last]
    step = (last - first) / (n - 1)
    return [(last - step * i).replace(second=0, microsecond=0) for i in range(n)]


def router_notices(n: int = 45) -> list[tuple[str, str]]:
    """``n`` neutral KOSCOM notices (class OTHER), 2026-07-20 … 2026-09-18, newest first."""
    stamps = _spread(datetime(2026, 7, 20, 9, 0), datetime(2026, 9, 18, 17, 0), n)
    return [(s.isoformat(), f"삼성전자(주) 기업설명회(IR) 개최(안내공시) {i + 1}")
            for i, s in enumerate(stamps)]


def router_news(n: int = 30) -> list[tuple[str, str]]:
    """``n`` news items 2026-09-08 … 2026-09-18 (``YYYYMMDDHHMM``), newest first."""
    stamps = _spread(datetime(2026, 9, 8, 8, 0), datetime(2026, 9, 18, 18, 0), n)
    return [(s.strftime("%Y%m%d%H%M"), f"삼성전자 단신 {i + 1}") for i, s in enumerate(stamps)]


def _page(items: Sequence[Any], params: Mapping[str, Any]) -> Sequence[Any]:
    page, size = int(params["page"]), int(params["pageSize"])
    return items[(page - 1) * size: page * size]


class NaverRouter:
    """``swing_naver.safe_get`` over scripted data; ``fail`` holds ``(kind, call number)`` pairs
    (1-based per kind) that raise ``requests.ConnectionError``, ``bodies`` maps such pairs to a
    body served instead of the data (an empty page, an error object). The ``list``, ``minute``
    and ``chart`` kinds answer from ``bars_frame`` (default
    ``kr_breakout_frame(with_future=True)``)."""

    def __init__(
        self,
        *,
        basic: Mapping[str, Any] | None = None,
        trend_frame: pd.DataFrame | None = None,
        notices: Sequence[tuple[str, str]] | None = None,
        news: Sequence[tuple[str, str]] | None = None,
        fail: Iterable[tuple[str, int]] = (),
        bodies: Mapping[tuple[str, int], Any] | None = None,
        bars_frame: pd.DataFrame | None = None,
    ) -> None:
        self.basic = dict(basic) if basic is not None else kr_basic_payload()
        self.trend_frame = (trend_frame if trend_frame is not None
                            else kr_breakout_frame(with_future=True))
        self.bars_frame = (bars_frame if bars_frame is not None
                           else kr_breakout_frame(with_future=True))
        self.notices = list(notices) if notices is not None else router_notices()
        self.news = list(news) if news is not None else router_news()
        self.fail = set(fail)
        self.bodies = dict(bodies or {})
        self.calls: list[tuple[str, dict]] = []
        self.counts: Counter = Counter()

    def __call__(self, url: str, *, params: Mapping[str, Any] | None = None, timeout: float,
                 max_retries: int) -> RouterResponse:
        params = dict(params or {})
        self.calls.append((url, params))
        if url not in ROUTER_KINDS:
            raise AssertionError(f"NaverRouter: unexpected URL {url!r}")
        kind = ROUTER_KINDS[url]
        self.counts[kind] += 1
        if (kind, self.counts[kind]) in self.fail:
            raise requests.ConnectionError(f"NaverRouter: {kind} call {self.counts[kind]} fails")
        if (kind, self.counts[kind]) in self.bodies:
            return RouterResponse(self.bodies[(kind, self.counts[kind])])
        if kind in KR_BARS_KINDS:
            code = params.get("reutersCode" if kind == "minute" else "code", KR_CODE)
            if code != KR_CODE:
                raise AssertionError(f"NaverRouter: unexpected {kind} code {code!r}")
            return RouterResponse(kr_bars_body(kind, params, self.bars_frame))
        if kind == "basic":
            return RouterResponse(self.basic)
        if kind == "trend":
            bizdate = datetime.strptime(str(params["bizdate"]), "%Y%m%d").date()
            return RouterResponse(kr_trend_payload(self.trend_frame, bizdate=bizdate,
                                                   page_size=int(params["pageSize"])))
        if kind == "disclosure":
            return RouterResponse(kr_disclosure_payload(_page(self.notices, params)))
        return RouterResponse(kr_news_payload(_page(self.news, params)))

    def asked(self, kind: str) -> list[tuple[str, dict]]:
        """Every call of one kind, in order."""
        return [(url, params) for url, params in self.calls if ROUTER_KINDS.get(url) == kind]

    def distinct(self, kind: str) -> int:
        """Distinct (url, params) requests of one kind."""
        return len({(url, tuple(sorted(params.items()))) for url, params in self.asked(kind)})



# --- OpenDART (P4A-13) ---------------------------------------------------------------------------

DART_LIST_URL = f"{DART_API}/{LIST_PATH}"
KR_CORP_CODE = "00126380"


def corp_code_zip_bytes(mapping: Mapping[str, str] | None = None) -> bytes:
    """An OpenDART ``corpCode.xml`` zip; default ``{"005930": "00126380"}``."""
    rows = "".join(
        f"<list><corp_code>{corp}</corp_code><corp_name>삼성전자</corp_name>"
        f"<stock_code>{code}</stock_code><modify_date>20260101</modify_date></list>"
        for code, corp in (mapping or {KR_CODE: KR_CORP_CODE}).items()
    )
    xml = f'<?xml version="1.0" encoding="UTF-8"?><result>{rows}</result>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("CORPCODE.xml", xml.encode("utf-8"))
    return buf.getvalue()


def dart_rows(filings: Sequence[tuple[str | None, str, str]]) -> list[dict]:
    """``list.json`` items of ``(rcept_dt YYYYMMDD or None, report_nm, rm)`` filings; filing ``i``
    always has ``rcept_no`` ``f"{rcept_dt}80{i:04d}"`` (``_fakes.dart_list_payload``'s spelling)
    and a None date drops the ``rcept_dt`` key (an unreadable item)."""
    rows = []
    for i, (dt, name, rm) in enumerate(filings):
        row = {"corp_code": KR_CORP_CODE, "corp_name": "삼성전자", "stock_code": KR_CODE,
               "corp_cls": "Y", "report_nm": name, "rcept_no": f"{dt or 'x'}80{i:04d}",
               "flr_nm": "삼성전자", "rm": rm}
        if dt is not None:
            row["rcept_dt"] = dt
        rows.append(row)
    return rows


class DartResponse:
    def __init__(self, payload: Any = None, content: bytes = b"") -> None:
        self._payload = payload
        self.content = content
        self.status_code = 200

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no JSON")
        return copy.deepcopy(self._payload)


class DartRouter:
    """``swing_dart.safe_get`` over scripted B and I filings.

    ``status_override`` maps ``(pblntf_ty, call number)`` to an OpenDART status answered instead
    of the list (e.g. ``"020"``); ``errors`` maps ``(pblntf_ty, call number)`` -- or
    ``(pblntf_ty, None)`` for every call of that type -- to an exception raised instead. Call
    numbers are 1-based per ``pblntf_ty``.
    """

    def __init__(
        self,
        *,
        b: Sequence[tuple[str | None, str, str]] = (),
        i: Sequence[tuple[str | None, str, str]] = (),
        status_override: Mapping[tuple[str, int], str] | None = None,
        errors: Mapping[tuple[str, int | None], BaseException] | None = None,
        corp_zip: bytes | None = None,
    ) -> None:
        self.rows = {"B": dart_rows(b), "I": dart_rows(i)}
        self.status_override = dict(status_override or {})
        self.errors = dict(errors or {})
        self.corp_zip = corp_zip if corp_zip is not None else corp_code_zip_bytes()
        self.calls: list[tuple[str, dict]] = []
        self.counts: Counter = Counter()

    def __call__(self, url: str, *, params: Mapping[str, Any] | None = None, timeout: float,
                 max_retries: int, secret: str = "") -> DartResponse:
        params = dict(params or {})
        self.calls.append((url, params))
        if url == CORP_CODE_URL:
            return DartResponse(content=self.corp_zip)
        if url != DART_LIST_URL:
            raise AssertionError(f"DartRouter: unexpected URL {url!r}")
        assert params["corp_code"] == KR_CORP_CODE, params
        kind = params["pblntf_ty"]
        self.counts[kind] += 1
        n = self.counts[kind]
        error = self.errors.get((kind, n)) or self.errors.get((kind, None))
        if error is not None:
            raise error
        if (kind, n) in self.status_override:
            return DartResponse({"status": self.status_override[(kind, n)], "message": "scripted"})
        bgn, end = str(params["bgn_de"]), str(params["end_de"])
        rows = [r for r in self.rows[kind]
                if "rcept_dt" not in r or bgn <= r["rcept_dt"] <= end]
        rows.sort(key=lambda r: (r.get("rcept_dt", "99999999"), r["rcept_no"]), reverse=True)
        if not rows:
            return DartResponse({"status": "013", "message": "조회된 데이타가 없습니다."})
        page_no, page_count = int(params["page_no"]), int(params["page_count"])
        return DartResponse({
            "status": "000", "message": "정상", "page_no": page_no, "page_count": page_count,
            "total_count": len(rows), "total_page": math.ceil(len(rows) / page_count),
            "list": rows[(page_no - 1) * page_count: page_no * page_count],
        })

    def list_calls(self, kind: str | None = None) -> list[dict]:
        """The ``list.json`` calls' params (of one ``pblntf_ty`` when given), in order."""
        return [params for url, params in self.calls
                if url == DART_LIST_URL and (kind is None or params["pblntf_ty"] == kind)]
