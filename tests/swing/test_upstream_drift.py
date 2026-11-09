"""Pins on the long-term internals swing P0 depends on (spec §7.6). A failure here means
upstream changed something swing copies or imports: review the swing usage named in the
message before changing the expected value."""

from __future__ import annotations

import argparse
import inspect

import pytest

import main
from tradingagents.dataflows.config import get_config, run_config
from tradingagents.dataflows.symbols import safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG, news_region_for_ticker
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.quant import sessions


def _main_iso(value: str) -> str | None:
    try:
        return main._iso_date(value)
    except argparse.ArgumentTypeError:
        return None


def _swing_iso(value: str) -> str | None:
    try:
        return sessions.parse_date_arg(value).isoformat()
    except ValueError:
        return None


@pytest.mark.parametrize("value", ["20260917", "2026-09-17", "20260230", "2026-02-30",
                                   "abcdefgh"])
def test_iso_date_rule_matches_main(value):
    assert _swing_iso(value) == _main_iso(value), (
        "upstream changed main._iso_date — review swing usage at "
        "tradingagents/swing/quant/sessions.py:parse_date_arg")


def test_run_config_merge_semantics():
    msg = "upstream changed run_config — review swing usage at tradingagents/swing/runner.py"
    with run_config({"data_vendors": {"news_data": "x"}, "foo": 1}):
        inside = get_config()
        assert inside["data_vendors"]["news_data"] == "x", msg
        assert inside["data_vendors"]["core_stock_apis"] == "yfinance", msg
        assert inside["foo"] == 1, msg
    assert "foo" not in get_config(), msg


def test_safe_ticker_component_signature_and_behaviour():
    msg = ("upstream changed safe_ticker_component — review swing usage at "
           "tradingagents/swing/runner.py, reporting.py, book.py")
    sig = inspect.signature(safe_ticker_component)
    params = list(sig.parameters.values())
    assert [(p.name, p.kind) for p in params] == [
        ("value", inspect.Parameter.POSITIONAL_OR_KEYWORD),
        ("max_len", inspect.Parameter.KEYWORD_ONLY)], msg
    assert params[1].default == 32, msg
    assert {str(params[0].annotation), str(sig.return_annotation)} <= {"str", "<class 'str'>"}, msg
    for ok in ("005930.KS", "BRK.B", "^KS11"):
        assert safe_ticker_component(ok) == ok, msg
    for bad in ("../x", "..", ""):
        with pytest.raises(ValueError):
            safe_ticker_component(bad)


def test_default_config_keeps_every_key_swing_overrides(tmp_path):
    cfg = build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "r"),
                              C.ENV_CACHE_DIR: str(tmp_path / "c")}, C.RunFlags(C.LIVE_OFF))
    assert set(cfg) - set(DEFAULT_CONFIG) == {"swing_root"}, (
        "upstream changed DEFAULT_CONFIG keys — review swing usage at "
        "tradingagents/swing/config.py:build_swing_config")


def test_news_region_for_ticker():
    msg = "upstream changed news_region_for_ticker — review swing usage at tradingagents/swing/runner.py"
    assert news_region_for_ticker("005930.KS") == "KR", msg
    assert news_region_for_ticker("247540.KQ") == "KR", msg
    assert news_region_for_ticker("AAPL") is None, msg
    assert news_region_for_ticker("") is None, msg
