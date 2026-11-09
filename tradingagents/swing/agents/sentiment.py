"""Swing Sentiment Analyst (spec §4.4.3): the long-term sentiment node, reused unmodified.

``create_sentiment_analyst`` runs inside this wrapper, which does what the reused node cannot:
it counts the node's requests (auto-tool call, re-ask and the node's own free-text retry, at
most 3, counted against the run cap but never blocked by it, §4.2), marks a report without the
code-rendered header as ``HEADER_UNPARSED`` (the validator turns that into
``SENTIMENT_ANALYST_MISS``, a degrading evidence warning), names an exception it turns into
``LLM_ERROR`` on stderr (``llm.report_error``) and swaps in a fixed stub on
``--historical`` runs, whose sources are not point-in-time. The stub is not a miss and makes
no call; ``SENTIMENT_NOT_PIT`` is the validator's warning, not this node's (ruling R-13).
This is the only swing module that imports ``tradingagents.agents.analysts``.
The model handed to the reused node is wrapped in ``OneAnswerModel``: a reply that calls the
schema tool twice is refused, so the node falls back to free text and the run sees a sentiment
miss (never the first of two answers).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.runnables import Runnable, RunnableLambda

from tradingagents.agents.analysts.sentiment_analyst import create_sentiment_analyst
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import (
    MISS_HEADER_UNPARSED,
    MISS_LLM_ERROR,
    SwingCallCounter,
    llm_log_entry,
    report_error,
    schema_tool_calls,
    trace_raw,
)
from tradingagents.swing.agents.prompts import parse_sentiment_header

SENTIMENT_STUB_TEXT = (
    "(Sentiment not available for historical runs: its sources are not point-in-time.)"
)


class OneAnswerModel:
    """The model the reused node sees (R-60): one schema answer per reply, or none."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Runnable:
        inner = self._llm.with_structured_output(schema, include_raw=True)

        def answer(value: Any, config: Any = None) -> Any:
            out = inner.invoke(value, config=config)
            if out.get("parsed") is None:
                raise out.get("parsing_error") or ValueError("no parsed sentiment")
            if schema_tool_calls(out.get("raw"), schema) > 1:
                raise ValueError("two sentiment answers in one reply")
            return out["parsed"]

        return RunnableLambda(answer)

    def __getattr__(self, name: str) -> Any:
        # Only called for a name the proxy lacks: never forward ``_llm`` itself or a dunder, so
        # an instance made without ``__init__`` (``copy``, ``pickle``) raises AttributeError
        # instead of recursing.
        if name == "_llm" or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._llm, name)


def make_sentiment_node(
    llm: Any, counter: SwingCallCounter
) -> Callable[[Mapping[str, Any]], dict]:
    inner = create_sentiment_analyst(OneAnswerModel(llm))

    def sentiment_node(state: Mapping[str, Any]) -> dict:
        if state["swing_flags"]["historical"]:
            return {
                "sentiment_report": SENTIMENT_STUB_TEXT,
                "swing_llm_log": [llm_log_entry(C.ROLE_SENTIMENT, 0, None)],
            }
        before = counter.requests
        failed = False
        try:
            out = inner(state)
            report = str(out.get("sentiment_report") or "")
            messages = list(out.get("messages") or [])
            miss = None if parse_sentiment_header(report) else MISS_HEADER_UNPARSED
        except Exception as exc:  # a node never raises (ruling R-24): the validator reads a miss
            failed = True
            report, messages, miss = "", [], MISS_LLM_ERROR
            report_error(state, C.ROLE_SENTIMENT, miss, exc)
        if not failed:  # no raw header for a reply that never came (N-2)
            trace_raw(state, C.ROLE_SENTIMENT, report)
        return {
            "messages": messages,
            "sentiment_report": report,
            "swing_llm_log": [
                llm_log_entry(C.ROLE_SENTIMENT, counter.requests - before, miss)
            ],
        }

    return sentiment_node
