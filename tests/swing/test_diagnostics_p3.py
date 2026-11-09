"""P3-01: the P2 diagnostics backlog N-2, N-3, N-4 (rulings R-59, R-61).

Every exception the validator turns into ``VALIDATION_FAILED`` is named on one ``[swing error]``
line, while a decided failure stays silent (N-3); a node that caught an exception writes no
``[swing raw] <role>`` header for a reply that never came (N-2); ``escape_diagnostic`` cuts on
whole escapes, so a cut line never ends in half an escape (N-4).
"""

from __future__ import annotations

from tests.swing import test_validator, test_validator_llm
from tests.swing._fake_llm import install_fake_llm, run_node
from tests.swing._llm_states import GOLDEN_NOW, full_state, quant_state
from tradingagents.swing import contract as C
from tradingagents.swing.agents.debaters import make_advocate_node
from tradingagents.swing.agents.llm import SwingCallCounter, escape_diagnostic
from tradingagents.swing.agents.sentiment import make_sentiment_node
from tradingagents.swing.agents.setup_analyst import make_setup_node
from tradingagents.swing.quant import brackets
from tradingagents.swing.validator import materialize_entry


def _boom(*a, **k):
    raise ZeroDivisionError("boom")


def test_validator_names_a_step_six_exception_on_the_llm_path(monkeypatch, capsys):
    monkeypatch.setattr(brackets, "plan_bracket", _boom)
    m = test_validator_llm._entry(test_validator_llm._state(full_state(flags=C.RunFlags("entry"))))
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    assert m.payload["decided_by"] == "VALIDATOR"
    assert capsys.readouterr().err == (
        "[swing error] Swing Plan Validator: VALIDATION_FAILED ZeroDivisionError\n"
    )
    flags = C.RunFlags("entry", trace=1)
    m = test_validator_llm._entry(test_validator_llm._state(full_state(flags=flags)))
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    assert capsys.readouterr().err == (
        "[swing error] Swing Plan Validator: VALIDATION_FAILED ZeroDivisionError: boom\n"
    )


def test_validator_names_a_step_six_exception_on_the_quant_only_path(monkeypatch, capsys):
    monkeypatch.setattr(brackets, "plan_bracket", _boom)
    m = materialize_entry(test_validator._state(), generated_at=GOLDEN_NOW)
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    assert capsys.readouterr().err == (
        "[swing error] Swing Plan Validator: VALIDATION_FAILED ZeroDivisionError\n"
    )


def test_validator_outer_catches_name_their_node(capsys):
    _s, _e, _x = test_validator_llm._state, test_validator_llm._entry, test_validator_llm._exit
    m = _e(_s(swing_quant={}))
    assert capsys.readouterr().err == "[swing error] Swing Plan Validator: VALIDATION_FAILED KeyError\n"
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    m = _x(_s(swing_quant={}))
    assert capsys.readouterr().err == "[swing error] Swing Early Exit: VALIDATION_FAILED KeyError\n"
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]


def test_a_decided_validation_failure_writes_no_error_line(capsys):
    """N-3 must not over-report: a decided failure and a clean run write no error line."""
    _s, _e = test_validator_llm._state, test_validator_llm._entry
    assert _e(_s(swing_pm_obj={"decision": "MAYBE"})).payload["reason_codes"] == [
        "VALIDATION_FAILED"
    ]
    m = materialize_entry(
        {**test_validator._state(), "swing_quant_pick": None}, generated_at=GOLDEN_NOW
    )
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    assert _e(_s()).payload["reason_codes"] == ["ENTRY_DISABLED"]
    assert capsys.readouterr().err == ""


def test_no_raw_header_after_a_caught_exception(monkeypatch, capsys):
    state = {**quant_state(), "swing_flags": C.RunFlags("off", trace=2).to_state()}
    book = install_fake_llm(monkeypatch, {C.ROLE_SETUP: {"structured": "raise"}})
    counter = SwingCallCounter(cap=16)
    run_node(make_setup_node(book.llm(role=C.ROLE_SETUP), counter), state, counter)
    err = capsys.readouterr().err
    assert "[swing error] swing_setup_analyst: LLM_ERROR RuntimeError" in err, err
    assert "[swing raw] swing_setup_analyst" not in err
    book = install_fake_llm(monkeypatch, {C.ROLE_ADVOCATE: {"text": "raise"}})
    counter = SwingCallCounter(cap=16)
    run_node(make_advocate_node(book.llm(role=C.ROLE_ADVOCATE), counter), state, counter)
    err = capsys.readouterr().err
    assert "[swing raw] swing_long_advocate" not in err, err
    book = install_fake_llm(
        monkeypatch, {C.ROLE_SENTIMENT: {"structured": "raise", "text": "raise"}}
    )
    counter = SwingCallCounter(cap=16)
    run_node(make_sentiment_node(book.llm(role=C.ROLE_SENTIMENT), counter), state, counter)
    err = capsys.readouterr().err
    assert "[swing raw] swing_sentiment_analyst" not in err, err
    assert "[swing error] swing_sentiment_analyst" in err, err
    # an empty reply without an exception keeps its header (an informative empty answer)
    book = install_fake_llm(monkeypatch, {C.ROLE_SETUP: {"structured": "empty"}})
    counter = SwingCallCounter(cap=16)
    run_node(make_setup_node(book.llm(role=C.ROLE_SETUP), counter), state, counter)
    err = capsys.readouterr().err
    assert "[swing raw] swing_setup_analyst\n" in err, err


def test_escape_cut_keeps_whole_escapes():
    assert escape_diagnostic("a" * 197 + " " + "tail") == "a" * 197 + "…"
    out = escape_diagnostic("a" * 193 + " " + "tail")
    assert out == "a" * 193 + "\\u2028" + "…" and len(out) == 200
    assert escape_diagnostic("\x00" * 300) == "\\x00" * 49 + "…"
    assert escape_diagnostic("short") == "short"
