"""In-process scripted chat model for the swing LLM tests (P2, ruling R-40).

``install_fake_llm(monkeypatch, roles)`` replaces ``create_llm_client`` where the swing resolver
reaches it (``tradingagents.graph.trading_graph``, which the borrowed ``_build_cached`` calls)
with an ``LLMBook`` factory and stubs the reused sentiment node's sources. Every model the book
builds is a real langchain ``BaseChatModel``: ``invoke``, ``bind``, callbacks and the fork's
``auto_tool_structured_output`` are the real code; only ``_generate`` is scripted.

A call is attributed to the swing role of the running LangGraph node (``langgraph_node`` in the
runnable-config contextvar, through ``C.SWING_NODE_ROLES``), else to the model's own ``role``,
else to ``UNATTRIBUTED_ROLE``. A call that carries a ``tools`` kwarg is ``"structured"`` and is
answered from the role's ``"structured"`` script:

* a dict -- the tool arguments: one call to the bound schema;
* ``{"tool_calls": [args, ...]}`` -- one reply carrying one call to the bound schema per
  element (a model that answers twice in one turn);
* ``{"other_tool": args}`` -- one call to a tool named ``other_tool``, which was never bound;
* ``"fail"`` (the default) -- prose, no tool call (the auto-tool path re-asks once);
* ``"empty"`` -- no text and no call; ``"cut"`` -- stopped at ``max_tokens``;
* ``"refuse"`` -- no call, stopped with ``stop_reason`` ``refusal``;
* ``"raise"`` -- a provider error;
* a list -- consumed by the role's structured-call index, the last element repeating.

Any other call is ``"chat"`` and is answered from ``"text"`` (a string, ``"cut"`` -- partial
text stopped at ``max_tokens``, ``"refuse"`` -- partial text stopped at ``refusal``,
``"raise"`` or a list consumed the same way; default ``"(scripted) <role> plain text"``). Like the real Claude Opus/Sonnet 5.6, a request that
carries a forced ``tool_choice`` is answered with the API's 400 (``FakeBadRequest``); binding one
is not an error, as with the real ``ChatAnthropicVertex``. Every reply carries ``DEFAULT_USAGE``. The scripts below are JSON-native, so the subprocess
scenarios reuse them.
"""

from __future__ import annotations

import copy
import threading
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from tradingagents.llm_clients.claude_structured import auto_tool_structured_output
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import UNATTRIBUTED_ROLE, SwingCallCounter

FORCED_TOOL_CHOICE_ERROR = 'tool_choice: type "tool" and "any" are not supported for this model.'
DEFAULT_USAGE = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
REFUSAL_TEXT = "I can't help with that."
_STRUCTURED = "structured"
_CHAT = "chat"


class FakeBadRequest(RuntimeError):
    """The 400 (invalid_request_error) the real API returns for a forced tool call."""


def current_node() -> str | None:
    """The ``langgraph_node`` of the running LangGraph task, if any."""
    config = var_child_runnable_config.get() or {}
    node = (config.get("metadata") or {}).get("langgraph_node")
    return node if isinstance(node, str) and node else None


def _forces_a_tool(tool_choice: Any) -> bool:
    if tool_choice in (None, "auto", "none"):
        return False
    if isinstance(tool_choice, dict):
        return tool_choice.get("type") in ("tool", "any")
    return True  # "any", or a tool name (LangChain's shorthand for {"type": "tool"})


def _scripted(value: Any, index: int) -> Any:
    if isinstance(value, list):
        return value[min(index, len(value) - 1)] if value else None
    return value


def _message_pair(message: BaseMessage) -> tuple[str, Any]:
    return (message.type, message.content)


def _reply_record(reply: AIMessage) -> dict:
    return {
        "content": reply.content,
        "tool_calls": [{"name": c.get("name"), "args": c.get("args")} for c in reply.tool_calls],
        "stop_reason": (reply.response_metadata or {}).get("stop_reason"),
    }


@dataclass
class LLMBook:
    """Per-test scripts and recordings of every fake model it builds."""

    roles: dict[str, dict] = field(default_factory=dict)
    # {"role", "node", "kind", "schema", "tool_choice", "messages": [(type, content)], "reply"}
    calls: list[dict] = field(default_factory=list)
    # {"provider", "model", "base_url", "kwargs"}
    constructions: list[dict] = field(default_factory=list)
    # with_structured_output (the sentiment wrapper's path, R3):
    # {"schema": name, "include_raw": bool, "parameters": the tool's JSON parameters}
    bindings: list[dict] = field(default_factory=list)
    # every bind_tools call: {"tools": [the bound tools], "tool_choice": as passed}
    tool_bindings: list[dict] = field(default_factory=list)
    _indices: dict = field(default_factory=dict, repr=False)
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    def create_llm_client(
        self, provider: str, model: str | None = None, base_url: Any = None, **kwargs: Any
    ) -> FakeClient:
        with self._lock:
            self.constructions.append(
                {"provider": provider, "model": model, "base_url": base_url,
                 "kwargs": dict(kwargs)}
            )
        return FakeClient(self, model or "", callbacks=kwargs.get("callbacks"))

    def llm(self, *, role: str | None = None,
            model: str = "claude-sonnet-5-6") -> ScriptedChatModel:
        return ScriptedChatModel(book=self, model_name=model, role=role)

    def bound_tool(self, index: int = -1) -> dict:
        """``{"schema": name, "parameters": JSON parameters}`` of the first tool of the
        ``index``-th ``bind_tools`` call."""
        function = convert_to_openai_tool(self.tool_bindings[index]["tools"][0])["function"]
        return {"schema": function["name"],
                "parameters": copy.deepcopy(function["parameters"])}

    def roles_called(self) -> list[str]:
        """One role per recorded request, in call order (a re-asked role appears twice)."""
        return [call["role"] for call in self.calls]

    def prompts(self, role: str) -> list[list[tuple[str, Any]]]:
        """The ``(type, content)`` messages of every request of ``role``, in call order."""
        return [list(call["messages"]) for call in self.calls if call["role"] == role]

    def _next_index(self, role: str, kind: str) -> int:
        with self._lock:
            index = self._indices.get((role, kind), 0)
            self._indices[(role, kind)] = index + 1
        return index

    def _record(self, record: dict) -> None:
        with self._lock:
            self.calls.append(record)


class FakeClient:
    """What the fake ``create_llm_client`` returns (callbacks reach the model, as the real
    clients pass them)."""

    def __init__(self, book: LLMBook, model: str, callbacks: Any = None) -> None:
        self.book = book
        self.model = model
        self.callbacks = callbacks

    def get_llm(self) -> ScriptedChatModel:
        return ScriptedChatModel(book=self.book, model_name=self.model, callbacks=self.callbacks)


class ScriptedChatModel(BaseChatModel):
    """A ``BaseChatModel`` whose replies come from the book's role scripts."""

    book: Any = Field(default=None, exclude=True)
    model_name: str = ""
    role: str | None = None  # used when no langgraph node is running (node-level tests)

    @property
    def _llm_type(self) -> str:
        return "swing-scripted"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name, "role": self.role}

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
        # Any tool_choice binds; a forced one is rejected when the request is sent (_generate).
        self.book.tool_bindings.append({"tools": list(tools), "tool_choice": tool_choice})
        return self.bind(tools=list(tools), tool_choice=tool_choice, **kwargs)

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Any:
        function = convert_to_openai_tool(schema)["function"]
        self.book.bindings.append(
            {"schema": function["name"], "include_raw": include_raw,
             "parameters": copy.deepcopy(function["parameters"])}
        )
        return auto_tool_structured_output(self, schema, include_raw=include_raw)

    def _role(self) -> str:
        node_role = C.SWING_NODE_ROLES.get(current_node() or "")
        return node_role or self.role or UNATTRIBUTED_ROLE

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        role = self._role()
        tools = kwargs.get("tools") or []
        kind = _STRUCTURED if tools else _CHAT
        schema = convert_to_openai_tool(tools[0])["function"]["name"] if tools else None
        index = self.book._next_index(role, kind)
        record: dict[str, Any] = {
            "role": role, "node": current_node(), "kind": kind, "schema": schema,
            "tool_choice": kwargs.get("tool_choice"),
            "messages": [_message_pair(m) for m in messages],
        }
        try:
            if tools and _forces_a_tool(kwargs.get("tool_choice")):
                raise FakeBadRequest(f"Error code: 400 - {FORCED_TOOL_CHOICE_ERROR}")
            script = self.book.roles.get(role) or {}
            if kind == _STRUCTURED:
                reply = self._structured_reply(role, schema, script, index)
            else:
                reply = self._text_reply(role, script, index)
        except Exception as exc:
            record["reply"] = {"raised": f"{type(exc).__name__}: {exc}"}
            self.book._record(record)
            raise
        record["reply"] = _reply_record(reply)
        self.book._record(record)
        return ChatResult(generations=[ChatGeneration(message=reply)])

    def _structured_reply(self, role: str, schema: str, script: Mapping[str, Any],
                          index: int) -> AIMessage:
        spec = _scripted(script.get("structured", "fail"), index)
        if isinstance(spec, dict):
            seq = len(self.book.calls)
            name, calls = schema, [spec]
            if set(spec) == {"tool_calls"}:
                calls = spec["tool_calls"]
            elif set(spec) == {"other_tool"}:
                name, calls = "other_tool", [spec["other_tool"]]
            return AIMessage(
                content="",
                tool_calls=[{"name": name, "args": copy.deepcopy(args),
                             "id": f"toolu_swing_{seq}" + (f"_{n}" if n else ""),
                             "type": "tool_call"}
                            for n, args in enumerate(calls)],
                usage_metadata=dict(DEFAULT_USAGE),
            )
        if spec == "fail":
            return AIMessage(content=f"(scripted) {role} answered in prose",
                             usage_metadata=dict(DEFAULT_USAGE))
        if spec == "empty":
            return AIMessage(content="", usage_metadata=dict(DEFAULT_USAGE))
        if spec == "cut":
            return AIMessage(content="", response_metadata={"stop_reason": "max_tokens"},
                             usage_metadata=dict(DEFAULT_USAGE))
        if spec == "refuse":
            return AIMessage(content="", response_metadata={"stop_reason": "refusal"},
                             usage_metadata=dict(DEFAULT_USAGE))
        if spec == "raise":
            raise RuntimeError(f"scripted provider error ({role})")
        raise ValueError(f"unknown structured script for {role}: {spec!r}")

    def _text_reply(self, role: str, script: Mapping[str, Any], index: int) -> AIMessage:
        spec = _scripted(script.get("text", f"(scripted) {role} plain text"), index)
        if spec == "raise":
            raise RuntimeError(f"scripted provider error ({role})")
        if spec == "cut":
            return AIMessage(content="partial", response_metadata={"stop_reason": "max_tokens"},
                             usage_metadata=dict(DEFAULT_USAGE))
        if spec == "refuse":
            return AIMessage(content=REFUSAL_TEXT, response_metadata={"stop_reason": "refusal"},
                             usage_metadata=dict(DEFAULT_USAGE))
        if not isinstance(spec, str):
            raise ValueError(f"unknown text script for {role}: {spec!r}")
        return AIMessage(content=spec, usage_metadata=dict(DEFAULT_USAGE))


def stub_sentiment_sources(
    monkeypatch,
    *,
    news: str = "(stub news block)",
    stocktwits: str = "<stub stocktwits>",
    reddit: str = "<stub reddit>",
    discussion: str = "",
) -> None:
    """Stub every source the reused sentiment node fetches, at the long-term module (R-41)."""
    from tradingagents.agents.analysts import sentiment_analyst

    monkeypatch.setattr(sentiment_analyst, "get_news",
                        types.SimpleNamespace(func=lambda *args, **kwargs: news))
    monkeypatch.setattr(sentiment_analyst, "jev_screen", lambda *args, **kwargs: None)
    monkeypatch.setattr(sentiment_analyst, "fetch_stocktwits_messages",
                        lambda *args, **kwargs: stocktwits)
    monkeypatch.setattr(sentiment_analyst, "fetch_reddit_posts", lambda *args, **kwargs: reddit)
    monkeypatch.setattr(sentiment_analyst, "_maybe_fetch_kr_discussion",
                        lambda *args, **kwargs: discussion)
    monkeypatch.setattr(sentiment_analyst, "resolve_instrument_identity",
                        lambda *args, **kwargs: {})


def install_fake_llm(monkeypatch, roles: Mapping[str, Mapping[str, Any]]) -> LLMBook:
    """A fresh ``LLMBook`` as ``create_llm_client`` of the swing resolver, sentiment stubbed."""
    book = LLMBook(roles={role: copy.deepcopy(dict(script)) for role, script in roles.items()})
    monkeypatch.setattr("tradingagents.graph.trading_graph.create_llm_client",
                        book.create_llm_client)
    stub_sentiment_sources(monkeypatch)
    return book


def run_node(node: Callable, state: Mapping[str, Any], counter: SwingCallCounter) -> dict:
    """Run one node outside any graph with ``counter`` in the invoke config (no langgraph node)."""
    return RunnableLambda(node).invoke(state, config={"callbacks": [counter]})


SETUP_B1 = {"overall_grade": "B", "preferred_bracket_id": "B1",
            "narrative": "Clean breakout base; B1 keeps the ATR stop under the base."}
SETUP_NONE = {"overall_grade": "no_setup", "preferred_bracket_id": None,
              "narrative": "Nothing tradeable tonight."}
CATALYST_OK = {"catalyst_bias": "supportive", "flow_bias": "accumulation",
               "narrative": "New line start-up; foreign buying."}
SENTIMENT_OK = {"overall_band": "Mildly Bullish", "overall_score": 6.2, "confidence": "medium",
                "narrative": "Retail mood is constructive."}
ADVOCATE_TEXT = "B1 is the bracket: the base is tight and the stop sits under it."
SKEPTIC_TEXT = "The trade survives scrutiny; the remaining risk is a weak open."
TRADER_B1 = {"decision": "PROPOSE", "bracket_id": "B1", "no_trade_reason": None,
             "rationale": "B1 answers the skeptic: structure holds."}
CRITIC_OK = {"verdict": "acceptable", "concern_codes": [],
             "critique": "No execution risk beyond the stop."}
# one objection from each source, the critic's naming gap_risk, so every scripted memo derived
# from PM_ENTER (an ENTER after any refusal, a NO_TRADE after any approval) passes the coverage
# check (ruling P-9)
PM_OBJECTIONS = [
    {"source": "advocate", "issue": "The base is tight.", "response": "It sets the trigger."},
    {"source": "skeptic", "issue": "A weak open.", "response": "The limit caps the chase."},
    {"source": "setup", "issue": "Grade B, one soft input.", "response": "Named and small."},
    {"source": "catalyst", "issue": "A new line start-up.", "response": "Inside the window."},
    {"source": "sentiment", "issue": "Constructive retail mood.", "response": "Not crowded."},
    {"source": "trader", "issue": "B1 is the bracket.", "response": "Taken as named."},
    {"source": "critic", "issue": "gap_risk: a gap over the open.",
     "response": "The limit cancels a gap-up entry."},
]
PM_ENTER = {"decision": "ENTER", "risk_tier": "standard", "reduced_for": [],
            "no_trade_reason": None,
            "decisive_evidence": ("S1 closes in the upper half of its base under the "
                                  "20-session high."),
            "objections": PM_OBJECTIONS,
            "would_be_wrong_if": "A close below the S1 invalidation level after the fill.",
            "thesis": "Breakout over the base; the ATR stop protects a failed break."}
PM_PASS = {**PM_ENTER, "decision": "NO_TRADE", "no_trade_reason": "regime",
           "thesis": "The regime does not support a breakout tonight."}
ENTER_ROLES: dict[str, dict] = {
    C.ROLE_SETUP: {"structured": SETUP_B1},
    C.ROLE_CATALYST: {"structured": CATALYST_OK},
    C.ROLE_SENTIMENT: {"structured": SENTIMENT_OK},
    C.ROLE_ADVOCATE: {"text": ADVOCATE_TEXT},
    C.ROLE_SKEPTIC: {"text": SKEPTIC_TEXT},
    C.ROLE_TRADER: {"structured": TRADER_B1},
    C.ROLE_CRITIC: {"structured": CRITIC_OK},
    C.ROLE_PM: {"structured": PM_ENTER},
}
# A Setup-only script: no_setup is advisory (P4B-1), so a graph run goes on past the Setup and
# every later role answers with the default "fail" (REVIEW [TRADER_MISS]); the quant-only
# scenarios use it as a script no node calls.
SETUP_NONE_ROLES: dict[str, dict] = {C.ROLE_SETUP: {"structured": SETUP_NONE}}


def roles_with(overrides: Mapping[str, Mapping[str, Any]]) -> dict[str, dict]:
    """A deep copy of ``ENTER_ROLES`` with the given roles' scripts replaced whole."""
    roles = copy.deepcopy(ENTER_ROLES)
    for role, script in overrides.items():
        roles[role] = copy.deepcopy(dict(script))
    return roles


# no_setup, then a CIO NO_TRADE: every role runs once (8 requests), NO_TRADE [PM_REGIME]
NO_SETUP_PASS_ROLES = roles_with({C.ROLE_SETUP: {"structured": SETUP_NONE},
                                  C.ROLE_PM: {"structured": PM_PASS}})
