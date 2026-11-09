"""Pins on the long-term LLM-side internals swing P2 borrows or reuses (spec §7.6). A failure
here means upstream changed something swing depends on: review the swing usage named in the
message before changing the expected value."""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import Literal

from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from tests.swing._fake_llm import SENTIMENT_OK, LLMBook, install_fake_llm
from tests.swing.test_graph_resolver import (
    DEEP_CONSTRUCTION,
    QUICK_CONSTRUCTION,
    resolver_graph,
)
from tradingagents.agents.analysts.sentiment_analyst import create_sentiment_analyst
from tradingagents.agents.context import (
    build_instrument_context,
    get_language_instruction,
    opponent_argument_or_opening,
    report_or_absent,
)
from tradingagents.agents.schemas import SentimentReport, render_sentiment_report
from tradingagents.agents.structured import NO_EXTERNAL_TOOLS
from tradingagents.dataflows.config import run_config
from tradingagents.graph import trading_graph
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.llm_clients.claude_structured import auto_tool_structured_output
from tradingagents.swing import contract as C
from tradingagents.swing.agents.prompts import parse_sentiment_header

GRAPH = "tradingagents/swing/graph.py"
PROMPTS = "tradingagents/swing/agents/prompts.py"
SENTIMENT = "tradingagents/swing/agents/sentiment.py"
BORROWED = ("_provider_kwargs_for", "_base_url_for", "_build_cached", "_llm_for_tier")
ALLOWED_SELF_ATTRS = {"config", "_llm_cache", "callbacks", "_provider_kwargs_for",
                      "_base_url_for", "_build_cached", "_llm_for_tier"}
_EMPTY = inspect.Parameter.empty
_POK = inspect.Parameter.POSITIONAL_OR_KEYWORD
_KW = inspect.Parameter.KEYWORD_ONLY


def _msg(name: str, where: str) -> str:
    return f"upstream changed {name} — review swing usage at {where}"


def _self_attrs(fn) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return {node.attr for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == "self"}


def _shape(fn) -> list[tuple]:
    return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values()]


class _Pick(BaseModel):
    """A drift-test pick."""

    decision: Literal[C.PM_DECISIONS]
    note: str


def test_borrowed_resolvers_read_only_known_self_attributes():
    for name in BORROWED:
        attrs = _self_attrs(getattr(TradingAgentsGraph, name))
        assert attrs <= ALLOWED_SELF_ATTRS, _msg(
            f"TradingAgentsGraph.{name} (now reads self.{sorted(attrs - ALLOWED_SELF_ATTRS)})",
            GRAPH)


def test_borrowed_resolvers_resolve_the_factory_in_trading_graph():
    namespace = vars(trading_graph)
    for name in BORROWED:
        assert getattr(TradingAgentsGraph, name).__globals__ is namespace, _msg(
            f"TradingAgentsGraph.{name}'s module", GRAPH)
    assert "create_llm_client" in TradingAgentsGraph._build_cached.__globals__, _msg(
        "trading_graph.create_llm_client", GRAPH)
    assert "build_llm_kwargs" in TradingAgentsGraph._llm_for_tier.__globals__, _msg(
        "trading_graph.build_llm_kwargs", GRAPH)


def test_resolver_signatures():
    expected = {
        "_provider_kwargs_for": ["self", "spec"],
        "_base_url_for": ["self", "provider"],
        "_build_cached": ["self", "provider", "model", "location", "kwargs"],
        "_llm_for_tier": ["self", "tier"],
        "_llm_for": ["self", "role"],
    }
    for name, params in expected.items():
        assert list(inspect.signature(getattr(TradingAgentsGraph, name)).parameters) == params, (
            _msg(f"TradingAgentsGraph.{name} signature", GRAPH))


def test_reused_signatures():
    expected = {
        create_sentiment_analyst: ([("llm", _POK, _EMPTY)], SENTIMENT),
        render_sentiment_report: ([("report", _POK, _EMPTY)], PROMPTS),
        auto_tool_structured_output: (
            [("llm", _POK, _EMPTY), ("schema", _POK, _EMPTY), ("include_raw", _KW, False)],
            "tradingagents/swing/agents/llm.py"),
        get_language_instruction: ([], PROMPTS),
        report_or_absent: ([("text", _POK, _EMPTY), ("source", _POK, _EMPTY)], PROMPTS),
        opponent_argument_or_opening: (
            [("text", _POK, _EMPTY), ("opponent", _POK, _EMPTY)], PROMPTS),
        build_instrument_context: (
            [("ticker", _POK, _EMPTY), ("asset_type", _POK, "stock"), ("identity", _POK, None),
             ("curr_date", _POK, None)], GRAPH),
    }
    for fn, (shape, where) in expected.items():
        assert _shape(fn) == shape, _msg(f"{fn.__name__} signature", where)


def test_tier_and_role_paths(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path)
    graph._llm_for(C.ROLE_TRADER)
    graph._llm_for(C.ROLE_PM)
    seen = [(c["provider"], c["model"], c["kwargs"].get("location"), c["kwargs"])
            for c in book.constructions]
    wanted = [(c["provider"], c["model"], None, c["kwargs"])
              for c in (QUICK_CONSTRUCTION, DEEP_CONSTRUCTION)]
    assert seen == wanted, _msg("the tier or role resolver path", GRAPH)


def test_include_raw_keys():
    book = LLMBook(roles={C.ROLE_PM: {"structured": ["fail", "fail", {"decision": "ENTER",
                                                                      "note": "n"}]}})
    runnable = auto_tool_structured_output(book.llm(role=C.ROLE_PM), _Pick, include_raw=True)
    miss = runnable.invoke([HumanMessage(content="hi")])
    hit = runnable.invoke([HumanMessage(content="hi")])
    msg = _msg("auto_tool_structured_output(include_raw=True)", "tradingagents/swing/agents/llm.py")
    assert set(miss) == set(hit) == {"raw", "parsed", "parsing_error"}, msg
    assert miss["parsed"] is None and isinstance(miss["parsing_error"], Exception), msg
    assert isinstance(hit["parsed"], _Pick) and hit["parsing_error"] is None, msg
    assert len(book.calls) == 3, msg  # one re-ask after prose, none after a valid call


def test_language_instruction_format():
    msg = _msg("get_language_instruction", PROMPTS)
    assert get_language_instruction() == "", msg
    with run_config({"output_language": "Korean"}):
        assert get_language_instruction() == " Write your entire response in Korean.", msg


def test_no_external_tools_text():
    assert NO_EXTERNAL_TOOLS == (
        "Use only the evidence provided in this prompt. Do not call external tools or search "
        "the web; if something is missing, say so explicitly."), _msg("NO_EXTERNAL_TOOLS", PROMPTS)


def test_absence_markers():
    msg = _msg("report_or_absent / opponent_argument_or_opening", PROMPTS)
    assert report_or_absent("", "setup") == (
        "(No setup report in this run: it is not available, not an empty finding.)"), msg
    assert report_or_absent(" x ", "setup") == "x", msg
    assert opponent_argument_or_opening("", "long-setup advocate") == (
        "(The long-setup advocate has not spoken yet — open the debate with your own case.)"), msg
    assert opponent_argument_or_opening(" y ", "long-setup advocate") == "y", msg


def test_rendered_sentiment_header_shape():
    report = render_sentiment_report(SentimentReport(**SENTIMENT_OK))
    msg = _msg("render_sentiment_report's header", PROMPTS)
    assert report.split("\n")[:2] == [
        "**Overall Sentiment:** **Mildly Bullish** (Score: 6.2/10)", "**Confidence:** Medium"], msg
    assert parse_sentiment_header(report) == {
        "band": "Mildly Bullish", "score": "6.2", "confidence": "medium"}, msg


def test_build_instrument_context_needs_no_lookup():
    text = build_instrument_context("005930.KS")
    assert text.startswith("The instrument to analyze is `005930.KS`."), _msg(
        "build_instrument_context", GRAPH)
