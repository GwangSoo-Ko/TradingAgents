"""Sentiment wrapper (spec §4.4.3): the reused long-term node runs unmodified, counted against
the run cap but never blocked, its report checked for the code-rendered header, and replaced by
a fixed stub on historical runs (no call, not a miss)."""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage

from tests.swing._fake_llm import SENTIMENT_OK, install_fake_llm, run_node
from tests.swing._llm_states import SENTIMENT_TEXT, quant_state
from tests.swing.test_state_keys import Recording
from tradingagents.agents.analysts.sentiment_analyst import create_sentiment_analyst
from tradingagents.dataflows.config import run_config
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.prompts import sentiment_header
from tradingagents.swing.agents.sentiment import SENTIMENT_STUB_TEXT, make_sentiment_node

KEYS = {"messages", "sentiment_report", "swing_llm_log"}
KOREAN_PROSE = "**전반적 심리:** **강세** (점수: 6.2/10)\n**신뢰도:** 보통"


def _run(monkeypatch, script, *, state=None, cap=16):
    book = install_fake_llm(monkeypatch, {C.ROLE_SENTIMENT: dict(script)})
    counter = SwingCallCounter(cap=cap)
    node = make_sentiment_node(book.llm(role=C.ROLE_SENTIMENT), counter)
    return run_node(node, quant_state() if state is None else state, counter), book


def _log(requests: int, miss_code: str | None) -> list[dict]:
    return [{"role": "swing_sentiment_analyst", "requests": requests, "miss_code": miss_code}]


def test_structured_sentiment_parses_and_counts_one_request(monkeypatch):
    update, book = _run(monkeypatch, {"structured": SENTIMENT_OK})
    assert set(update) == KEYS
    assert update["sentiment_report"].startswith(
        "**Overall Sentiment:** **Mildly Bullish** (Score: 6.2/10)\n**Confidence:** Medium"
    )
    assert update["sentiment_report"] == SENTIMENT_TEXT
    assert update["swing_llm_log"] == _log(1, None)
    assert [type(m) for m in update["messages"]] == [AIMessage]
    assert update["messages"][0].content == SENTIMENT_TEXT
    assert [call["kind"] for call in book.calls] == ["structured"]
    assert book.bindings[-1]["schema"] == "SentimentReport"


def test_free_text_fallback_is_a_miss(monkeypatch):
    """No code-rendered header: the wrapper logs HEADER_UNPARSED, which the validator reads as
    the evidence warning SENTIMENT_ANALYST_MISS (P2-13); the prose stays the report (R-15)."""
    update, book = _run(monkeypatch, {"structured": "fail", "text": "Plain sentiment prose."})
    assert update["sentiment_report"] == "Plain sentiment prose."
    assert update["swing_llm_log"] == _log(3, "HEADER_UNPARSED")
    assert [call["kind"] for call in book.calls] == ["structured", "structured", "chat"]
    assert C.SENTIMENT_ANALYST_MISS not in json.dumps(update["swing_llm_log"])


def test_free_text_with_an_out_of_range_score_is_a_miss(monkeypatch):
    """Final review M3: a free-text fallback that mimics the header with a score the schema
    could never validate (99/10) is HEADER_UNPARSED, not a parsed sentiment."""
    mimic = "**Overall Sentiment:** **Bullish** (Score: 99/10)\n**Confidence:** High\n\nprose"
    update, _ = _run(monkeypatch, {"structured": "fail", "text": mimic})
    assert update["sentiment_report"] == mimic
    assert update["swing_llm_log"] == _log(3, "HEADER_UNPARSED")


def test_korean_free_text_is_a_header_miss(monkeypatch):
    state = quant_state()
    with run_config({"output_language": "Korean"}):
        korean, book = _run(monkeypatch, {"structured": "fail", "text": KOREAN_PROSE},
                            state=state)
        structured, _ = _run(monkeypatch, {"structured": SENTIMENT_OK}, state=state)
    system = book.prompts(C.ROLE_SENTIMENT)[0][0]
    assert system[0] == "system" and "Write your entire response in Korean." in system[1]
    assert korean["sentiment_report"] == KOREAN_PROSE
    assert korean["swing_llm_log"] == _log(3, "HEADER_UNPARSED")
    assert sentiment_header({**state, **korean}) == "Sentiment: not parsed"
    assert structured["swing_llm_log"] == _log(1, None)
    assert sentiment_header({**state, **structured}) == (
        "Sentiment: Mildly Bullish 6.2/10, confidence medium"
    )


def test_historical_stub_is_not_a_miss(monkeypatch):
    state = {**quant_state(), "swing_flags": C.RunFlags("off", historical=True).to_state()}
    update, book = _run(monkeypatch, {"structured": SENTIMENT_OK}, state=state)
    assert update == {"sentiment_report": SENTIMENT_STUB_TEXT, "swing_llm_log": _log(0, None)}
    assert "messages" not in update and book.calls == []
    assert SENTIMENT_STUB_TEXT == (
        "(Sentiment not available for historical runs: its sources are not point-in-time.)"
    )
    assert sentiment_header({**state, **update}) == "Sentiment: not available (historical run)"


def test_wrapper_never_raises(monkeypatch):
    update, _ = _run(monkeypatch, {"structured": "raise", "text": "raise"})
    assert update == {"messages": [], "sentiment_report": "", "swing_llm_log": _log(2, "LLM_ERROR")}


def test_sentiment_is_counted_but_never_blocked(monkeypatch):
    update, book = _run(monkeypatch, {"structured": SENTIMENT_OK}, cap=0)
    assert len(book.calls) == 1
    assert update["swing_llm_log"] == _log(1, None)
    assert update["sentiment_report"] == SENTIMENT_TEXT


def test_reused_node_reads_only_swing_state_keys(monkeypatch):
    book = install_fake_llm(monkeypatch, {C.ROLE_SENTIMENT: {"structured": SENTIMENT_OK}})
    view = Recording(quant_state())
    out = create_sentiment_analyst(book.llm(role=C.ROLE_SENTIMENT))(view)
    assert view.read <= set(C.SWING_STATE_KEYS)
    assert {"company_of_interest", "trade_date", "instrument_context", "messages"} <= view.read
    assert set(out) == {"messages", "sentiment_report"}
