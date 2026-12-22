"""Swing LLM call helpers and the per-run request counter (spec §4.2).

``invoke_structured_or_none`` makes one structured call through the fork's auto-tool path
(``auto_tool_structured_output``: the schema as the only tool, one re-ask after a prose reply)
around ``SingleCallTools``, which binds ``tool_choice`` ``{"type": "auto",
"disable_parallel_tool_use": True}`` so a reply carries at most one schema call (design
2026-10-22 §4.1). A single call that fails validation is asked once more through
``reask_once`` with a code-built correction (§4.2); a node makes at most 2 requests on every
path. It never falls back to free text: a judgement node gets a validated pick or a miss code,
and ``StructuredResult.detail`` holds the code-built facts of a miss or a re-ask (no model
text). ``invoke_plain`` is the debaters' single plain call. Both check the run's request budget
before calling and report how many requests the call made.

``SwingCallCounter`` counts every chat-model request of one run. The graph passes it only
through the invoke config, so it sees exactly that run's requests, each attributed to the swing
role of the LangGraph node that made it.

The miss codes below are diagnostics (``swing_llm_log``, the store record's ``llm.misses``,
``SWING_STATS``), not contract vocabulary: plans carry only ``<ROLE>_MISS`` and
``C.LLM_BUDGET_EXCEEDED``. This module never imports ``cli`` (§4.2).

A judgement node whose pick fails its ``check`` with ``gaps`` (the CIO memo's coverage check)
is asked once more the same way, naming only the missing sources (``memo_correction``), when
the first call made one request and the budget allows (§4.2); the re-asked pick is the node's
answer, whatever its decision.

A node that turns an exception into a miss names it on stderr through ``report_error`` (final
review F2/F4): ``[swing error] <role or node>: <code> <ExceptionType>``, plus the escaped,
truncated exception message from ``--trace 1`` on. The swing LLM nodes, the sentiment wrapper,
the debaters and the Risk Gate share it; the fail-closed outcome is unchanged. A structured
node's model miss (no exception) gets ``report_miss``'s code-built line instead, ``[swing error]
<role>: <miss_summary>`` at every trace level; its ``detail`` rides in the node's log entry, the
record's ``llm.misses`` (``llm.reasks`` for an answer after a re-ask) and ``SWING_STATS``.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ValidationError

from tradingagents.llm_clients.base_client import normalize_content
from tradingagents.llm_clients.claude_structured import (
    ANSWER_THROUGH_TOOL,
    auto_tool_structured_output,
)
from tradingagents.swing import contract as C
from tradingagents.swing.agents.miss_detail import (
    memo_correction,
    reply_facts,
    schema_tool_calls,  # noqa: F401 -- re-exported for sentiment.py (its wrapped reply's count)
    validation_correction,
    validation_errors,
)

MISS_LLM_ERROR = "LLM_ERROR"
MISS_NO_TOOL_CALL = "NO_TOOL_CALL"
MISS_SCHEMA_INVALID = "SCHEMA_INVALID"
MISS_CUT_SHORT = "CUT_SHORT"
MISS_EMPTY_TEXT = "EMPTY_TEXT"
MISS_HEADER_UNPARSED = "HEADER_UNPARSED"
MISS_CODES = (MISS_LLM_ERROR, MISS_NO_TOOL_CALL, MISS_SCHEMA_INVALID, MISS_CUT_SHORT,
              MISS_EMPTY_TEXT, MISS_HEADER_UNPARSED, C.LLM_BUDGET_EXCEEDED)
# The stop reasons auto_tool_structured_output does not re-ask (claude_structured.py:54).
CUT_SHORT_STOP_REASONS = ("max_tokens", "refusal")
UNATTRIBUTED_ROLE = "unattributed"
MISS_REPORT = "(no valid structured answer from this node: {miss_code})"
RAW_TRACE_PREFIX = "[swing raw] "
_RAW_TRACE_INDENT = "  "
ERROR_TRACE_PREFIX = "[swing error] "
ERROR_MESSAGE_MAX_CHARS = 200
_UNPRINTABLE_MESSAGE = "<the exception message could not be read>"
# One schema call per reply (design §4.1); copied per use, as the provider may edit it.
SINGLE_CALL_TOOL_CHOICE: dict = {"type": "auto", "disable_parallel_tool_use": True}
# Models whose API rejects disable_parallel_tool_use; they keep plain "auto" (none known).
PARALLEL_OFF_REJECTED_MODELS: frozenset[str] = frozenset()
# StructuredResult.detail values (design §4.4; ruling R6 names the keys)
_REASK_VALIDATION = "validation"
_REASK_MEMO = "memo"
_REASK_NO_CALL = "no_call"
_SKIPPED_BUDGET = "budget"


@dataclass(frozen=True)
class StructuredResult:
    """One structured call: the validated pick or ``None`` with a miss code."""

    obj: BaseModel | None
    raw_text: str
    miss_code: str | None
    requests: int = 0  # counter delta during this call (2 after a re-ask)
    # the exception behind an LLM_ERROR miss (a diagnostic for report_error), else None; never
    # a ValidationError, whose message carries the model's input (ruling R5)
    error: BaseException | None = field(default=None, compare=False, repr=False)
    # code-built facts of a miss or a re-ask (schema_calls, stop_reason, output_tokens, errors,
    # memo_gaps, reask, reask_skipped); None for a first-reply success and for LLM_ERROR /
    # budget (R1), except that a validation or memo re-ask that raises keeps its {"reask": ...}
    detail: dict | None = field(default=None, compare=False)
    # the schema-call args of the first and the re-ask reply, for --trace 2 only
    tool_args: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class PlainResult:
    """One plain call: the stripped text, or ``""`` with a miss code."""

    text: str
    miss_code: str | None
    requests: int = 0
    error: BaseException | None = field(default=None, compare=False, repr=False)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class SwingCallCounter(BaseCallbackHandler):
    """Counts every chat-model request of one run (spec §4.2); never raises.

    ``on_chat_model_start`` fires once per request, the auto-tool re-ask included; the role is
    ``C.SWING_NODE_ROLES[metadata["langgraph_node"]]``, else ``UNATTRIBUTED_ROLE``. Tokens are
    the ``usage_metadata`` totals of every reply.
    """

    raise_error = False

    def __init__(self, cap: int) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._cap = int(cap)
        self.requests = 0
        self.by_role: dict[str, int] = {}
        self.input_tokens = 0
        self.output_tokens = 0

    @property
    def cap(self) -> int:
        return self._cap

    def reset(self, *, cap: int) -> None:
        with self._lock:
            self._cap = int(cap)
            self.requests = 0
            self.by_role = {}
            self.input_tokens = 0
            self.output_tokens = 0

    def exhausted(self) -> bool:
        with self._lock:
            return self.requests >= self._cap

    def on_chat_model_start(
        self,
        serialized: Any,
        messages: Any,
        *,
        run_id: Any,
        parent_run_id: Any = None,
        tags: Any = None,
        metadata: dict | None = None,
        **kwargs: Any,
    ) -> None:
        node = metadata.get("langgraph_node") if isinstance(metadata, Mapping) else None
        role = UNATTRIBUTED_ROLE
        if isinstance(node, str):
            role = C.SWING_NODE_ROLES.get(node, UNATTRIBUTED_ROLE)
        with self._lock:
            self.requests += 1
            self.by_role[role] = self.by_role.get(role, 0) + 1

    def on_llm_end(
        self, response: Any, *, run_id: Any, parent_run_id: Any = None, **kwargs: Any
    ) -> None:
        tokens_in = tokens_out = 0
        try:
            for generations in getattr(response, "generations", None) or []:
                for generation in generations or []:
                    message = getattr(generation, "message", None)
                    usage = getattr(message, "usage_metadata", None)
                    if isinstance(usage, Mapping):
                        tokens_in += _int(usage.get("input_tokens"))
                        tokens_out += _int(usage.get("output_tokens"))
        except Exception:  # noqa: BLE001 — token totals are best effort, never a failure
            return
        with self._lock:
            self.input_tokens += tokens_in
            self.output_tokens += tokens_out

    def stats(self) -> dict:
        with self._lock:
            return {
                "requests": self.requests,
                "cap": self._cap,
                "by_role": dict(sorted(self.by_role.items())),
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            }


def _cut_short(reply: Any) -> bool:
    """The reply stopped at max_tokens or refusal: whatever it carries is not an answer."""
    metadata = getattr(reply, "response_metadata", None)
    stop = metadata.get("stop_reason") if isinstance(metadata, Mapping) else None
    return stop in CUT_SHORT_STOP_REASONS


class SingleCallTools:
    """``llm`` with ``bind_tools`` binding ``SINGLE_CALL_TOOL_CHOICE`` in place of ``"auto"``.

    ``auto_tool_structured_output`` binds ``tool_choice="auto"``; this adapter makes that one
    schema call per reply, unless the model is in ``PARALLEL_OFF_REJECTED_MODELS``. Any other
    ``tool_choice`` passes unchanged.
    """

    def __init__(self, llm: Any) -> None:
        self._llm = llm

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
        # ``model_name`` (the Vertex client) or ``model`` (the direct Anthropic client).
        name = getattr(self._llm, "model_name", None) or getattr(self._llm, "model", None)
        if tool_choice == "auto" and name not in PARALLEL_OFF_REJECTED_MODELS:
            tool_choice = dict(SINGLE_CALL_TOOL_CHOICE)
        return self._llm.bind_tools(tools, tool_choice=tool_choice, **kwargs)


def _tool_name(schema: type[BaseModel]) -> str:
    return convert_to_openai_tool(schema)["function"]["name"]


def _schema_call_args(raw: Any, schema: type[BaseModel]) -> list:
    """The ``args`` of every call of ``schema``'s tool in ``raw``, in order."""
    name = _tool_name(schema)
    calls = getattr(raw, "tool_calls", None) or []
    return [call.get("args") for call in calls
            if isinstance(call, Mapping) and call.get("name") == name]


def _reply_text(raw: Any) -> str:
    content = getattr(raw, "content", None)
    return content if isinstance(content, str) else ""


def judge_reply(
    raw: Any, schema: type[BaseModel]
) -> tuple[BaseModel | None, str | None, ValidationError | None]:
    """``(pick, miss_code, validation error)`` of one reply, the only miss classifier.

    In order: a reply stopped at max_tokens/refusal is ``MISS_CUT_SHORT``; no call of the
    schema tool (prose, nothing, another tool) is ``MISS_NO_TOOL_CALL``; more than one is an
    ambiguous judgement and ``MISS_SCHEMA_INVALID`` (final review F1); else the one call's
    args are validated: the pick, or ``MISS_SCHEMA_INVALID`` with the ``ValidationError``.
    """
    if _cut_short(raw):
        return None, MISS_CUT_SHORT, None
    calls = _schema_call_args(raw, schema)
    if not calls:
        return None, MISS_NO_TOOL_CALL, None
    if len(calls) > 1:
        return None, MISS_SCHEMA_INVALID, None
    try:
        return schema.model_validate(calls[0]), None, None
    except ValidationError as exc:
        return None, MISS_SCHEMA_INVALID, exc


def reask_once(
    llm: Any,
    schema: type[BaseModel],
    messages: list,
    correction: str,
    *,
    config: dict | None = None,
) -> Any:
    """Exactly one more request, bound as the first: the original messages, the
    answer-through-the-tool line and ``correction`` (ruling R10: the previous reply is never
    replayed). Returns the raw reply; a provider error raises."""
    bound = SingleCallTools(llm).bind_tools([schema], tool_choice="auto")
    request = [*messages, HumanMessage(ANSWER_THROUGH_TOOL.format(name=_tool_name(schema))),
               HumanMessage(correction)]
    return normalize_content(bound.invoke(request, config=config))


def _miss_detail(facts: Mapping[str, Any], error: ValidationError | None) -> dict:
    """A miss's ``detail``: the reply facts, plus the ``loc:type`` errors of a failed call."""
    detail = dict(facts)
    if error is not None:
        detail["errors"] = validation_errors(error)
    return detail


def invoke_structured_or_none(
    llm: Any,
    schema: type[BaseModel],
    messages: list,
    *,
    role: str,
    counter: SwingCallCounter,
    config: dict | None = None,
) -> StructuredResult:
    """One structured call, never a free-text retry (spec §4.2), at most 2 requests.

    The budget is checked first (``C.LLM_BUDGET_EXCEEDED``, no request); a provider error is
    ``MISS_LLM_ERROR`` (the exception kept in ``error``); the reply is classified by
    ``judge_reply``. A single schema call that fails validation, in a first reply the helper
    did not re-ask, is asked once more (``reask_once``) when the budget allows; a reply with
    two calls, prose, nothing or a cut-short stop is never re-asked here. ``detail`` holds the
    code-built facts of the miss or the re-ask. ``role`` names the caller for diagnostics; the
    counter attributes requests itself.
    """
    if counter.exhausted():
        return StructuredResult(None, "", C.LLM_BUDGET_EXCEEDED, 0)
    before = counter.requests
    try:
        out = auto_tool_structured_output(SingleCallTools(llm), schema, include_raw=True).invoke(
            messages, config=config)
    except Exception as exc:  # noqa: BLE001 — 429 / network / 400 after the SDK's own retries
        return StructuredResult(None, "", MISS_LLM_ERROR, counter.requests - before, exc)
    requests = counter.requests - before
    if not isinstance(out, Mapping):
        return StructuredResult(None, "", MISS_NO_TOOL_CALL, requests)
    raw = out.get("raw")
    raw_text = _reply_text(raw)
    tool_args = tuple(_schema_call_args(raw, schema))
    facts = reply_facts(raw, schema)
    helper_reasked = requests == 2
    obj, miss_code, error = judge_reply(raw, schema)
    if obj is not None:
        detail = None
        if helper_reasked:
            detail = {"reask": {"kind": _REASK_NO_CALL, "stop_reason": facts["stop_reason"],
                                "output_tokens": facts["output_tokens"]}}
        return StructuredResult(obj, raw_text, None, requests, detail=detail,
                                tool_args=tool_args)
    detail = _miss_detail(facts, error)
    if helper_reasked:
        detail["reask"] = {"kind": _REASK_NO_CALL}
    if not (miss_code == MISS_SCHEMA_INVALID and facts["schema_calls"] == 1 and requests == 1
            and isinstance(error, ValidationError)):
        return StructuredResult(None, raw_text, miss_code, requests, detail=detail,
                                tool_args=tool_args)
    if counter.exhausted():
        detail["reask_skipped"] = _SKIPPED_BUDGET
        return StructuredResult(None, raw_text, miss_code, requests, detail=detail,
                                tool_args=tool_args)
    reask = {"kind": _REASK_VALIDATION, "first": detail}
    correction = validation_correction(schema, error, name=_tool_name(schema))
    try:
        raw2 = reask_once(llm, schema, messages, correction, config=config)
    except Exception as exc:  # noqa: BLE001 — a provider error on the re-ask (ruling R1)
        return StructuredResult(None, "", MISS_LLM_ERROR, counter.requests - before, exc,
                                detail={"reask": reask}, tool_args=tool_args)
    requests = counter.requests - before
    tool_args += tuple(_schema_call_args(raw2, schema))
    obj, miss_code, error = judge_reply(raw2, schema)
    if obj is not None:
        return StructuredResult(obj, _reply_text(raw2), None, requests,
                                detail={"reask": reask}, tool_args=tool_args)
    return StructuredResult(None, _reply_text(raw2), miss_code, requests,
                            detail={**_miss_detail(reply_facts(raw2, schema), error),
                                    "reask": reask},
                            tool_args=tool_args)


def invoke_plain(
    llm: Any,
    messages: list,
    *,
    role: str,
    counter: SwingCallCounter,
    config: dict | None = None,
) -> PlainResult:
    """One plain call (the debaters): stripped text, or ``""`` with a miss code.

    A reply stopped at max_tokens/refusal is ``MISS_CUT_SHORT`` even when it carries partial
    text, as for a structured call (``judge_reply``): a truncated argument is not an argument.
    """
    if counter.exhausted():
        return PlainResult("", C.LLM_BUDGET_EXCEEDED, 0)
    before = counter.requests
    try:
        reply = llm.invoke(messages, config=config)
    except Exception as exc:  # noqa: BLE001 — provider errors after the SDK's own retries
        return PlainResult("", MISS_LLM_ERROR, counter.requests - before, exc)
    requests = counter.requests - before
    if _cut_short(reply):
        return PlainResult("", MISS_CUT_SHORT, requests)
    content = getattr(reply, "content", None)
    text = content.strip() if isinstance(content, str) else ""
    if not text:
        return PlainResult("", MISS_EMPTY_TEXT, requests)
    return PlainResult(text, None, requests)


def llm_log_entry(role: str, requests: int, miss_code: str | None,
                  detail: dict | None = None) -> dict:
    """One ``swing_llm_log`` entry: ``{"role", "requests", "miss_code"}``, plus the code-built
    ``"detail"`` of a miss or a re-ask (design §4.4) only when there is one."""
    entry = {"role": role, "requests": requests, "miss_code": miss_code}
    if detail is not None:
        entry["detail"] = detail
    return entry


def llm_misses(log: Sequence[Mapping[str, Any]]) -> list[dict]:
    """``[{"role", "miss_code"}]`` (plus the entry's ``"detail"`` when it has one) for every log
    entry with a miss, in log order."""
    misses = []
    for entry in log:
        if not entry.get("miss_code"):
            continue
        miss = {"role": entry["role"], "miss_code": entry["miss_code"]}
        if entry.get("detail") is not None:
            miss["detail"] = entry["detail"]
        misses.append(miss)
    return misses


def llm_reasks(log: Sequence[Mapping[str, Any]]) -> list[dict]:
    """``[{"role", "detail"}]`` for every entry answered after a re-ask: no miss, a detail."""
    return [
        {"role": entry["role"], "detail": entry["detail"]}
        for entry in log
        if not entry.get("miss_code") and entry.get("detail") is not None
    ]


def llm_record(log: Sequence[Mapping[str, Any]], counter: SwingCallCounter) -> dict:
    """The store record's ``llm``: ``{"requests", "misses"}`` (ruling R-38), plus ``"reasks"``
    only when a node answered after a re-ask, so a clean record keeps its shape."""
    record = {"requests": counter.requests, "misses": llm_misses(log)}
    reasks = llm_reasks(log)
    if reasks:
        record["reasks"] = reasks
    return record


def llm_stats(log: Sequence[Mapping[str, Any]], counter: SwingCallCounter) -> dict:
    """``SWING_STATS.llm``: the record plus ``cap``, ``by_role`` and the token totals."""
    extra = {key: value for key, value in counter.stats().items() if key != "requests"}
    return {**llm_record(log, counter), **extra}


def miss_report(miss_code: str) -> str:
    """The fixed report of a node without a valid answer (ruling R-34: never the raw prose)."""
    return MISS_REPORT.format(miss_code=miss_code)


def trace_level(state: Mapping[str, Any]) -> int:
    """The run's ``--trace`` level from ``state["swing_flags"]``; 0 when unreadable."""
    flags = state.get("swing_flags") if isinstance(state, Mapping) else None
    try:
        return int((flags if isinstance(flags, Mapping) else {}).get("trace") or 0)
    except (TypeError, ValueError):
        return 0


def trace_raw(state: Mapping[str, Any], role: str, text: str,
              tool_args: Sequence[Mapping[str, Any]] = ()) -> None:
    """At ``--trace 2`` write a model's raw text to stderr under a ``[swing raw] <role>`` line,
    then each schema-call argument as sorted JSON (ruling R7).

    Every text line and every ``str.splitlines`` piece of each JSON string is indented
    (``ensure_ascii=False`` leaves U+2028, U+2029 and U+0085 unescaped), so model text can never
    put a line on stderr that opens with a contract prefix (``SWING_STATS: ``, ``SWING_TIMEOUT``
    …). Best effort: a stderr that refuses the write never turns a node's answer into a miss.
    """
    if trace_level(state) < 2:
        return
    try:
        pieces = str(text).splitlines()
        for args in tool_args:
            pieces += json.dumps(args, ensure_ascii=False, sort_keys=True,
                                 default=str).splitlines()
        body = "".join(f"{_RAW_TRACE_INDENT}{piece}\n" for piece in pieces)
        sys.stderr.write(f"{RAW_TRACE_PREFIX}{role}\n{body}")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — a trace is a diagnostic, never a failure
        return


def escape_diagnostic(text: str, limit: int = ERROR_MESSAGE_MAX_CHARS) -> str:
    """``text`` as part of one stderr line: every character ``str.isprintable`` rejects (each
    ``str.splitlines`` boundary, every other control character, a lone surrogate) becomes its
    backslash escape, and the result is cut on whole escapes to at most ``limit`` characters
    (the last one ``…``)."""
    pieces = [
        ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text
    ]
    out = "".join(pieces)
    if len(out) <= limit:
        return out
    kept: list[str] = []
    size = 0
    for piece in pieces:
        if size + len(piece) > limit - 1:
            break
        kept.append(piece)
        size += len(piece)
    return "".join(kept) + "…"


def _exception_message(exc: BaseException) -> str:
    try:
        return str(exc)
    except Exception:  # noqa: BLE001 — a broken __str__ is still reported by its type
        return _UNPRINTABLE_MESSAGE


def report_error(state: Mapping[str, Any], where: str, code: str, exc: BaseException) -> None:
    """Name the exception a node turned into ``code`` on one stderr line (final review F2/F4).

    ``[swing error] <where>: <code> <ExceptionType>`` always; from ``--trace 1`` on the line
    adds ``: <message>``, escaped and cut by ``escape_diagnostic`` -- a provider message can
    carry a request URL or a project id, and no fetched or model text may open a stderr line
    of its own (``SWING_*``). A diagnostic, not contract: the node's fail-closed result is
    unchanged, and this never raises.
    """
    try:
        line = (f"{ERROR_TRACE_PREFIX}{escape_diagnostic(str(where))}: "
                f"{escape_diagnostic(str(code))} {escape_diagnostic(type(exc).__name__)}")
        if trace_level(state) >= 1:
            line += ": " + escape_diagnostic(_exception_message(exc))
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — a diagnostic never fails the node
        return


def report_result_error(state: Mapping[str, Any], role: str,
                        result: StructuredResult | PlainResult) -> None:
    """``report_error`` for a call result that carries the exception behind its miss."""
    if result.error is not None:
        report_error(state, role, result.miss_code or MISS_LLM_ERROR, result.error)


def miss_summary(miss_code: str, detail: Mapping[str, Any] | None) -> str:
    """The code-built summary of a miss (design §4.4): the miss code, then from ``detail`` the
    ``loc:type`` errors, ``calls=``, ``stop=``, ``gaps=``, ``reask=<kind>`` (ruling R13) and
    ``reask_skipped=``, each only when present, joined by one space."""
    tokens = [str(miss_code)]
    detail = detail if isinstance(detail, Mapping) else {}
    if detail.get("errors"):
        tokens.append(",".join(str(error) for error in detail["errors"]))
    if detail.get("schema_calls") is not None:
        tokens.append(f"calls={detail['schema_calls']}")
    if detail.get("stop_reason"):
        tokens.append(f"stop={detail['stop_reason']}")
    if detail.get("memo_gaps"):
        tokens.append("gaps=" + ",".join(str(gap) for gap in detail["memo_gaps"]))
    reask = detail.get("reask")
    if isinstance(reask, Mapping):
        tokens.append(f"reask={reask.get('kind')}")
    if detail.get("reask_skipped"):
        tokens.append(f"reask_skipped={detail['reask_skipped']}")
    return " ".join(tokens)


def report_miss(state: Mapping[str, Any], role: str, result: StructuredResult) -> None:
    """One stderr line per structured miss (ruling R8): the exception line of a miss with an
    exception (``report_result_error``, unchanged), else for a model miss (``NO_TOOL_CALL``,
    ``SCHEMA_INVALID``, ``CUT_SHORT``) ``[swing error] <role>: <miss_summary>`` at every trace
    level. Every token is code-built (``miss_detail`` keeps only ``loc:type`` errors and a
    ``[a-z_]`` stop reason), so the line carries no model text. A budget stop writes nothing.
    Never raises."""
    if result.error is not None:
        report_result_error(state, role, result)
        return
    if result.miss_code not in (MISS_SCHEMA_INVALID, MISS_NO_TOOL_CALL, MISS_CUT_SHORT):
        return
    try:
        sys.stderr.write(
            f"{ERROR_TRACE_PREFIX}{role}: {miss_summary(result.miss_code, result.detail)}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — a diagnostic never fails the node
        return


def _check_gaps(exc: BaseException) -> list[str]:
    """The code-built gap tokens a failed ``check`` carries (``MemoCoverageError.gaps``)."""
    gaps = getattr(exc, "gaps", None)
    return [str(gap) for gap in gaps] if isinstance(gaps, (list, tuple)) else []


def _after_failed_check(
    llm: Any,
    counter: SwingCallCounter,
    state: Mapping[str, Any],
    *,
    role: str,
    schema: type[BaseModel],
    messages: list,
    check: Callable[[Mapping[str, Any], dict], None],
    first: StructuredResult,
    first_obj: dict,
    exc: BaseException,
    before: int,
) -> tuple[StructuredResult, dict | None]:
    """``(result, obj)`` after ``check`` refused the first pick; never raises (ruling R-24).

    A check exception with ``gaps``, on a first call of one request with budget left, is asked
    once more (``reask_once`` with ``memo_correction``); the second reply is traced, judged and
    checked again, and a pick that passes is the answer whatever its decision (``first_decision``
    records a changed one). Its misses: a ``judge_reply`` miss with no exception, a second check
    failure as ``MISS_SCHEMA_INVALID`` with that exception only (R5), a provider error as
    ``MISS_LLM_ERROR``. Otherwise the first pick is a ``MISS_SCHEMA_INVALID`` miss with ``exc``,
    keeping the helper's ``detail`` (plus ``memo_gaps`` and ``reask_skipped``).
    """
    gaps = _check_gaps(exc)
    if not gaps or first.requests != 1 or counter.exhausted():
        detail = first.detail
        if gaps:
            detail = {**(detail or {}), "memo_gaps": gaps}
            if first.requests == 1:  # only the budget stopped the re-ask
                detail["reask_skipped"] = _SKIPPED_BUDGET
        return StructuredResult(None, first.raw_text, MISS_SCHEMA_INVALID, first.requests, exc,
                                detail=detail, tool_args=first.tool_args), None
    reask = {"kind": _REASK_MEMO, "first": {"memo_gaps": gaps}}
    try:
        raw = reask_once(llm, schema, messages, memo_correction(gaps, name=_tool_name(schema)))
        text, args = _reply_text(raw), tuple(_schema_call_args(raw, schema))
        trace_raw(state, role, text, args)
        pick, miss_code, error = judge_reply(raw, schema)
        facts = reply_facts(raw, schema)
        obj = None if pick is None else pick.model_dump(mode="json")
    except Exception as reask_exc:  # noqa: BLE001 — a provider error on the re-ask (ruling R1)
        return StructuredResult(None, "", MISS_LLM_ERROR, counter.requests - before, reask_exc,
                                detail={"reask": reask}, tool_args=first.tool_args), None
    requests = counter.requests - before
    tool_args = first.tool_args + args
    if obj is None:
        return StructuredResult(None, text, miss_code, requests,
                                detail={**_miss_detail(facts, error), "reask": reask},
                                tool_args=tool_args), None
    try:
        check(state, obj)
    except Exception as again:  # noqa: BLE001 — a failed check is a miss, never a raise (R6)
        detail = dict(facts)
        gaps_again = _check_gaps(again)
        if gaps_again:
            detail["memo_gaps"] = gaps_again
        return StructuredResult(None, text, MISS_SCHEMA_INVALID, requests, again,
                                detail={**detail, "reask": reask}, tool_args=tool_args), None
    if obj.get("decision") != first_obj.get("decision"):
        reask["first_decision"] = first_obj.get("decision")
    return StructuredResult(pick, text, None, requests, detail={"reask": reask},
                            tool_args=tool_args), obj


def run_structured_node(
    llm: Any,
    counter: SwingCallCounter,
    state: Mapping[str, Any],
    *,
    role: str,
    schema: type[BaseModel] | Callable[[Mapping[str, Any]], type[BaseModel]],
    build_messages: Callable[[Mapping[str, Any]], list],
    render: Callable[[dict | None, str | None], str],
    report_key: str,
    obj_key: str,
    check: Callable[[Mapping[str, Any], dict], None] | None = None,
) -> dict:
    """One structured judgement node: the update ``{report_key, obj_key, swing_llm_log}``.

    The schema (a class, or a callable of the state for a per-run menu) and the messages are
    built inside the try, so a bad menu or prompt is a ``MISS_LLM_ERROR`` miss and never an
    exception (ruling R-24: the validator reads the miss); ``report_miss`` names every miss on
    stderr (the exception line, or the code-built summary of a model miss) and the log entry
    carries the result's ``detail``. The raw-text trace (with the schema-call args, ``--trace 2``)
    runs outside the try, so it can never discard a valid pick; it is skipped only when no reply
    came. ``check`` (the CIO memo's coverage check, R6) reads the parsed pick after the trace;
    any exception it raises turns the pick into a ``MISS_SCHEMA_INVALID`` miss that
    ``report_miss`` names by its exception, unless ``_after_failed_check`` re-asks it.
    """
    before = counter.requests
    pick_schema: Any = None
    messages: list = []
    try:
        pick_schema = schema if isinstance(schema, type) else schema(state)
        messages = build_messages(state)
        result = invoke_structured_or_none(
            llm, pick_schema, messages, role=role, counter=counter
        )
        obj = None if result.obj is None else result.obj.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001 — a node never raises (ruling R-24)
        result = StructuredResult(None, "", MISS_LLM_ERROR, counter.requests - before, exc)
        obj = None
    # no raw header for a reply that never came (N-2); a re-ask that raised keeps the first args
    if result.error is None or result.tool_args:
        trace_raw(state, role, result.raw_text, result.tool_args)
    if obj is not None and check is not None:
        try:
            check(state, obj)
        except Exception as exc:  # noqa: BLE001 — a failed check is a miss, never a raise (R6)
            result, obj = _after_failed_check(
                llm, counter, state, role=role, schema=pick_schema, messages=messages,
                check=check, first=result, first_obj=obj, exc=exc, before=before)
    report_miss(state, role, result)
    return {
        report_key: render(obj, result.miss_code),
        obj_key: obj,
        "swing_llm_log": [llm_log_entry(role, result.requests, result.miss_code, result.detail)],
    }
