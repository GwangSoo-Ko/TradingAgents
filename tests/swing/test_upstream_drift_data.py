"""Upstream drift pins for the long-term internals swing's P1 data layer relies on (§7.6).

Each failure reads "upstream changed X — review swing usage at <file>": the pinned behaviour
is what swing code assumes, so a merge that changes it must be reviewed there, not patched
around here.
"""

from __future__ import annotations

import inspect

import pytest
import yfinance
import yfinance.cache

from tradingagents.agents import context as agents_context
from tradingagents.agents.tools import get_news
from tradingagents.dataflows import opendart_common, rate_limit, swing_dart
from tradingagents.dataflows.errors import NoMarketDataError, VendorNotConfiguredError
from tradingagents.dataflows.kr_utils import is_kr_ticker
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.settlement import resolve_benchmark

DATA_FILES = "tradingagents/dataflows/swing_naver.py, tradingagents/dataflows/swing_dart.py"


def _msg(what: str, where: str) -> str:
    return f"upstream changed {what} — review swing usage at {where}"


class _Response:
    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.status_code = 200

    def json(self) -> dict:
        return dict(self._payload)

    def raise_for_status(self) -> None:
        return None


def _fake_safe_get(monkeypatch, module, status: str) -> list[dict]:
    calls: list[dict] = []

    def fake(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _Response({"status": status, "message": "pinned", "list": [{"rcept_no": "1"}]})

    monkeypatch.setattr(rate_limit, "safe_get", fake)
    if hasattr(module, "safe_get"):
        monkeypatch.setattr(module, "safe_get", fake)
    return calls


def test_safe_get_signature():
    params = inspect.signature(rate_limit.safe_get).parameters
    for name in ("headers", "params", "timeout", "max_retries", "bucket", "secret"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY, _msg(
            f"safe_get({name})", DATA_FILES)
    assert params["timeout"].default == 10.0, _msg("safe_get timeout default", DATA_FILES)
    assert params["max_retries"].default == 3, _msg("safe_get max_retries default", DATA_FILES)
    assert params["secret"].default == "", _msg("safe_get secret default", DATA_FILES)


def test_get_api_key_and_is_kr_ticker(monkeypatch):
    where = "tradingagents/dataflows/swing_dart.py"
    monkeypatch.setenv("DART_API_KEY", "test-key-123")
    assert opendart_common.get_api_key() == "test-key-123", _msg("get_api_key", where)
    monkeypatch.delenv("DART_API_KEY")
    with pytest.raises(VendorNotConfiguredError):
        opendart_common.get_api_key()
    assert is_kr_ticker("005930.KS"), _msg("is_kr_ticker(.KS)", DATA_FILES)
    assert is_kr_ticker("005930"), _msg("is_kr_ticker(bare code)", DATA_FILES)
    assert not is_kr_ticker("AAPL"), _msg("is_kr_ticker(US)", DATA_FILES)


def test_dart_get_status_meaning_pinned(monkeypatch):
    where = "tradingagents/dataflows/swing_dart.py:_dart_get"
    monkeypatch.setenv("DART_API_KEY", "test-key-123")
    _fake_safe_get(monkeypatch, opendart_common, "000")
    assert opendart_common.dart_get("list.json", corp_code="00999901")["status"] == "000"
    _fake_safe_get(monkeypatch, opendart_common, "013")
    with pytest.raises(NoMarketDataError):
        opendart_common.dart_get("list.json", corp_code="00999901")
    _fake_safe_get(monkeypatch, opendart_common, "020")
    with pytest.raises(RuntimeError, match=r"^OpenDART error 020: "):
        opendart_common.dart_get("list.json", corp_code="00999901")

    # swing's own reader keeps the same status meaning: 013 is an empty OK list, 020 is a
    # rate limit (UNAVAILABLE upstream of the Pre-Gate), never a silent success
    calls = _fake_safe_get(monkeypatch, swing_dart, "000")
    ok = swing_dart._dart_get("list.json", {"corp_code": "00999901"}, timeout=6.0, max_retries=2)
    assert ok["status"] == "000", _msg("OpenDART 000 meaning", where)
    assert calls[-1]["secret"] == "test-key-123" and calls[-1]["timeout"] == 6.0
    _fake_safe_get(monkeypatch, swing_dart, "013")
    empty = swing_dart._dart_get("list.json", {"corp_code": "00999901"}, timeout=6.0, max_retries=2)
    assert empty["list"] == [], _msg("OpenDART 013 meaning", where)
    _fake_safe_get(monkeypatch, swing_dart, "020")
    with pytest.raises(swing_dart.DartError) as excinfo:
        swing_dart._dart_get("list.json", {"corp_code": "00999901"}, timeout=6.0, max_retries=2)
    assert excinfo.value.kind == "RATE_LIMITED", _msg("OpenDART 020 meaning", where)


def test_resolve_benchmark_mapping():
    where = "tradingagents/swing/quant/builder.py:default_fetchers"
    for ticker, index in (("005930.KS", "^KS11"), ("247540.KQ", "^KQ11"), ("ACME", "SPY")):
        assert resolve_benchmark(ticker, DEFAULT_CONFIG) == index, _msg(
            f"benchmark_map for {ticker}", where)


def test_set_tz_cache_location_moves_three_caches(tmp_path):
    where = "tradingagents/dataflows/swing_bars.py:configure_yfinance_cache"
    managers = (yfinance.cache._TzDBManager, yfinance.cache._CookieDBManager,
                yfinance.cache._ISINDBManager)
    previous = [m.get_location() for m in managers]
    try:
        yfinance.set_tz_cache_location(str(tmp_path / "yf"))
        for manager in managers:
            assert manager.get_location() == str(tmp_path / "yf"), _msg(
                f"set_tz_cache_location ({manager.__name__})", where)
    finally:
        for manager, location in zip(managers, previous, strict=True):
            manager.set_location(location)


def test_resolve_instrument_identity_keys(monkeypatch):
    where = "tradingagents/swing/quant/builder.py (identity → quote type, company name)"
    profile = {"longName": "Acme Corp", "quoteType": "EQUITY", "currency": "USD"}
    monkeypatch.setattr(agents_context, "get_company_profile", lambda ticker: dict(profile))
    agents_context.resolve_instrument_identity.cache_clear()
    try:
        identity = agents_context.resolve_instrument_identity("ACME")
    finally:
        agents_context.resolve_instrument_identity.cache_clear()
    expected = {"company_name": "Acme Corp", "quote_type": "EQUITY", "currency": "USD"}
    assert identity == expected, _msg("resolve_instrument_identity keys", where)


def test_build_instrument_context_signature_and_ticker_only_output(monkeypatch):
    where = "tradingagents/swing/graph.py (instrument_context=build_instrument_context(ticker))"
    params = inspect.signature(agents_context.build_instrument_context).parameters
    shape = [(name, p.default) for name, p in params.items()]
    expected = [
        ("ticker", inspect.Parameter.empty),
        ("asset_type", "stock"),
        ("identity", None),
        ("curr_date", None),
    ]
    assert shape == expected, _msg("build_instrument_context signature", where)

    def no_io(*args, **kwargs):
        raise AssertionError("build_instrument_context(ticker) must not resolve an identity")

    monkeypatch.setattr(agents_context, "get_company_profile", no_io)
    monkeypatch.setattr(agents_context, "resolve_instrument_identity", no_io)
    for ticker in ("005930.KS", "247540.KQ", "ACME"):
        text = agents_context.build_instrument_context(ticker)
        assert isinstance(text, str) and f"`{ticker}`" in text, _msg(
            "build_instrument_context output keeps the ticker verbatim", where
        )


def test_get_news_tool_signature():
    where = "tradingagents/swing/quant/builder.py:default_fetchers (us_news)"
    names = list(inspect.signature(get_news.func).parameters)
    expected = ["ticker", "start_date", "end_date", "trade_date"]
    assert names == expected, _msg("get_news signature", where)


def test_yfinance_download_accepts_swing_kwargs():
    where = "tradingagents/dataflows/swing_bars.py:load_swing_bars"
    params = set(inspect.signature(yfinance.download).parameters)
    needed = {"auto_adjust", "actions", "progress", "threads", "multi_level_index", "interval"}
    assert needed <= params, _msg(f"yfinance.download kwargs {sorted(needed - params)}", where)
