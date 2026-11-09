"""OpenDART sources for the swing pipeline (spec §3.1 DART paragraph, I4).

Swing calls OpenDART through its own ``_dart_get`` instead of the long-term
``opendart_common.dart_get``: the caller passes the swing timeout/retry budget
(``RULES.source_timeout_s`` / ``RULES.source_max_retries``) and the JSON
``status`` is classified here — ``000`` OK, ``013`` an empty OK list (a quiet
company is not "unverified"), ``020`` RATE_LIMITED, ``010``/``011`` KEY_ERROR,
anything else OTHER. The key travels as ``crtfc_key`` and is masked through
``safe_get(secret=key)`` and in every ``DartError`` message.

``list_filings`` pages ``list.json`` (newest first) until ``total_page``; not
reaching it within ``max_pages`` is PARTIAL, because the truncated tail holds
the oldest filings of the window. Only ``pblntf_ty`` B and I are queried.

The corp-code map is swing's own copy at ``<swing_cache>/dart_corpcode.zip``
(refreshed every 7 days, written to a temp file and moved with ``os.replace``);
the long-term ``opendart_corpcode.zip`` and ``corp_code_for``/``_load_corp_map``
are never used. Only ``opendart_common.get_api_key`` is reused.
Never imports ``tradingagents.swing``.
"""

from __future__ import annotations

import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

from .errors import VendorNotConfiguredError, VendorOutOfScopeError
from .kr_utils import is_kr_ticker, to_krx_code
from .opendart_common import get_api_key
from .rate_limit import safe_get

DART_API = "https://opendart.fss.or.kr/api"
CORP_CODE_URL = DART_API + "/corpCode.xml"
LIST_PATH = "list.json"
CORP_CODE_FILENAME = "dart_corpcode.zip"
CORP_CODE_MAX_AGE_DAYS = 7
DART_STATUS_OK = "000"
DART_STATUS_NO_DATA = "013"
DART_STATUS_RATE_LIMITED = "020"
DART_STATUS_KEY = ("010", "011")
PBLNTF_MAJOR = "B"
PBLNTF_EXCHANGE = "I"
LIST_OK = "OK"
LIST_PARTIAL = "PARTIAL"
LIST_UNAVAILABLE = "UNAVAILABLE"
KST = ZoneInfo("Asia/Seoul")

_DTD_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)

# Parsed corp-code maps, keyed by (path, mtime_ns, size) so a refreshed file is re-read.
_CORP_MEMO: dict[tuple[str, int, int], dict[str, str]] = {}


class DartError(Exception):
    """A classified OpenDART failure; ``kind`` is one of
    RATE_LIMITED, KEY_ERROR, OTHER, NOT_CONFIGURED, HTTP, NO_CORP_CODE."""

    def __init__(self, kind: str, status: str = "", detail: str = ""):
        self.kind = kind
        self.status = status
        self.detail = detail
        text = f"OpenDART {kind}"
        if status:
            text += f" (status {status})"
        if detail:
            text += f": {detail}"
        super().__init__(text)


@dataclass(frozen=True)
class DartFiling:
    rcept_no: str
    rcept_dt: date
    report_nm: str
    rm: str
    corp_name: str


@dataclass(frozen=True)
class DartList:
    status: str
    filings: tuple[DartFiling, ...]
    detail: str
    pages_fetched: int


def _mask(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _api_key() -> str:
    try:
        return get_api_key()
    except VendorNotConfiguredError:
        raise DartError("NOT_CONFIGURED") from None


def _get(url: str, params: Mapping[str, Any], *, key: str, timeout: float,
         max_retries: int) -> requests.Response:
    """``safe_get`` with the key masked; a transport failure becomes ``DartError("HTTP")``."""
    error: DartError | None = None
    try:
        return safe_get(url, params=dict(params), timeout=timeout, max_retries=max_retries,
                        secret=key)
    except (requests.RequestException, RuntimeError) as exc:
        error = DartError("HTTP", detail=_mask(f"{type(exc).__name__}: {exc}", key))
    # Raised outside the except block so the error carries no unmasked __context__.
    raise error


def _dart_get(path: str, params: Mapping[str, Any], *, timeout: float, max_retries: int) -> dict:
    key = _api_key()
    resp = _get(f"{DART_API}/{path}", {**params, "crtfc_key": key}, key=key, timeout=timeout,
                max_retries=max_retries)
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise DartError("OTHER", detail="response is not a JSON object")
    status = str(data.get("status", ""))
    if status == DART_STATUS_OK:
        return data
    if status == DART_STATUS_NO_DATA:
        return {**data, "list": []}
    if status == DART_STATUS_RATE_LIMITED:
        raise DartError("RATE_LIMITED", status)
    if status in DART_STATUS_KEY:
        raise DartError("KEY_ERROR", status)
    raise DartError("OTHER", status, _mask(str(data.get("message", ""))[:200], key))


def parse_list(payload: Mapping[str, Any]) -> list[DartFiling]:
    return [
        DartFiling(
            rcept_no=str(item.get("rcept_no") or "").strip(),
            rcept_dt=datetime.strptime(str(item["rcept_dt"]).strip(), "%Y%m%d").date(),
            report_nm=str(item.get("report_nm") or "").strip(),
            rm=str(item.get("rm") or "").strip(),
            corp_name=str(item.get("corp_name") or "").strip(),
        )
        for item in payload.get("list") or []
    ]


def _parse_corp_zip(content: bytes) -> dict[str, str]:
    """{stock_code: corp_code} from the corpCode zip; a DTD/ENTITY declaration is a ValueError."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = archive.namelist()
        if not names:
            raise ValueError("empty OpenDART corpCode archive")
        xml_bytes = archive.read(names[0])
    # XXE / billion-laughs hardening without a new dependency: a genuine corpCode
    # payload carries no DTD, so any DOCTYPE/ENTITY declaration is refused outright.
    if _DTD_RE.search(xml_bytes):
        raise ValueError("unexpected DTD/entity declaration in OpenDART corpCode XML")
    mapping: dict[str, str] = {}
    for el in ET.fromstring(xml_bytes).iter("list"):
        stock_code = (el.findtext("stock_code") or "").strip()
        corp_code = (el.findtext("corp_code") or "").strip()
        if stock_code and corp_code:
            mapping[stock_code] = corp_code
    return mapping


def _needs_refresh(path: Path, now: datetime) -> bool:
    try:
        stat = path.stat()
    except OSError:
        return True
    if stat.st_size == 0:
        return True
    written = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
    return now - written > timedelta(days=CORP_CODE_MAX_AGE_DAYS)


def _download_corp_code(path: Path, *, timeout: float, max_retries: int) -> None:
    key = _api_key()
    resp = _get(CORP_CODE_URL, {"crtfc_key": key}, key=key, timeout=timeout,
                max_retries=max_retries)
    content = resp.content
    if not zipfile.is_zipfile(io.BytesIO(content)):
        raise DartError("OTHER", detail="corpCode payload is not a zip archive")
    _parse_corp_zip(content)  # validate before replacing a good cache
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _corp_map(path: Path) -> dict[str, str]:
    stat = path.stat()
    memo_key = (str(path), stat.st_mtime_ns, stat.st_size)
    if memo_key not in _CORP_MEMO:
        with open(path, "rb") as fh:
            _CORP_MEMO[memo_key] = _parse_corp_zip(fh.read())
    return _CORP_MEMO[memo_key]


def swing_corp_code_for(ticker: str, *, cache_dir: Path, timeout: float, max_retries: int,
                        now: datetime | None = None) -> str:
    """DART corp_code for a KR ticker from swing's own weekly-refreshed corpCode cache."""
    if not is_kr_ticker(ticker):
        raise VendorOutOfScopeError(ticker, detail="OpenDART serves Korean tickers only")
    code = to_krx_code(ticker)
    path = Path(cache_dir) / CORP_CODE_FILENAME
    if _needs_refresh(path, now or datetime.now(timezone.utc)):
        _download_corp_code(path, timeout=timeout, max_retries=max_retries)
    corp = _corp_map(path).get(code)
    if not corp:
        raise DartError("NO_CORP_CODE", detail=code)
    return corp


def list_filings(ticker: str, as_of: datetime, *, pblntf_ty: str, days: int, cache_dir: Path,
                 timeout: float, max_retries: int, page_count: int, max_pages: int) -> DartList:
    """Filings of one ``pblntf_ty`` with ``rcept_dt`` in ``[as_of − days, as_of]`` (KST dates)."""
    if not is_kr_ticker(ticker):
        raise VendorOutOfScopeError(ticker, detail="OpenDART serves Korean tickers only")
    end = as_of.astimezone(KST).date()
    start = end - timedelta(days=days)
    filings: list[DartFiling] = []
    pages = 0
    try:
        corp = swing_corp_code_for(ticker, cache_dir=cache_dir, timeout=timeout,
                                   max_retries=max_retries)
        page_no = 1
        while True:
            data = _dart_get(LIST_PATH, {
                "corp_code": corp, "bgn_de": start.strftime("%Y%m%d"),
                "end_de": end.strftime("%Y%m%d"), "pblntf_ty": pblntf_ty,
                "page_no": page_no, "page_count": page_count,
            }, timeout=timeout, max_retries=max_retries)
            pages = page_no
            filings.extend(parse_list(data))
            if page_no >= int(data.get("total_page") or 1):
                status = LIST_OK
                break
            if page_no >= max_pages:
                status = LIST_PARTIAL
                break
            page_no += 1
    except DartError as exc:
        return DartList(status=LIST_UNAVAILABLE, filings=(), detail=exc.kind, pages_fetched=pages)
    kept = sorted((f for f in filings if start <= f.rcept_dt <= end),
                  key=lambda f: (f.rcept_dt, f.rcept_no), reverse=True)
    return DartList(status=status, filings=tuple(kept), detail="", pages_fetched=pages)


def get_disclosures(ticker: str, as_of: datetime, days: int = 60, **kw: Any) -> DartList:
    """Major-report (B) filings — LANDMINE / CORP_ACTION / CATALYST inputs."""
    return list_filings(ticker, as_of, pblntf_ty=PBLNTF_MAJOR, days=days, **kw)


def get_exchange_filings(ticker: str, as_of: datetime, days: int = 730, **kw: Any) -> DartList:
    """Exchange (I) filings — provisional earnings history, designations, recent landmines."""
    return list_filings(ticker, as_of, pblntf_ty=PBLNTF_EXCHANGE, days=days, **kw)
