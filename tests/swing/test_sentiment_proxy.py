"""P3-02: the reused sentiment node never takes the first of two schema answers (ruling R-60).

``make_sentiment_node`` hands ``create_sentiment_analyst`` a ``OneAnswerModel``: one schema
call passes through unchanged, a reply that calls the schema tool twice is refused, so the
long-term node falls back to free text and the run sees a sentiment miss (degraded, reduced).
"""

from __future__ import annotations

import copy
import pickle

from tests.swing._fake_llm import SENTIMENT_OK, install_fake_llm, roles_with, run_node
from tests.swing._llm_states import KR_SENTIMENT_DOUBLE_CALL_PLAN_ID, SENTIMENT_TEXT, quant_state
from tests.swing.test_entry_graph import LIVE_ENTRY, _log_entry, _outcome, _plan, _run
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.sentiment import OneAnswerModel, make_sentiment_node

TWO = {"structured": {"tool_calls": [SENTIMENT_OK, SENTIMENT_OK]}, "text": "Plain prose."}


def _node(monkeypatch, script):
    book = install_fake_llm(monkeypatch, {C.ROLE_SENTIMENT: script})
    counter = SwingCallCounter(cap=16)
    node = make_sentiment_node(book.llm(role=C.ROLE_SENTIMENT), counter)
    return book, run_node(node, quant_state(), counter)


def test_one_answer_passes_through(monkeypatch):
    book, update = _node(monkeypatch, {"structured": SENTIMENT_OK})
    assert update["sentiment_report"] == SENTIMENT_TEXT
    assert update["swing_llm_log"] == [
        {"role": "swing_sentiment_analyst", "requests": 1, "miss_code": None}
    ]
    assert book.bindings[-1]["schema"] == "SentimentReport"
    assert book.bindings[-1]["include_raw"] is True


def test_two_schema_calls_are_a_sentiment_miss(monkeypatch):
    book, update = _node(monkeypatch, TWO)
    assert update["sentiment_report"] == "Plain prose."
    assert update["swing_llm_log"] == [
        {"role": "swing_sentiment_analyst", "requests": 2, "miss_code": "HEADER_UNPARSED"}
    ]
    assert [c["kind"] for c in book.calls] == ["structured", "chat"]


def test_two_schema_calls_degrade_the_enter(monkeypatch):
    final, _book = _run(monkeypatch, roles_with({C.ROLE_SENTIMENT: TWO}), flags=LIVE_ENTRY)
    p = _plan(final)
    assert _outcome(final) == ("ENTER", "PM", [])
    assert p["warnings"] == ["SENTIMENT_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["degraded"] is True
    assert p["sizing"]["tier"] == "reduced" and p["sizing"]["risk_bps_of_sleeve"] == 25
    assert p["plan_id"] == KR_SENTIMENT_DOUBLE_CALL_PLAN_ID
    assert _log_entry(final, C.ROLE_SENTIMENT) == {
        "role": "swing_sentiment_analyst", "requests": 2, "miss_code": "HEADER_UNPARSED"
    }


def test_a_parse_failure_still_falls_back_as_before(monkeypatch):
    book, update = _node(monkeypatch, {"structured": "fail", "text": "Plain."})
    assert update["swing_llm_log"][0]["requests"] == 3
    assert update["swing_llm_log"][0]["miss_code"] == "HEADER_UNPARSED"
    assert [c["kind"] for c in book.calls] == ["structured", "structured", "chat"]


def test_the_proxy_forwards_every_other_attribute(monkeypatch):
    book = install_fake_llm(monkeypatch, {C.ROLE_SENTIMENT: {"text": "hello there"}})
    proxy = OneAnswerModel(book.llm(role=C.ROLE_SENTIMENT))
    assert proxy.model_name == "claude-sonnet-5-5"
    assert proxy.invoke("hi").content == "hello there"
    # a copy is built without __init__: the guard answers its dunder probes (no recursion)
    assert copy.copy(proxy).model_name == "claude-sonnet-5-5"
    assert not hasattr(OneAnswerModel.__new__(OneAnswerModel), "model_name")


class PlainModel:
    """A small deep-copyable, picklable stand-in for a chat model (the scripted one holds a
    lock); its own ``__deepcopy__`` is what a forwarded dunder probe would reach."""

    def __init__(self, name: str = "plain") -> None:
        self.model_name = name

    def __deepcopy__(self, memo: dict) -> PlainModel:
        return PlainModel(self.model_name)

    def __reduce__(self):
        return (PlainModel, (self.model_name,))


def test_deepcopy_and_pickle_keep_the_one_answer_wrapper():
    """Final review M8: the ``__getattr__`` dunder guard keeps ``copy.deepcopy`` and ``pickle``
    on the proxy; a forwarded ``__deepcopy__`` / ``__reduce_ex__`` would hand back the bare
    model, which takes the first of two schema answers again. Break: guard ``_llm`` only."""
    proxy = OneAnswerModel(PlainModel("m"))
    deep = copy.deepcopy(proxy)
    assert type(deep) is OneAnswerModel and type(deep._llm) is PlainModel
    assert deep._llm is not proxy._llm and deep.model_name == "m"
    again = pickle.loads(pickle.dumps(proxy))
    assert type(again) is OneAnswerModel and again.model_name == "m"
