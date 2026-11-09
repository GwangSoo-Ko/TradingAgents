"""Shared prompt-rule assertions for the swing agent tests (spec §4.1, §4.3).

``assert_swing_prompt`` takes either a ``build_*_messages`` result (``BaseMessage`` objects) or a
prompt recorded by ``LLMBook.prompts(role)`` (``(type, content)`` pairs, where a structured call
also carries the auto-tool instruction as a third human message) and returns the body.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import BaseMessage

from tradingagents.llm_clients.claude_structured import ANSWER_THROUGH_TOOL
from tradingagents.swing.agents.prompts import (
    HORIZON_RULE,
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    NUMBERS_RULE,
    swing_system,
)

LONG_HORIZON_WORDS = ("valuation", "moat", "multi-quarter", "multi-month")
NUMBER_TABLE_REQUESTS = ("markdown table", "summary table", "a table of", "as a table",
                         "in a table")
_TOOL_INSTRUCTION_HEAD = ANSWER_THROUGH_TOOL.split("{name}")[0]


def as_pairs(messages: list) -> list[tuple[str, Any]]:
    """``(type, content)`` for a ``BaseMessage``; a 2-tuple as it is."""
    pairs = []
    for message in messages:
        if isinstance(message, BaseMessage):
            pairs.append((message.type, message.content))
        elif isinstance(message, tuple) and len(message) == 2:
            pairs.append(message)
        else:
            raise AssertionError(f"not a message: {message!r}")
    return pairs


def assert_swing_prompt(messages: list, *, market: str, structured: bool) -> str:
    """The swing prompt rules every agent body follows; returns the body."""
    pairs = as_pairs(messages)
    assert pairs[0][0] == "system", pairs[0][0]
    assert len(pairs) in ((2, 3) if structured else (2,)), [kind for kind, _ in pairs]
    assert [kind for kind, _ in pairs[1:]] == ["human"] * (len(pairs) - 1)
    if len(pairs) == 3:
        assert pairs[2][1].startswith(_TOOL_INSTRUCTION_HEAD), pairs[2][1]
    system, body = pairs[0][1], pairs[1][1]
    assert system == swing_system(market)
    assert NUMBERS_RULE in system
    assert body.endswith(ID_RULE), body[-200:]
    assert (NO_EXTERNAL_TOOLS in body) is structured
    text = (system.replace(HORIZON_RULE, "") + "\n" + body).lower()
    assert [word for word in LONG_HORIZON_WORDS if word in text] == []
    return body


def assert_no_number_table_request(template: str) -> None:
    """An agent template never asks the model for a table of numbers (§4.1)."""
    lowered = template.lower()
    assert [ask for ask in NUMBER_TABLE_REQUESTS if ask in lowered] == []
