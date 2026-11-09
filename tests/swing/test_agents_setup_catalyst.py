"""Setup and Catalyst analysts (spec §4.4.1, §4.4.2): the spec templates, the node updates and
their misses (no free-text retry, the raw prose never reaches state)."""

from __future__ import annotations

import json

from tests.swing._fake_llm import CATALYST_OK, SETUP_B1, SETUP_NONE, install_fake_llm, run_node
from tests.swing._llm_states import full_state, quant_state
from tests.swing._prompt_checks import assert_no_number_table_request, assert_swing_prompt
from tests.swing._spec_text import spec_template
from tradingagents.dataflows.config import run_config
from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import (
    CATALYST_SECTIONS,
    CATALYST_TEMPLATE,
    build_catalyst_messages,
    holding_window_terms,
    make_catalyst_node,
    render_catalyst_report,
)
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.prompts import ID_RULE, NO_EXTERNAL_TOOLS
from tradingagents.swing.agents.setup_analyst import (
    SETUP_SECTIONS,
    SETUP_TEMPLATE,
    build_setup_messages,
    make_setup_node,
    render_setup_report,
)
from tradingagents.swing.quant.brief import NOT_APPLICABLE_US

KOREAN = " Write your entire response in Korean."
SETUP_KEYS = {"swing_setup_report", "swing_setup_obj", "swing_llm_log"}
CATALYST_KEYS = {"swing_catalyst_report", "swing_catalyst_obj", "swing_llm_log"}


def _run_setup(monkeypatch, script, state=None):
    book = install_fake_llm(monkeypatch, {C.ROLE_SETUP: {"structured": script}})
    counter = SwingCallCounter(cap=16)
    node = make_setup_node(book.llm(role=C.ROLE_SETUP), counter)
    return run_node(node, quant_state() if state is None else state, counter), book


def _run_catalyst(monkeypatch, script, state=None):
    book = install_fake_llm(monkeypatch, {C.ROLE_CATALYST: {"structured": script}})
    counter = SwingCallCounter(cap=16)
    node = make_catalyst_node(book.llm(role=C.ROLE_CATALYST), counter)
    return run_node(node, quant_state() if state is None else state, counter), book


def _sections_in_order(body: str, sections: tuple[str, ...]) -> bool:
    positions = [body.index(f"### {name.upper()}\n") for name in sections]
    return positions == sorted(positions)


def test_setup_prompt_is_the_spec_template(monkeypatch):
    assert spec_template("#### 4.4.1 Swing Setup Analyst", {
        "{brief_slice: header, data_status, regime, trend_rs, setups, brackets}": "{brief}",
    }) == SETUP_TEMPLATE
    state = quant_state()
    _, book = _run_setup(monkeypatch, SETUP_B1, state)
    body = assert_swing_prompt(book.prompts(C.ROLE_SETUP)[0], market="KR", structured=True)
    assert body == build_setup_messages(state)[1].content
    assert body.startswith(
        "You are the Setup Analyst on the swing desk.\n" + state["instrument_context"] + "\n"
    )
    assert "Signal session: 2026-09-17. The scanner and the bracket builder are code;" in body
    assert SETUP_SECTIONS == ("header", "data_status", "regime", "trend_rs", "setups", "brackets")
    assert _sections_in_order(body, SETUP_SECTIONS)
    assert "### EVENTS\n" not in body and "### TRACK_RECORD\n" not in body
    assert "- overall_grade: A | B | C | no_setup\n" in body
    assert "the pre-signal volume lines in TREND_RS, whose trend code states" in body
    assert "nor do the score terms it says every candidate\n   earns" in body
    assert "trend\n   alignment" not in body   # P4B-5: SMA50 > SMA200 is scanner-guaranteed
    assert "take these as facts" in body
    assert ("After the fill, a close below the setup's invalidation level exits at the next "
            "open") in body
    assert "no_setup forces the reduced tier as grade C does" in body
    assert "narrative: your analysis, at most 350 words" in body
    assert body.endswith(NO_EXTERNAL_TOOLS + " " + ID_RULE)  # English run: no language line


def test_setup_node_writes_its_keys(monkeypatch):
    update, book = _run_setup(monkeypatch, SETUP_B1)
    assert set(update) == SETUP_KEYS
    assert update["swing_setup_obj"] == SETUP_B1
    assert update["swing_setup_report"].startswith("**Setup grade**: B\n**Preferred bracket**: B1")
    assert update["swing_setup_report"] == full_state()["swing_setup_report"]
    assert update["swing_setup_report"] == render_setup_report(SETUP_B1, None)
    assert update["swing_llm_log"] == [
        {"role": "swing_setup_analyst", "requests": 1, "miss_code": None}
    ]
    assert book.bound_tool()["schema"] == "SwingSetupPick"
    assert book.bound_tool()["parameters"]["properties"]["preferred_bracket_id"]["anyOf"][0][
        "enum"] == ["B1", "B2"]
    json.dumps(update)  # JSON-native
    update, _ = _run_setup(monkeypatch, SETUP_NONE)
    assert update["swing_setup_obj"] == SETUP_NONE
    assert update["swing_setup_report"] == (
        "**Setup grade**: no_setup\n**Preferred bracket**: none\n\nNothing tradeable tonight."
    )


def test_setup_miss_and_out_of_menu_preference(monkeypatch):
    update, _ = _run_setup(monkeypatch, "fail")
    assert set(update) == SETUP_KEYS and update["swing_setup_obj"] is None
    assert update["swing_setup_report"] == (
        "(no valid structured answer from this node: NO_TOOL_CALL)"
    )
    assert update["swing_llm_log"] == [
        {"role": "swing_setup_analyst", "requests": 2, "miss_code": "NO_TOOL_CALL",
         "detail": {"schema_calls": 0, "stop_reason": None, "output_tokens": 5,
                    "reask": {"kind": "no_call"}}}
    ]
    assert "answered in prose" not in json.dumps(update)  # raw prose never enters state
    update, _ = _run_setup(monkeypatch, {**SETUP_B1, "preferred_bracket_id": "B5"})
    assert update["swing_setup_obj"] is None
    first = {"schema_calls": 1, "stop_reason": None, "output_tokens": 5,
             "errors": ["preferred_bracket_id:literal_error"]}
    assert update["swing_llm_log"] == [
        {"role": "swing_setup_analyst", "requests": 2, "miss_code": "SCHEMA_INVALID",
         "detail": {**first, "reask": {"kind": "validation", "first": first}}}
    ]
    assert update["swing_setup_report"] == (
        "(no valid structured answer from this node: SCHEMA_INVALID)"
    )
    state = quant_state()
    broken = {**state, "swing_quant": {**state["swing_quant"], "menu": []}}
    update, book = _run_setup(monkeypatch, SETUP_B1, broken)  # no menu: no schema, no call
    assert update["swing_setup_obj"] is None and book.calls == []
    assert update["swing_llm_log"] == [
        {"role": "swing_setup_analyst", "requests": 0, "miss_code": "LLM_ERROR"}
    ]


def test_catalyst_prompt_and_window():
    assert spec_template("#### 4.4.2 Swing Catalyst Flow Analyst", {
        "{brief_slice: header, data_status, trend_rs (returns line only), events, kr_flow, "
        "kr_status, disclosures}": "{brief}",
    }) == CATALYST_TEMPLATE
    state = quant_state()
    body = assert_swing_prompt(build_catalyst_messages(state), market="KR", structured=True)
    assert body.startswith(
        "You are the Catalyst and Flow Analyst on the swing desk.\n"
        + state["instrument_context"] + "\n"
    )
    assert holding_window_terms(state) == (5, "")
    assert "Holding window under review: from the next session for at most 5\nsessions." in body
    assert CATALYST_SECTIONS == (
        "header", "data_status", "trend_rs (returns line only)", "events", "kr_flow",
        "kr_status", "disclosures",
    )
    assert _sections_in_order(body, CATALYST_SECTIONS)
    assert ("### TREND_RS (RETURNS LINE ONLY)\n"
            "returns: 5d +0.00% | 20d +0.00% | 60d +4.55%\n") in body
    assert "SMA20 " not in body and "RS vs " not in body and "individual" not in body
    assert "(see the returns line)" in body
    assert "### BRACKETS\n" not in body
    assert "<news>\n- 2026-09-17 15:30 KST | 연합뉴스 | 삼성전자, 신규 라인 가동" in body
    windowed = {**state, "swing_quant": {
        **state["swing_quant"],
        "exit_before_by_ts": {"5": {"exit_before": "2026-09-24", "reason": "EARNINGS"}},
    }}
    assert holding_window_terms(windowed) == (5, ", ending before 2026-09-24 (EARNINGS)")
    assert "for at most 5\nsessions, ending before 2026-09-24 (EARNINGS).\n" in (
        build_catalyst_messages(windowed)[1].content
    )
    us = quant_state("ACME")
    us_body = assert_swing_prompt(build_catalyst_messages(us), market="US", structured=True)
    for section in ("kr_flow", "kr_status", "disclosures"):
        assert f"### {section.upper()}\n{NOT_APPLICABLE_US}" in us_body
    assert "Signal session: 2026-09-16." in us_body
    assert "<news>\n(no news)\n</news>" in us_body


def test_catalyst_node_writes_its_keys(monkeypatch):
    update, book = _run_catalyst(monkeypatch, CATALYST_OK)
    assert set(update) == CATALYST_KEYS
    assert update["swing_catalyst_obj"] == CATALYST_OK
    assert update["swing_catalyst_report"] == (
        "**Catalyst bias**: supportive\n**Flow bias**: accumulation\n\n"
        "New line start-up; foreign buying."
    )
    assert update["swing_catalyst_report"] == full_state()["swing_catalyst_report"]
    assert update["swing_catalyst_report"] == render_catalyst_report(CATALYST_OK, None)
    assert update["swing_llm_log"] == [
        {"role": "swing_catalyst_analyst", "requests": 1, "miss_code": None}
    ]
    assert book.bound_tool()["schema"] == "SwingCatalystPick"
    update, _ = _run_catalyst(monkeypatch, "raise")
    assert set(update) == CATALYST_KEYS and update["swing_catalyst_obj"] is None
    assert update["swing_catalyst_report"] == (
        "(no valid structured answer from this node: LLM_ERROR)"
    )
    [entry] = update["swing_llm_log"]
    assert (entry["role"], entry["miss_code"]) == ("swing_catalyst_analyst", "LLM_ERROR")


def test_language_instruction_under_korean_run_config():
    state = quant_state()
    with run_config({"output_language": "Korean"}):
        bodies = [build_setup_messages(state)[1].content,
                  build_catalyst_messages(state)[1].content]
    for body in bodies:
        assert body.endswith(NO_EXTERNAL_TOOLS + KOREAN + " " + ID_RULE)
    assert build_setup_messages(state)[1].content.endswith(NO_EXTERNAL_TOOLS + " " + ID_RULE)


def test_templates_ask_for_no_number_table():
    for template in (SETUP_TEMPLATE, CATALYST_TEMPLATE):
        assert_no_number_table_request(template)
