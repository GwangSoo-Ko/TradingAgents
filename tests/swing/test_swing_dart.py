"""P1-04: swing's own OpenDART access — statuses, key masking, paging, corpCode cache, scope."""

from __future__ import annotations

import io
import os
import zipfile
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import requests

from tradingagents.dataflows import opendart_common, swing_dart
from tradingagents.dataflows.errors import VendorOutOfScopeError
from tradingagents.dataflows.swing_dart import (
    CORP_CODE_URL,
    DartError,
    _dart_get,
    get_disclosures,
    get_exchange_filings,
    list_filings,
    swing_corp_code_for,
)

KEY = "test-key-123"
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
BUDGET = {"timeout": 6.0, "max_retries": 2}
CORP_XML = (
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?><result><list><corp_code>00999901</corp_code>"
    "<corp_name>삼성전자</corp_name><stock_code>005930</stock_code>"
    "<modify_date>20260101</modify_date></list></result>"
)
LIST_URL = "https://opendart.fss.or.kr/api/list.json"


def corp_zip(xml: str = CORP_XML) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("CORPCODE.xml", xml.encode("utf-8"))
    return buf.getvalue()


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self._payload = payload
        self.content = content
        self.status_code = 200

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


class Recorder:
    """Replaces ``swing_dart.safe_get``; ``route(url, params)`` returns a FakeResponse or raises."""

    def __init__(self, route):
        self.route = route
        self.calls: list[dict] = []

    def __call__(self, url, *, params=None, timeout, max_retries, secret="", **kwargs):
        self.calls.append({"url": url, "params": dict(params or {}), "timeout": timeout,
                           "max_retries": max_retries, "secret": secret})
        return self.route(url, dict(params or {}))

    def list_calls(self):
        return [c for c in self.calls if c["url"] == LIST_URL]


def list_payload(rows, *, status="000", page_no=1, total_page=1):
    return {"status": status, "message": "정상", "page_no": page_no, "page_count": 100,
            "total_count": len(rows), "total_page": total_page,
            "list": [{"corp_code": "00999901", "corp_name": "삼성전자", "stock_code": "005930",
                      "corp_cls": "Y", "report_nm": name + "  ", "rcept_no": f"{dt}000{i:03d}",
                      "flr_nm": "삼성전자", "rcept_dt": dt, "rm": rm}
                     for i, (dt, name, rm) in enumerate(rows)]}


@pytest.fixture
def dart_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DART_API_KEY", KEY)

    def forbidden(*args, **kwargs):
        raise AssertionError("swing must not use the long-term OpenDART helpers")

    monkeypatch.setattr(opendart_common, "dart_get", forbidden)
    monkeypatch.setattr(opendart_common, "corp_code_for", forbidden)
    monkeypatch.setattr(opendart_common, "_load_corp_map", forbidden)
    cache = tmp_path / "swing_cache"
    cache.mkdir()
    (cache / "dart_corpcode.zip").write_bytes(corp_zip())
    return cache


def install(monkeypatch, route) -> Recorder:
    rec = Recorder(route)
    monkeypatch.setattr(swing_dart, "safe_get", rec)
    return rec


def _list_kwargs(cache, **over):
    kw = {"cache_dir": cache, "timeout": 6.0, "max_retries": 2, "page_count": 100,
          "max_pages": 5}
    kw.update(over)
    return kw


def test_dart_get_status_classification(monkeypatch, dart_env):
    answers = {}
    install(monkeypatch, lambda url, params: FakeResponse(answers["payload"]))

    answers["payload"] = list_payload([("20260915", "단일판매ㆍ공급계약체결", "")])
    assert _dart_get("list.json", {"corp_code": "00999901"}, **BUDGET)["list"][0]["rcept_dt"] == (
        "20260915")

    answers["payload"] = {"status": "013", "message": "조회된 데이타가 없습니다."}
    assert _dart_get("list.json", {}, **BUDGET)["list"] == []

    for status, kind in (("020", "RATE_LIMITED"), ("010", "KEY_ERROR"), ("011", "KEY_ERROR"),
                         ("800", "OTHER")):
        answers["payload"] = {"status": status, "message": "error"}
        with pytest.raises(DartError) as info:
            _dart_get("list.json", {}, **BUDGET)
        assert info.value.kind == kind
        assert info.value.status == status

    answers["payload"] = None
    with pytest.raises(DartError) as info:
        _dart_get("list.json", {}, **BUDGET)
    assert info.value.kind == "OTHER"

    monkeypatch.delenv("DART_API_KEY")
    rec = install(monkeypatch, lambda url, params: FakeResponse(list_payload([])))
    with pytest.raises(DartError) as info:
        _dart_get("list.json", {}, **BUDGET)
    assert info.value.kind == "NOT_CONFIGURED"
    assert rec.calls == []


def test_dart_get_passes_rules_and_masks_key(monkeypatch, dart_env):
    rec = install(monkeypatch, lambda url, params: FakeResponse(list_payload([])))
    _dart_get("list.json", {"corp_code": "00999901"}, timeout=6.0, max_retries=2)
    call = rec.calls[0]
    assert call["url"] == LIST_URL
    assert (call["timeout"], call["max_retries"], call["secret"]) == (6.0, 2, KEY)
    assert call["params"] == {"corp_code": "00999901", "crtfc_key": KEY}

    def broken(url, params):
        raise requests.ConnectionError(f"Max retries exceeded with url: /api/list.json?crtfc_key={KEY}")

    install(monkeypatch, broken)
    with pytest.raises(DartError) as info:
        _dart_get("list.json", {}, **BUDGET)
    err = info.value
    assert err.kind == "HTTP"
    assert KEY not in str(err) and KEY not in err.detail
    assert "***" in str(err)
    assert err.__context__ is None and err.__cause__ is None


def test_list_paging_follows_total_page(monkeypatch, dart_env):
    pages = {
        1: list_payload([("20260915", "단일판매ㆍ공급계약체결", ""),
                         ("20260901", "자기주식취득결정", "")], page_no=1, total_page=2),
        2: list_payload([("20260810", "주요사항보고서(유상증자결정)", ""),
                         ("20260725", "타법인주식및출자증권취득결정", "")], page_no=2, total_page=2),
    }
    rec = install(monkeypatch, lambda url, params: FakeResponse(pages[params["page_no"]]))
    got = get_disclosures("005930.KS", AS_OF, **_list_kwargs(dart_env))
    assert got.status == "OK"
    assert got.detail == ""
    assert got.pages_fetched == 2
    assert [f.rcept_dt for f in got.filings] == [date(2026, 9, 15), date(2026, 9, 1),
                                                 date(2026, 8, 10), date(2026, 7, 25)]
    assert got.filings[2].report_nm == "주요사항보고서(유상증자결정)"
    assert got.filings[0].corp_name == "삼성전자"
    assert [c["params"]["page_no"] for c in rec.list_calls()] == [1, 2]
    assert all(c["params"]["corp_code"] == "00999901" for c in rec.list_calls())


def test_list_paging_truncation_is_partial(monkeypatch, dart_env):
    rec = install(monkeypatch, lambda url, params: FakeResponse(list_payload(
        [("20260915", "공시", "")], page_no=params["page_no"], total_page=9)))
    got = get_exchange_filings("005930.KS", AS_OF, **_list_kwargs(dart_env))
    assert got.status == "PARTIAL"
    assert got.pages_fetched == 5
    assert len(rec.list_calls()) == 5


def test_list_queries_only_b_and_i(monkeypatch, dart_env):
    rec = install(monkeypatch, lambda url, params: FakeResponse(
        {"status": "013", "message": "조회된 데이타가 없습니다."}))
    quiet = get_disclosures("005930.KS", AS_OF, **_list_kwargs(dart_env))
    assert (quiet.status, quiet.filings, quiet.pages_fetched) == ("OK", (), 1)
    get_exchange_filings("005930.KS", AS_OF, **_list_kwargs(dart_env))
    b_call, i_call = rec.list_calls()
    assert b_call["params"]["pblntf_ty"] == "B"
    assert (b_call["params"]["bgn_de"], b_call["params"]["end_de"]) == ("20260719", "20260917")
    assert b_call["params"]["page_count"] == 100
    assert i_call["params"]["pblntf_ty"] == "I"
    assert (i_call["params"]["bgn_de"], i_call["params"]["end_de"]) == ("20240917", "20260917")
    assert {c["params"]["pblntf_ty"] for c in rec.list_calls()} == {"B", "I"}


def test_list_failures_are_unavailable(monkeypatch, dart_env):
    install(monkeypatch, lambda url, params: FakeResponse({"status": "020", "message": "limit"}))
    got = get_disclosures("005930.KS", AS_OF, **_list_kwargs(dart_env))
    assert (got.status, got.filings, got.detail, got.pages_fetched) == (
        "UNAVAILABLE", (), "RATE_LIMITED", 0)


def test_scope_guard_us_symbol(monkeypatch, dart_env):
    rec = install(monkeypatch, lambda url, params: FakeResponse(list_payload([])))
    with pytest.raises(VendorOutOfScopeError):
        get_disclosures("AAPL", AS_OF, **_list_kwargs(dart_env))
    with pytest.raises(VendorOutOfScopeError):
        get_exchange_filings("AAPL", AS_OF, **_list_kwargs(dart_env))
    assert rec.calls == []


def test_corp_code_cache_is_atomic_and_refreshed_weekly(monkeypatch, dart_env, tmp_path):
    cache = tmp_path / "fresh"
    rec = install(monkeypatch, lambda url, params: FakeResponse(content=corp_zip()))
    t0 = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)

    assert swing_corp_code_for("005930.KS", cache_dir=cache, now=t0, **BUDGET) == "00999901"
    assert [c["url"] for c in rec.calls] == [CORP_CODE_URL]
    assert rec.calls[0]["secret"] == KEY and rec.calls[0]["params"] == {"crtfc_key": KEY}
    assert sorted(p.name for p in cache.iterdir()) == ["dart_corpcode.zip"]
    os.utime(cache / "dart_corpcode.zip", (t0.timestamp(), t0.timestamp()))

    swing_corp_code_for("005930.KS", cache_dir=cache, now=t0 + timedelta(days=3), **BUDGET)
    assert len(rec.calls) == 1
    swing_corp_code_for("005930.KS", cache_dir=cache, now=t0 + timedelta(days=8), **BUDGET)
    assert len(rec.calls) == 2
    assert sorted(p.name for p in cache.iterdir()) == ["dart_corpcode.zip"]

    hostile = tmp_path / "hostile"
    evil = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "x">]><result></result>'
    install(monkeypatch, lambda url, params: FakeResponse(content=corp_zip(evil)))
    with pytest.raises(ValueError):
        swing_corp_code_for("005930.KS", cache_dir=hostile, now=t0, **BUDGET)
    assert not (hostile / "dart_corpcode.zip").exists()

    assert not list(tmp_path.rglob("opendart_corpcode.zip"))


def test_no_corp_code_is_unavailable(monkeypatch, dart_env):
    rec = install(monkeypatch, lambda url, params: FakeResponse(list_payload([])))
    got = get_disclosures("000660.KS", AS_OF, **_list_kwargs(dart_env))
    assert (got.status, got.filings, got.detail, got.pages_fetched) == (
        "UNAVAILABLE", (), "NO_CORP_CODE", 0)
    assert rec.calls == []
    with pytest.raises(DartError) as info:
        swing_corp_code_for("000660.KS", cache_dir=dart_env, **BUDGET)
    assert info.value.kind == "NO_CORP_CODE"


def test_list_filings_requires_explicit_budget(dart_env):
    with pytest.raises(TypeError):
        list_filings("005930.KS", AS_OF, pblntf_ty="B", days=60, cache_dir=dart_env)


def test_corp_code_for_non_kr_raises_before_any_request(monkeypatch, dart_env, tmp_path):
    rec = install(monkeypatch, lambda url, params: FakeResponse(content=corp_zip()))
    cache = tmp_path / "untouched"
    with pytest.raises(VendorOutOfScopeError):
        swing_corp_code_for("AAPL", cache_dir=cache, timeout=6.0, max_retries=2)
    assert rec.calls == []
    assert not cache.exists()
