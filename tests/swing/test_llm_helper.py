"""P2-04: the swing structured/plain call helpers, miss classes, budget and request counter
(spec §4.2, §4.5; rulings R-06 to R-12)."""

from __future__ import annotations

from typing import Literal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from pydantic import BaseModel, create_model

from tests.swing._fake_llm import (
    FORCED_TOOL_CHOICE_ERROR,
    REFUSAL_TEXT,
    FakeBadRequest,
    LLMBook,
    run_node,
)
from tradingagents.llm_clients.claude_structured import ANSWER_THROUGH_TOOL
from tradingagents.swing import contract as C
from tradingagents.swing.agents import llm as L
from tradingagents.swing.agents.llm import (
    MISS_CODES,
    SwingCallCounter,
    invoke_plain,
    invoke_structured_or_none,
    llm_log_entry,
    llm_misses,
    llm_reasks,
    llm_record,
    llm_stats,
    miss_report,
    miss_summary,
    trace_raw,
)

ROLE = C.ROLE_TRADER
MESSAGES = [SystemMessage(content="system"), HumanMessage(content="body")]
GOOD = {"decision": "ENTER", "note": "x"}
BAD = {"decision": "MAYBE", "note": "x"}
SINGLE_CALL = {"type": "auto", "disable_parallel_tool_use": True}


class _Pick(BaseModel):
    """A test pick: ENTER or NO_TRADE, written exactly as given."""

    decision: Literal[C.PM_DECISIONS]
    note: str


_IdPick = create_model("_IdPick", __doc__="A two-id pick.",
                       bracket_id=(Literal[("B1", "B2")], ...), note=(str, ...))


def _structured(script, *, schema=_Pick, role: str | None = ROLE, cap: int = 16):
    book = LLMBook(roles={role or L.UNATTRIBUTED_ROLE: {"structured": script}})
    counter = SwingCallCounter(cap=cap)
    result = invoke_structured_or_none(book.llm(role=role), schema, MESSAGES, role=ROLE,
                                       counter=counter, config={"callbacks": [counter]})
    return result, book, counter


def _plain(script, *, cap: int = 16):
    book = LLMBook(roles={ROLE: {"text": script}})
    counter = SwingCallCounter(cap=cap)
    result = invoke_plain(book.llm(role=ROLE), MESSAGES, role=ROLE, counter=counter,
                          config={"callbacks": [counter]})
    return result, book


def test_structured_success_is_one_request():
    result, book, counter = _structured(GOOD)
    assert isinstance(result.obj, _Pick)
    assert result.obj.model_dump() == GOOD
    assert (result.miss_code, result.requests, counter.requests) == (None, 1, 1)
    assert result.detail is None
    assert book.bound_tool()["schema"] == "_Pick"
    assert book.bindings == []  # bound through bind_tools, never with_structured_output
    assert book.bound_tool()["parameters"]["required"] == ["decision", "note"]
    [call] = book.calls
    assert (call["role"], call["kind"], call["schema"], call["tool_choice"]) == (
        ROLE, "structured", "_Pick", SINGLE_CALL)
    assert call["messages"][:2] == [("system", "system"), ("human", "body")]


def test_structured_call_binds_one_schema_call_per_reply():
    _, book, _ = _structured(GOOD)
    assert book.tool_bindings[-1]["tool_choice"] == {"type": "auto",
                                                     "disable_parallel_tool_use": True}
    assert book.calls[0]["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert L.SINGLE_CALL_TOOL_CHOICE == SINGLE_CALL
    assert isinstance(L.PARALLEL_OFF_REJECTED_MODELS, frozenset)
    assert not L.PARALLEL_OFF_REJECTED_MODELS  # empty unless a model rejects the option
    _, book, _ = _structured(["fail", GOOD])  # the helper's prose re-ask is bound the same way
    assert [call["tool_choice"] for call in book.calls] == [SINGLE_CALL, SINGLE_CALL]


def test_single_call_tools_keeps_another_choice_and_a_rejecting_model(monkeypatch):
    book = LLMBook()
    L.SingleCallTools(book.llm()).bind_tools([_Pick], tool_choice="none")
    assert book.tool_bindings[-1]["tool_choice"] == "none"
    L.SingleCallTools(book.llm()).bind_tools([_Pick], tool_choice="auto")
    first = book.tool_bindings[-1]["tool_choice"]
    first["type"] = "changed"  # a copy per use: a caller that edits it leaves the constant
    assert L.SINGLE_CALL_TOOL_CHOICE == SINGLE_CALL
    monkeypatch.setattr(L, "PARALLEL_OFF_REJECTED_MODELS", frozenset({"claude-sonnet-5-6"}))
    L.SingleCallTools(book.llm()).bind_tools([_Pick], tool_choice="auto")
    assert book.tool_bindings[-1]["tool_choice"] == "auto"


def test_single_call_tools_reads_the_model_name_from_model_when_model_name_is_absent(monkeypatch):
    """NormalizedChatAnthropic names its model in ``model`` and has no ``model_name``."""

    class _ModelOnly:
        model = "claude-sonnet-5-6"

        def __init__(self):
            self.bound = []

        def bind_tools(self, tools, *, tool_choice=None, **kwargs):
            self.bound.append(tool_choice)
            return self

    assert not hasattr(_ModelOnly(), "model_name")
    llm = _ModelOnly()
    L.SingleCallTools(llm).bind_tools([_Pick], tool_choice="auto")
    assert llm.bound[-1] == SINGLE_CALL
    monkeypatch.setattr(L, "PARALLEL_OFF_REJECTED_MODELS", frozenset({"claude-sonnet-5-6"}))
    L.SingleCallTools(llm).bind_tools([_Pick], tool_choice="auto")
    assert llm.bound[-1] == "auto"


def test_prose_then_tool_call_is_two_requests():
    result, book, _ = _structured(["fail", GOOD])
    assert isinstance(result.obj, _Pick)
    assert (result.miss_code, result.requests) == (None, 2)
    assert [call["kind"] for call in book.calls] == ["structured", "structured"]


def test_prose_twice_is_no_tool_call():
    result, book, _ = _structured("fail", role=None)
    assert result.obj is None
    assert (result.miss_code, result.requests) == ("NO_TOOL_CALL", 2)
    assert result.raw_text == "(scripted) unattributed answered in prose"
    assert book.roles_called() == ["unattributed", "unattributed"]


def test_empty_reply_is_no_tool_call_without_a_reask():
    result, _, _ = _structured("empty")
    assert (result.obj, result.miss_code, result.requests) == (None, "NO_TOOL_CALL", 1)


def test_validation_error_is_schema_invalid():
    result, _, _ = _structured({"decision": "MAYBE", "note": "x"})
    assert (result.obj, result.miss_code, result.requests) == (None, "SCHEMA_INVALID", 2)
    result, _, _ = _structured({"bracket_id": "B7", "note": "x"}, schema=_IdPick)
    assert (result.obj, result.miss_code, result.requests) == (None, "SCHEMA_INVALID", 2)


def test_cut_short_is_not_reasked():
    result, book, _ = _structured("cut")
    assert (result.obj, result.miss_code, result.requests) == (None, "CUT_SHORT", 1)
    assert len(book.calls) == 1


def test_provider_error_is_llm_error():
    result, book, _ = _structured("raise")
    assert (result.obj, result.raw_text, result.miss_code, result.requests) == (
        None, "", "LLM_ERROR", 1)
    assert book.calls[0]["reply"] == {"raised": f"RuntimeError: scripted provider error ({ROLE})"}


def test_exhausted_budget_makes_no_call():
    result, book, counter = _structured(GOOD, cap=0)
    assert (result.obj, result.raw_text, result.miss_code, result.requests) == (
        None, "", "LLM_BUDGET_EXCEEDED", 0)
    assert book.calls == [] and counter.requests == 0
    plain, book = _plain("hello", cap=0)
    assert (plain.text, plain.miss_code, plain.requests) == ("", "LLM_BUDGET_EXCEEDED", 0)
    assert book.calls == []


def test_no_free_text_fallback():
    result, book, _ = _structured("fail")
    assert result.miss_code == "NO_TOOL_CALL"
    assert [call["kind"] for call in book.calls] == ["structured", "structured"]


def test_forced_tool_choice_is_the_api_400():
    book = LLMBook()
    llm, prompt = book.llm(), [HumanMessage(content="x")]
    bound = llm.bind_tools([_Pick], tool_choice={"type": "tool", "name": "_Pick"})
    with pytest.raises(FakeBadRequest) as caught:
        bound.invoke(prompt)
    assert str(caught.value) == f"Error code: 400 - {FORCED_TOOL_CHOICE_ERROR}"
    for forced in ("any", "_Pick", {"type": "any"}):
        bound = llm.bind_tools([_Pick], tool_choice=forced)  # binding is fine, as on Vertex
        with pytest.raises(FakeBadRequest):
            bound.invoke(prompt)
    reply = llm.bind_tools([_Pick], tool_choice="auto").invoke(prompt)
    assert reply.content == "(scripted) unattributed answered in prose"
    assert [call["reply"].get("raised") is not None for call in book.calls] == [
        True, True, True, True, False]


def test_invoke_plain_text_empty_and_error():
    result, book = _plain("hello ")
    assert (result.text, result.miss_code, result.requests) == ("hello", None, 1)
    assert book.calls[0]["kind"] == "chat"
    result, _ = _plain("")
    assert (result.text, result.miss_code, result.requests) == ("", "EMPTY_TEXT", 1)
    result, _ = _plain("raise")
    assert (result.text, result.miss_code, result.requests) == ("", "LLM_ERROR", 1)
    result, book = _plain("cut")
    assert (result.text, result.miss_code, result.requests) == ("", "CUT_SHORT", 1)
    assert book.calls[0]["reply"] == {"content": "partial", "tool_calls": [],
                                      "stop_reason": "max_tokens"}


def test_counter_attributes_roles_and_tokens():
    book = LLMBook()
    counter = SwingCallCounter(cap=16)

    def call_model(state):
        return {"messages": [book.llm().invoke([HumanMessage(content="hi")])]}

    graph = StateGraph(MessagesState)
    graph.add_node(C.N_TRADER, call_model)
    graph.add_node(C.N_ADVOCATE, call_model)
    graph.add_edge(START, C.N_TRADER)
    graph.add_edge(C.N_TRADER, C.N_ADVOCATE)
    graph.add_edge(C.N_ADVOCATE, END)
    graph.compile().invoke({"messages": []}, config={"callbacks": [counter]})
    assert counter.requests == 2
    assert counter.by_role == {C.ROLE_ADVOCATE: 1, C.ROLE_TRADER: 1}
    assert (counter.input_tokens, counter.output_tokens) == (20, 10)
    assert book.roles_called() == [C.ROLE_TRADER, C.ROLE_ADVOCATE]
    assert [call["node"] for call in book.calls] == [C.N_TRADER, C.N_ADVOCATE]

    run_node(call_model, {"messages": []}, counter)
    assert counter.by_role["unattributed"] == 1
    assert counter.requests == 3


def test_counter_reset_and_stats():
    _, _, counter = _structured(["fail", GOOD])
    assert counter.stats() == {"requests": 2, "cap": 16, "by_role": {"unattributed": 2},
                               "input_tokens": 20, "output_tokens": 10}
    counter.reset(cap=6)
    assert counter.cap == 6 and not counter.exhausted()
    assert counter.stats() == {"requests": 0, "cap": 6, "by_role": {}, "input_tokens": 0,
                               "output_tokens": 0}
    with pytest.raises(AttributeError):
        counter.cap = 7


def test_counter_stops_at_the_cap():
    counter = SwingCallCounter(cap=2)
    book = LLMBook(roles={ROLE: {"structured": GOOD}})
    llm, config = book.llm(role=ROLE), {"callbacks": [counter]}
    results = [invoke_structured_or_none(llm, _Pick, MESSAGES, role=ROLE, counter=counter,
                                         config=config) for _ in range(3)]
    assert [r.miss_code for r in results] == [None, None, "LLM_BUDGET_EXCEEDED"]
    assert counter.exhausted() and len(book.calls) == 2


def test_log_record_and_stats_shapes():
    assert llm_log_entry("swing_trader", 2, "NO_TOOL_CALL") == {
        "role": "swing_trader", "requests": 2, "miss_code": "NO_TOOL_CALL"}
    log = [llm_log_entry(C.ROLE_SETUP, 1, None), llm_log_entry(C.ROLE_CATALYST, 2, "NO_TOOL_CALL"),
           llm_log_entry(C.ROLE_PM, 1, "CUT_SHORT")]
    assert llm_misses(log) == [{"role": C.ROLE_CATALYST, "miss_code": "NO_TOOL_CALL"},
                               {"role": C.ROLE_PM, "miss_code": "CUT_SHORT"}]
    _, _, counter = _structured(GOOD)
    assert llm_record(log, counter) == {"requests": 1, "misses": llm_misses(log)}
    assert llm_stats(log, counter) == {
        "requests": 1, "misses": llm_misses(log), "cap": 16, "by_role": {"unattributed": 1},
        "input_tokens": 10, "output_tokens": 5,
    }
    assert llm_record([], SwingCallCounter(cap=16)) == {"requests": 0, "misses": []}
    assert miss_report("NO_TOOL_CALL") == (
        "(no valid structured answer from this node: NO_TOOL_CALL)")
    # P4B3-05: a miss or a re-ask carries its code-built detail; a clean entry keeps 3 keys
    assert llm_log_entry("r", 1, None) == {"role": "r", "requests": 1, "miss_code": None}
    assert llm_log_entry("r", 2, "SCHEMA_INVALID", {"errors": ["verdict:literal_error"]})[
        "detail"] == {"errors": ["verdict:literal_error"]}
    assert "reasks" not in llm_record(log, counter)  # no re-ask in the log: no "reasks" key
    log = [llm_log_entry("a", 2, None, {"reask": {"kind": "validation", "first": {}}}),
           llm_log_entry("b", 2, "NO_TOOL_CALL", {"schema_calls": 0})]
    rec = llm_record(log, counter)
    assert rec["misses"] == [{"role": "b", "miss_code": "NO_TOOL_CALL",
                              "detail": {"schema_calls": 0}}]
    assert rec["reasks"] == [{"role": "a", "detail": {"reask": {"kind": "validation",
                                                                "first": {}}}}]
    assert llm_reasks(log) == rec["reasks"] and llm_misses(log) == rec["misses"]
    assert llm_stats(log, counter)["reasks"] == rec["reasks"]


def test_miss_summary_orders_its_tokens():
    assert miss_summary("NO_TOOL_CALL", None) == "NO_TOOL_CALL"
    assert miss_summary("NO_TOOL_CALL", {"schema_calls": 0, "stop_reason": None,
                                         "output_tokens": 5}) == "NO_TOOL_CALL calls=0"
    detail = {"schema_calls": 1, "stop_reason": "max_tokens", "output_tokens": 5,
              "errors": ["decision:literal_error", "note:missing"], "memo_gaps": ["skeptic",
                                                                                 "critic"],
              "reask": {"kind": "memo", "first": {}}, "reask_skipped": "budget"}
    assert miss_summary("SCHEMA_INVALID", detail) == (
        "SCHEMA_INVALID decision:literal_error,note:missing calls=1 stop=max_tokens "
        "gaps=skeptic,critic reask=memo reask_skipped=budget")


def test_miss_codes_are_not_contract_vocabulary():
    vocabulary = C.all_vocabulary()
    assert MISS_CODES[:-1] == ("LLM_ERROR", "NO_TOOL_CALL", "SCHEMA_INVALID", "CUT_SHORT",
                               "EMPTY_TEXT", "HEADER_UNPARSED")
    assert [code for code in MISS_CODES[:-1] if code in vocabulary] == []
    assert MISS_CODES[-1] is C.LLM_BUDGET_EXCEEDED
    assert L.UNATTRIBUTED_ROLE not in vocabulary


def test_trace_raw_only_at_level_two(capsys):
    trace_raw({"swing_flags": {"trace": 1}}, "r", "t")
    trace_raw({}, "r", "t")
    assert capsys.readouterr().err == ""
    trace_raw({"swing_flags": {"trace": 2}}, "r", "t")
    assert capsys.readouterr().err == "[swing raw] r\n  t\n"


def test_trace_raw_cannot_forge_a_stderr_line(capsys):
    text = "ok\nSWING_STATS: {}\rSWING_TIMEOUT SWING_REPLAY: x"
    trace_raw({"swing_flags": {"trace": 2}}, C.ROLE_PM, text)
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == f"[swing raw] {C.ROLE_PM}"
    assert lines[1:] == ["  ok", "  SWING_STATS: {}", "  SWING_TIMEOUT", "  SWING_REPLAY: x"]
    assert not any(line.startswith(C.STDERR_PREFIXES) for line in lines)


def test_two_calls_of_the_schema_tool_are_schema_invalid():
    """Final review F1: a reply that calls the bound schema tool more than once is an ambiguous
    judgement (a Critic "acceptable" then "reject", a PM ENTER then NO_TRADE), never its first
    call. Break: read only the first call (the long-term ``_call_to``) -- the first pick wins."""
    other = {"decision": "NO_TRADE", "note": "y"}
    for calls in ([GOOD, other], [other, GOOD], [GOOD, GOOD]):
        result, book, _ = _structured({"tool_calls": calls})
        assert (result.obj, result.miss_code, result.requests) == (
            None, "SCHEMA_INVALID", 1), calls
        assert [c["args"] for c in book.calls[0]["reply"]["tool_calls"]] == calls
    result, _, _ = _structured({"tool_calls": [GOOD]})
    assert result.obj.model_dump() == GOOD and result.miss_code is None


def test_refusal_is_cut_short():
    """Final review M4: ``refusal`` is the other half of CUT_SHORT. A refused structured reply is
    not re-asked, and a refused debater reply with text is not an argument. Break:
    ``CUT_SHORT_STOP_REASONS = ("max_tokens",)`` -- NO_TOOL_CALL, and the refusal is accepted."""
    result, book, _ = _structured("refuse")
    assert (result.obj, result.miss_code, result.requests) == (None, "CUT_SHORT", 1)
    assert len(book.calls) == 1 and book.calls[0]["reply"]["stop_reason"] == "refusal"
    plain, book = _plain("refuse")
    assert (plain.text, plain.miss_code, plain.requests) == ("", "CUT_SHORT", 1)
    assert book.calls[0]["reply"] == {"content": REFUSAL_TEXT, "tool_calls": [],
                                      "stop_reason": "refusal"}


def test_provider_error_keeps_the_exception():
    """Final review F2: the call helpers keep the exception behind an LLM_ERROR miss (the node
    reports it); every other result carries none."""
    result, _, _ = _structured("raise")
    assert type(result.error) is RuntimeError
    assert str(result.error) == f"scripted provider error ({ROLE})"
    plain, _ = _plain("raise")
    assert type(plain.error) is RuntimeError and plain.miss_code == "LLM_ERROR"
    for script in (GOOD, "fail", "cut", {"decision": "MAYBE", "note": "x"}):
        assert _structured(script)[0].error is None, script
    assert _plain("hello")[0].error is None
    assert _structured(GOOD, cap=0)[0].error is None


def test_report_error_names_the_type_and_the_message_only_from_trace_one(capsys):
    exc = RuntimeError("429 quota exceeded")
    L.report_error({"swing_flags": {"trace": 0}}, C.ROLE_PM, "LLM_ERROR", exc)
    L.report_error({}, C.ROLE_PM, "LLM_ERROR", exc)
    assert capsys.readouterr().err == (
        "[swing error] swing_portfolio_manager: LLM_ERROR RuntimeError\n" * 2)
    for level in (1, 2):
        L.report_error({"swing_flags": {"trace": level}}, C.ROLE_PM, "LLM_ERROR", exc)
        assert capsys.readouterr().err == (
            "[swing error] swing_portfolio_manager: LLM_ERROR RuntimeError: 429 quota exceeded\n")


def test_report_error_cannot_forge_a_stderr_line(capsys):
    """Every ``str.splitlines`` boundary, other control characters and a lone surrogate in the
    message are escaped, and the message is cut to 200 characters: one line, never a forged
    ``SWING_*`` line."""
    boundaries = "\n\r\x0b\x0c\x1c\x1d\x1e\x85  "
    message = "".join(f"{b}SWING_STATS: {{}}" for b in boundaries) + "\x00\x1b[2J\ud800" + "x" * 500
    L.report_error({"swing_flags": {"trace": 2}}, C.ROLE_PM, "LLM_ERROR", ValueError(message))
    err = capsys.readouterr().err
    assert err.endswith("\n") and len(err.splitlines()) == 1
    assert not any(line.startswith(C.STDERR_PREFIXES) for line in err.splitlines())
    assert err.startswith("[swing error] swing_portfolio_manager: LLM_ERROR ValueError: \\n")
    shown = err[len("[swing error] swing_portfolio_manager: LLM_ERROR ValueError: "):-1]
    assert len(shown) == 200 and shown.isprintable()
    assert "\\x0b" in shown and "\\u2028" in shown
    L.report_error({"swing_flags": {"trace": 0}}, C.ROLE_PM, "LLM_ERROR",
                 type("Odd\nSWING_STATS: x", (Exception,), {})())
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and err.startswith("[swing error] ")


def test_report_error_and_trace_raw_never_raise(monkeypatch):
    class Broken:
        def write(self, text):
            raise OSError("stderr closed")

        def flush(self):
            raise OSError("stderr closed")

    class Unprintable(Exception):
        def __str__(self):
            raise RuntimeError("no str")

    monkeypatch.setattr(L.sys, "stderr", Broken())
    L.report_error({"swing_flags": {"trace": 1}}, C.ROLE_PM, "LLM_ERROR", RuntimeError("x"))
    trace_raw({"swing_flags": {"trace": 2}}, C.ROLE_PM, "text")
    monkeypatch.undo()
    L.report_error({"swing_flags": {"trace": 1}}, C.ROLE_PM, "LLM_ERROR", Unprintable())


def _pick_node(script, *, trace: int = 0, cap: int = 16):
    book = LLMBook(roles={ROLE: {"structured": script}})
    counter = SwingCallCounter(cap=cap)
    state = {"swing_flags": {"trace": trace}}
    return run_node(
        lambda s: L.run_structured_node(
            book.llm(role=ROLE), counter, s, role=ROLE, schema=_Pick,
            build_messages=lambda _: MESSAGES, render=lambda obj, miss: f"{obj} {miss}",
            report_key="report", obj_key="obj"),
        state, counter)


def test_structured_node_reports_its_exception_and_its_miss(capsys):
    update = _pick_node("raise")
    assert update["obj"] is None
    assert update["swing_llm_log"] == [llm_log_entry(ROLE, 1, "LLM_ERROR")]
    assert capsys.readouterr().err == "[swing error] swing_trader: LLM_ERROR RuntimeError\n"
    update = _pick_node("raise", trace=1)
    assert capsys.readouterr().err == (
        "[swing error] swing_trader: LLM_ERROR RuntimeError: scripted provider error "
        "(swing_trader)\n")
    _pick_node(GOOD)
    assert capsys.readouterr().err == ""  # a valid pick has no line
    update = _pick_node("fail")
    assert capsys.readouterr().err == "[swing error] swing_trader: NO_TOOL_CALL calls=0 reask=no_call\n"
    assert update["swing_llm_log"] == [llm_log_entry(ROLE, 2, "NO_TOOL_CALL", {
        "schema_calls": 0, "stop_reason": None, "output_tokens": 5, "reask": {"kind": "no_call"}})]
    _pick_node("cut")  # a cut-short reply has its code-built line too (design §4.4, G1)
    assert capsys.readouterr().err == "[swing error] swing_trader: CUT_SHORT calls=0 stop=max_tokens\n"
    _pick_node("refuse")
    assert capsys.readouterr().err == "[swing error] swing_trader: CUT_SHORT calls=0 stop=refusal\n"
    for trace in (1, 2):  # the same code-built line at every level
        _pick_node([BAD, BAD], trace=trace)
        err = capsys.readouterr().err
        assert ("[swing error] swing_trader: SCHEMA_INVALID decision:literal_error calls=1 "
                "reask=validation") in err.splitlines()
    _pick_node(GOOD, cap=0)
    assert capsys.readouterr().err == ""  # a budget stop is not a model miss: no line


def test_trace2_tool_args_cannot_forge_a_line(capsys):
    """``ensure_ascii=False`` leaves U+2028, U+2029 and U+0085 unescaped and ``splitlines``
    breaks on them: every piece of a tool argument's JSON is indented like the text lines.
    Break: write each JSON string as one indented line."""
    note = "x\u2028SWING_STATS: {}\u2029SWING_TIMEOUT\x85SWING_REPLAY: x"
    update = _pick_node({"decision": "ENTER", "note": note}, trace=2)
    assert update["obj"] == {"decision": "ENTER", "note": note}
    pieces = capsys.readouterr().err.splitlines()
    assert pieces[0] == f"[swing raw] {ROLE}"
    assert len(pieces) == 5
    assert not any(piece.startswith(C.STDERR_PREFIXES) for piece in pieces)
    assert all(piece.startswith("  ") for piece in pieces[1:])
    assert pieces[1] == '  {"decision": "ENTER", "note": "x'
    assert pieces[2:] == ["  SWING_STATS: {}", "  SWING_TIMEOUT", '  SWING_REPLAY: x"}']


def test_trace2_keeps_the_first_args_when_the_reask_raises(capsys):
    """A validation re-ask that raises: the first reply came, so ``--trace 2`` still shows its
    args, then the exception line (R8); a first call that raises has no raw block (N-2)."""
    update = _pick_node([BAD, "raise"], trace=2)
    assert update["swing_llm_log"] == [llm_log_entry(ROLE, 2, "LLM_ERROR", {"reask": {
        "kind": "validation", "first": {"schema_calls": 1, "stop_reason": None,
                                        "output_tokens": 5,
                                        "errors": ["decision:literal_error"]}}})]
    assert capsys.readouterr().err.splitlines() == [
        f"[swing raw] {ROLE}", '  {"decision": "MAYBE", "note": "x"}',
        "[swing error] swing_trader: LLM_ERROR RuntimeError: scripted provider error "
        "(swing_trader)"]
    _pick_node("raise", trace=2)
    assert "[swing raw] " not in capsys.readouterr().err


def test_structured_node_reports_a_build_failure(capsys):
    def bad_messages(state):
        raise TypeError("build_pm_messages() missing 1 required positional argument")

    book = LLMBook(roles={ROLE: {"structured": GOOD}})
    counter = SwingCallCounter(cap=16)
    update = run_node(lambda s: L.run_structured_node(
        book.llm(role=ROLE), counter, s, role=ROLE, schema=_Pick, build_messages=bad_messages,
        render=lambda obj, miss: f"{obj} {miss}", report_key="report", obj_key="obj"),
        {"swing_flags": {"trace": 0}}, counter)
    assert update["swing_llm_log"] == [llm_log_entry(ROLE, 0, "LLM_ERROR")] and book.calls == []
    assert capsys.readouterr().err == "[swing error] swing_trader: LLM_ERROR TypeError\n"


def test_a_trace_failure_never_discards_a_valid_pick(monkeypatch):
    """Final review F2: the raw-text trace is outside the node's error path, so a stderr that
    refuses the trace keeps the validated pick."""
    def broken_write(text):
        raise OSError("stderr closed")

    monkeypatch.setattr(L.sys.stderr, "write", broken_write)
    update = _pick_node(GOOD, trace=2)
    monkeypatch.undo()
    assert update["obj"] == GOOD and update["swing_llm_log"] == [llm_log_entry(ROLE, 1, None)]


def test_a_failed_check_is_a_reported_schema_miss(capsys):
    seen = []

    def refuse(state, obj):
        seen.append(obj)
        raise ValueError("memo misses: skeptic")

    book = LLMBook(roles={ROLE: {"structured": GOOD}})
    counter = SwingCallCounter(cap=16)
    update = run_node(lambda s: L.run_structured_node(
        book.llm(role=ROLE), counter, s, role=ROLE, schema=_Pick, build_messages=lambda _: MESSAGES,
        render=lambda obj, miss: f"{obj} {miss}", report_key="report", obj_key="obj",
        check=refuse), {"swing_flags": {"trace": 0}}, counter)
    assert seen == [GOOD] and update["obj"] is None
    assert update["swing_llm_log"] == [llm_log_entry(ROLE, 1, "SCHEMA_INVALID")]
    assert capsys.readouterr().err == "[swing error] swing_trader: SCHEMA_INVALID ValueError\n"


# -- P4B3-03: one schema call per reply and one structured re-ask after a failed validation --


def test_validation_failure_is_reasked_once_and_recovers():
    r, book, counter = _structured([BAD, GOOD])
    assert (isinstance(r.obj, _Pick), r.miss_code, r.requests) == (True, None, 2)
    assert r.obj.model_dump() == GOOD and counter.requests == 2
    assert r.detail == {"reask": {"kind": "validation", "first": {
        "schema_calls": 1, "stop_reason": None, "output_tokens": 5,
        "errors": ["decision:literal_error"]}}}
    assert r.error is None and r.tool_args == (BAD, GOOD)
    first, reask = book.calls
    assert reask["tool_choice"] == SINGLE_CALL and reask["kind"] == "structured"
    # the original messages, the answer-through-the-tool line, then the correction; the model's
    # previous reply is never replayed (R10)
    assert reask["messages"][:2] == [("system", "system"), ("human", "body")]
    assert len(reask["messages"]) == 4
    assert reask["messages"][-2] == ("human", ANSWER_THROUGH_TOOL.format(name="_Pick"))
    correction = reask["messages"][-1][1]
    assert "`decision` must be one of" in correction and "MAYBE" not in correction
    assert first["messages"] == reask["messages"][:3]


def test_a_second_invalid_answer_is_a_miss():
    r, _, _ = _structured([BAD, BAD])
    assert (r.obj, r.miss_code, r.requests) == (None, "SCHEMA_INVALID", 2)
    assert r.detail["errors"] == ["decision:literal_error"]
    assert r.detail["reask"]["kind"] == "validation"
    assert r.detail == {"schema_calls": 1, "stop_reason": None, "output_tokens": 5,
                        "errors": ["decision:literal_error"],
                        "reask": {"kind": "validation", "first": {
                            "schema_calls": 1, "stop_reason": None, "output_tokens": 5,
                            "errors": ["decision:literal_error"]}}}
    assert r.error is None and r.tool_args == (BAD, BAD)


def test_two_calls_are_never_reasked():
    r, book, _ = _structured([{"tool_calls": [GOOD, GOOD]}, GOOD])
    assert (r.miss_code, r.requests, r.detail["schema_calls"]) == ("SCHEMA_INVALID", 1, 2)
    assert "reask" not in r.detail and "errors" not in r.detail
    assert len(book.calls) == 1 and r.tool_args == (GOOD, GOOD)


def test_prose_then_invalid_is_not_reasked_again():
    r, book, _ = _structured(["fail", BAD, GOOD])
    assert (r.miss_code, r.requests) == ("SCHEMA_INVALID", 2)
    assert r.detail["reask"] == {"kind": "no_call"}
    assert r.detail["errors"] == ["decision:literal_error"] and len(book.calls) == 2


def test_reask_reply_in_prose_is_no_tool_call():
    r, _, _ = _structured([BAD, "fail"])
    assert (r.miss_code, r.requests) == ("NO_TOOL_CALL", 2)
    assert r.raw_text == f"(scripted) {ROLE} answered in prose"  # the deciding reply's text
    assert r.detail["schema_calls"] == 0 and "errors" not in r.detail
    assert r.detail["reask"]["kind"] == "validation"


def test_reask_reply_calling_another_tool_is_no_tool_call():
    r, _, _ = _structured([BAD, {"other_tool": GOOD}, GOOD])
    assert (r.miss_code, r.requests) == ("NO_TOOL_CALL", 2)


def test_prose_reask_recovery_records_no_call_kind():
    r, _, _ = _structured(["fail", GOOD])
    assert (r.miss_code, r.requests) == (None, 2)
    assert r.detail == {"reask": {"kind": "no_call", "stop_reason": None, "output_tokens": 5}}


def test_a_miss_records_the_reply_facts():
    r, _, _ = _structured("fail")
    assert r.detail == {"schema_calls": 0, "stop_reason": None, "output_tokens": 5,
                        "reask": {"kind": "no_call"}}
    r, _, _ = _structured("empty")
    assert r.detail == {"schema_calls": 0, "stop_reason": None, "output_tokens": 5}


@pytest.mark.parametrize("first, code", [("cut", "CUT_SHORT"), ("refuse", "CUT_SHORT"),
                                         ("raise", "LLM_ERROR")])
def test_cut_short_and_llm_error_are_not_reasked(first, code):
    r, book, _ = _structured([first, GOOD])
    assert (r.obj, r.miss_code, r.requests, len(book.calls)) == (None, code, 1, 1)
    if code == "LLM_ERROR":
        assert r.detail is None  # R1
    else:
        assert r.detail["stop_reason"] in ("max_tokens", "refusal")
        assert "reask" not in r.detail


def test_budget_exhausted_before_the_reask():
    r, book, _ = _structured([BAD, GOOD], cap=1)
    assert (r.miss_code, r.requests) == ("SCHEMA_INVALID", 1)
    assert r.detail["reask_skipped"] == "budget" and "reask" not in r.detail
    assert len(book.calls) == 1


def test_a_raising_reask_is_llm_error_with_the_first_facts():
    r, _, _ = _structured([BAD, "raise"])
    assert (r.obj, r.miss_code, r.requests) == (None, "LLM_ERROR", 2)
    assert type(r.error) is RuntimeError
    assert r.detail == {"reask": {"kind": "validation", "first": {
        "schema_calls": 1, "stop_reason": None, "output_tokens": 5,
        "errors": ["decision:literal_error"]}}}


def test_judge_reply_classifies_one_reply():
    def reply(**kwargs):
        return AIMessage(content=kwargs.pop("content", ""), **kwargs)

    def call(name, args):
        return {"name": name, "args": args, "id": f"toolu_{name}", "type": "tool_call"}

    obj, code, err = L.judge_reply(reply(tool_calls=[call("_Pick", GOOD)]), _Pick)
    assert (obj.model_dump(), code, err) == (GOOD, None, None)
    obj, code, err = L.judge_reply(reply(tool_calls=[call("_Pick", BAD)]), _Pick)
    assert (obj, code) == (None, "SCHEMA_INVALID") and type(err).__name__ == "ValidationError"
    assert L.judge_reply(reply(tool_calls=[call("_Pick", GOOD), call("_Pick", GOOD)]),
                         _Pick) == (None, "SCHEMA_INVALID", None)
    assert L.judge_reply(reply(tool_calls=[call("other_tool", GOOD)]), _Pick) == (
        None, "NO_TOOL_CALL", None)
    assert L.judge_reply(reply(content="prose"), _Pick) == (None, "NO_TOOL_CALL", None)
    cut = reply(tool_calls=[call("_Pick", GOOD)], response_metadata={"stop_reason": "max_tokens"})
    assert L.judge_reply(cut, _Pick) == (None, "CUT_SHORT", None)
    refused = reply(response_metadata={"stop_reason": "refusal"})
    assert L.judge_reply(refused, _Pick) == (None, "CUT_SHORT", None)
    assert L.judge_reply(None, _Pick) == (None, "NO_TOOL_CALL", None)


FIRSTS = [GOOD, BAD, "fail", "cut", "refuse", "empty", {"tool_calls": [GOOD, GOOD]},
          {"other_tool": GOOD}]


@pytest.mark.parametrize("script", [[a, b, c] for a in FIRSTS for b in FIRSTS for c in FIRSTS])
def test_node_requests_never_exceed_two(script):
    r, book, counter = _structured(script)
    assert r.requests <= 2 and counter.requests == r.requests == len(book.calls)
    assert r.miss_code in (None, "NO_TOOL_CALL", "SCHEMA_INVALID", "CUT_SHORT")
    assert r.error is None
