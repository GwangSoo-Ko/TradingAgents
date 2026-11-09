"""Long Advocate and No-Trade Skeptic (spec §4.4.4, §4.4.5): one round of plain calls over one
shared evidence block; a failed side stays empty (the validator's DEBATE_INCOMPLETE)."""

from __future__ import annotations

from tests.swing._fake_llm import ADVOCATE_TEXT, SKEPTIC_TEXT, install_fake_llm, run_node
from tests.swing._llm_states import SENTIMENT_TEXT, full_state, quant_state
from tests.swing._prompt_checks import as_pairs, assert_no_number_table_request, assert_swing_prompt
from tests.swing._spec_text import spec_template
from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import make_catalyst_node
from tradingagents.swing.agents.debaters import (
    ADVOCATE_TEMPLATE,
    DEBATE_SECTIONS,
    SKEPTIC_TEMPLATE,
    build_advocate_messages,
    build_skeptic_messages,
    debate_evidence,
    make_advocate_node,
    make_skeptic_node,
)
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.prompts import DUPLICATE_SOURCES_RULE, ID_RULE
from tradingagents.swing.agents.setup_analyst import render_setup_report

OPENING = "(The long-setup advocate has not spoken yet — open the debate with your own case.)"
ADVOCATE_EVIDENCE = (
    "{instrument_context}\n{brief_slice: header, regime, trend_rs, setups, brackets, events, "
    "kr_flow, kr_status, track_record}\n"
    "Setup report: {report_or_absent(swing_setup_report, \"setup\")}\n"
    "Catalyst and flow report: {report_or_absent(swing_catalyst_report, \"catalyst and flow\")}\n"
    "Sentiment report: {report_or_absent(sentiment_report, \"sentiment\")}\n"
    "{DUPLICATE_SOURCES_RULE}"
)
SKEPTIC_EVIDENCE = (
    "{same instrument context, brief slices, reports and DUPLICATE_SOURCES_RULE as the advocate}"
)
SKEPTIC_ARGUMENT = (
    "{opponent_argument_or_opening(swing_debate.advocate, \"long-setup advocate\")}"
)


def _debate(monkeypatch, scripts, *, cap=16):
    book = install_fake_llm(monkeypatch, scripts)
    counter = SwingCallCounter(cap=cap)
    advocate = make_advocate_node(book.llm(role=C.ROLE_ADVOCATE), counter)
    skeptic = make_skeptic_node(book.llm(role=C.ROLE_SKEPTIC), counter)
    return book, counter, advocate, skeptic


def _sections_in_order(body: str) -> bool:
    positions = [body.index(f"### {name.upper()}\n") for name in DEBATE_SECTIONS]
    return positions == sorted(positions)


def test_advocate_prompt(monkeypatch):
    assert spec_template(
        "#### 4.4.4 Swing Long Advocate", {ADVOCATE_EVIDENCE: "{evidence}"}
    ) == ADVOCATE_TEMPLATE
    state = full_state()
    body = assert_swing_prompt(build_advocate_messages(state), market="KR", structured=False)
    assert body.startswith(
        "You are the Long-Setup Advocate in a one-round debate; the No-Trade Skeptic answers you"
        " and speaks last.\n" + state["instrument_context"] + "\n<quant_brief>\n"
    )
    assert DEBATE_SECTIONS == (
        "header", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow", "kr_status",
        "track_record",
    )
    assert _sections_in_order(body)
    assert "### KR_FLOW\n" in body and "### KR_STATUS\n" in body and "### TREND_RS\n" in body
    assert "### DATA_STATUS\n" not in body
    assert "the pre-signal volume lines and their code-stated\ntrend in TREND_RS" in body
    assert "below the setup's invalidation level after the fill" in body
    assert "why the stop survives ordinary noise" not in body
    assert "\nSetup report: **Setup grade**: B\n**Preferred bracket**: B1\n" in body
    assert "\nCatalyst and flow report: **Catalyst bias**: supportive\n" in body
    assert "\nSentiment report: " + SENTIMENT_TEXT + "\n" + DUPLICATE_SOURCES_RULE + "\n\n" in body
    assert debate_evidence(state) in body
    assert body.endswith("at most 300 words." + " " + ID_RULE)  # English run: lang is ""
    book, counter, advocate, _ = _debate(monkeypatch, {C.ROLE_ADVOCATE: {"text": ADVOCATE_TEXT}})
    run_node(advocate, state, counter)
    assert book.prompts(C.ROLE_ADVOCATE) == [as_pairs(build_advocate_messages(state))]
    assert [call["kind"] for call in book.calls] == ["chat"]  # a plain call: no tool bound


def test_absent_reports_use_the_long_term_markers(monkeypatch):
    body = assert_swing_prompt(build_advocate_messages(quant_state()), market="KR",
                               structured=False)
    for label, source in (("Setup report", "setup"), ("Catalyst and flow report",
                                                      "catalyst and flow"),
                          ("Sentiment report", "sentiment")):
        assert (f"\n{label}: (No {source} report in this run: it is not available, not an empty"
                " finding.)\n") in body
    us = assert_swing_prompt(build_advocate_messages(full_state("ACME")), market="US",
                             structured=False)
    assert "\nSetup report: **Setup grade**: B\n" in us
    # an analyst miss: its R-34 marker stays in the report tree, the debaters read the absence
    book = install_fake_llm(monkeypatch, {C.ROLE_CATALYST: {"structured": "fail"}})
    counter = SwingCallCounter(cap=16)
    catalyst = make_catalyst_node(book.llm(role=C.ROLE_CATALYST), counter)
    missed = {**full_state(), **run_node(catalyst, full_state(), counter)}
    assert missed["swing_catalyst_obj"] is None
    assert missed["swing_catalyst_report"] == (
        "(no valid structured answer from this node: NO_TOOL_CALL)"
    )
    absent = ("\nCatalyst and flow report: (No catalyst and flow report in this run: it is not"
              " available, not an empty finding.)\n")
    for build in (build_advocate_messages, build_skeptic_messages):
        missed_body = assert_swing_prompt(build(missed), market="KR", structured=False)
        assert absent in missed_body
        assert "no valid structured answer" not in missed_body
        assert "\nSetup report: **Setup grade**: B\n" in missed_body
    setup_missed = {**full_state(), "swing_setup_obj": None,
                    "swing_setup_report": render_setup_report(None, "SCHEMA_INVALID")}
    setup_body = build_advocate_messages(setup_missed)[1].content
    assert ("\nSetup report: (No setup report in this run: it is not available, not an empty"
            " finding.)\n") in setup_body
    assert "no valid structured answer" not in setup_body


def test_skeptic_sees_the_advocate_or_the_opening_marker():
    assert spec_template("#### 4.4.5 Swing No-Trade Skeptic", {
        SKEPTIC_EVIDENCE: "{evidence}", SKEPTIC_ARGUMENT: "{advocate}",
    }) == SKEPTIC_TEMPLATE
    state = full_state()
    body = assert_swing_prompt(build_skeptic_messages(state), market="KR", structured=False)
    assert body.startswith(
        "You are the No-Trade Skeptic in a one-round debate; you speak last.\n"
        + debate_evidence(state) + "\nAdvocate's argument: " + ADVOCATE_TEXT + "\n\n"
    )
    assert "Your default is NO_TRADE;" in body
    assert "only for a RESISTANCE target" in body and "same-level retries" in body
    assert body.endswith("No headings, at most 300 words." + " " + ID_RULE)
    opening = {**state, "swing_debate": {"advocate": "", "skeptic": ""}}
    opened = build_skeptic_messages(opening)[1].content
    assert "\nAdvocate's argument: " + OPENING + "\n" in opened


def test_debate_nodes_keep_the_other_side(monkeypatch):
    book, counter, advocate, skeptic = _debate(monkeypatch, {
        C.ROLE_ADVOCATE: {"text": ADVOCATE_TEXT}, C.ROLE_SKEPTIC: {"text": SKEPTIC_TEXT},
    })
    state = {**full_state(), "swing_debate": {"advocate": "", "skeptic": "prior"}}
    first = run_node(advocate, state, counter)
    assert first == {
        "swing_debate": {"advocate": ADVOCATE_TEXT, "skeptic": "prior"},
        "swing_llm_log": [{"role": "swing_long_advocate", "requests": 1, "miss_code": None}],
    }
    second = run_node(skeptic, {**state, **first}, counter)
    assert second == {
        "swing_debate": {"advocate": ADVOCATE_TEXT, "skeptic": SKEPTIC_TEXT},
        "swing_llm_log": [{"role": "swing_no_trade_skeptic", "requests": 1, "miss_code": None}],
    }
    [prompt] = book.prompts(C.ROLE_SKEPTIC)
    assert "\nAdvocate's argument: " + ADVOCATE_TEXT + "\n" in prompt[1][1]
    assert counter.requests == 2


def test_plain_failures(monkeypatch):
    state = full_state()
    book, counter, advocate, skeptic = _debate(monkeypatch, {
        C.ROLE_ADVOCATE: {"text": "raise"}, C.ROLE_SKEPTIC: {"text": ""},
    })
    raised = run_node(advocate, state, counter)
    assert raised["swing_debate"]["advocate"] == ""
    assert raised["swing_llm_log"] == [
        {"role": "swing_long_advocate", "requests": 1, "miss_code": "LLM_ERROR"}
    ]
    empty = run_node(skeptic, {**state, **raised}, counter)
    assert empty["swing_debate"] == {"advocate": "", "skeptic": ""}
    assert empty["swing_llm_log"] == [
        {"role": "swing_no_trade_skeptic", "requests": 1, "miss_code": "EMPTY_TEXT"}
    ]
    book, counter, advocate, skeptic = _debate(
        monkeypatch, {C.ROLE_ADVOCATE: {"text": ADVOCATE_TEXT}}, cap=0
    )
    blocked = run_node(advocate, state, counter)
    assert blocked["swing_debate"]["advocate"] == ""
    assert blocked["swing_llm_log"] == [
        {"role": "swing_long_advocate", "requests": 0, "miss_code": "LLM_BUDGET_EXCEEDED"}
    ]
    assert run_node(skeptic, state, counter)["swing_llm_log"][0]["miss_code"] == (
        "LLM_BUDGET_EXCEEDED"
    )
    assert book.calls == []


def test_templates_ask_for_no_number_table():
    for template in (ADVOCATE_TEMPLATE, SKEPTIC_TEMPLATE):
        assert_no_number_table_request(template)
