"""Trader and Risk Critic (spec §4.4.6, §4.4.7): the spec templates, the per-run bracket-id
Literal, the code-rendered reports and the lenient concern codes."""

from __future__ import annotations

import json

from tests.swing._fake_llm import (
    ADVOCATE_TEXT,
    CRITIC_OK,
    SKEPTIC_TEXT,
    TRADER_B1,
    install_fake_llm,
    run_node,
)
from tests.swing._llm_states import full_state, quant_state, with_objs
from tests.swing._prompt_checks import assert_no_number_table_request, assert_swing_prompt
from tests.swing._spec_text import SPEC_PATH, spec_template
from tests.swing.test_prompts import KR_B1_ROW
from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import render_catalyst_report
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.prompts import STRUCTURAL_GAPS_NOTE, chosen_bracket_row
from tradingagents.swing.agents.risk_critic import (
    CRITIC_SECTIONS,
    CRITIC_TEMPLATE,
    build_critic_messages,
    make_critic_node,
    render_critic_report,
    trader_rationale,
)
from tradingagents.swing.agents.trader import (
    TRADER_KR_QUOTE_CLAUSE,
    TRADER_SECTIONS,
    TRADER_STRUCTURAL_RULE,
    TRADER_TEMPLATE,
    build_trader_messages,
    make_trader_node,
    render_trader_report,
)

TRADER_KEYS = {"swing_trader_report", "swing_trader_obj", "swing_llm_log"}
HISTORICAL_FLAGS = C.RunFlags(C.LIVE_OFF, historical=True)
MEASURED_KR_RULE = (
    " The rule to name an absent section and lower your confidence does not apply to those "
    "sources, nor to what they leave blank (kr_quote NOT_PIT is why the KR status shows no "
    "after-market price): do not lower your confidence for them, do not list them as a weakness "
    "or a risk, and leave them out of the rationale."
)
CRITIC_KEYS = {"swing_critic_report", "swing_critic_obj", "swing_llm_log"}
TRADER_NO_TRADE = {"decision": "NO_TRADE", "bracket_id": "B1", "no_trade_reason": None,
                   "rationale": "r"}


def _run(monkeypatch, role, make_node, script, state):
    book = install_fake_llm(monkeypatch, {role: {"structured": script}})
    counter = SwingCallCounter(cap=16)
    return run_node(make_node(book.llm(role=role), counter), state, counter), book


def _sections_in_order(body: str, sections: tuple[str, ...]) -> bool:
    positions = [body.index(f"### {name.upper()}\n") for name in sections]
    return positions == sorted(positions)


def test_trader_prompt():
    assert spec_template("#### 4.4.6 Swing Trader", {
        "{brief_slice: header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, "
        "kr_status, track_record}": "{brief}",
        '{advocate or "(absent)"}': "{advocate}",
        '{skeptic or "(absent)"}': "{skeptic}",
    }) == TRADER_TEMPLATE
    state = full_state()
    body = assert_swing_prompt(build_trader_messages(state), market="KR", structured=True)
    assert body.startswith("You are the Swing Trader.\n" + state["instrument_context"] + "\n")
    assert ("\nAnalyst headers: Setup: grade B, preferred B1 | Catalyst: supportive; flows: "
            "accumulation | Sentiment: Mildly Bullish 6.2/10, confidence medium\n") in body
    debate = f"\nDebate:\nLong-Setup Advocate: {ADVOCATE_TEXT}\nNo-Trade Skeptic: {SKEPTIC_TEXT}\n"
    assert debate in body
    # P4B-4: the Trader reads the sections the skeptic argues from (kr_status) and the data
    # status its data_doubt reason judges, in the CIO's order
    assert TRADER_SECTIONS == (
        "header", "data_status", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow",
        "kr_status", "track_record")
    assert _sections_in_order(body, TRADER_SECTIONS)
    assert "### KR_STATUS\n" in body and "### DATA_STATUS\n" in body
    assert "### DISCLOSURES\n" not in body
    assert "the invalidation level (after the fill, a close below it exits" in body
    assert "bracket_id: always one id" in body
    assert ("- no_trade_reason: weak_setup | skeptic_stronger | catalyst_risk | "
            "extended_or_crowded | flow_against |\n  regime | data_doubt | other (NO_TRADE only).\n"
            "- rationale: 2-4 sentences naming the deciding evidence.\n") in body
    assert STRUCTURAL_GAPS_NOTE not in body and "The rule to name an absent section" not in body
    # a KR historical build (kr_quote NOT_PIT on the STRUCTURAL line): the sentence measured live
    # on the 46 P4B-1 states (spec §12.10), byte for byte
    kr_hist = build_trader_messages(full_state(flags=HISTORICAL_FLAGS))[1].content
    assert ("\n- rationale: 2-4 sentences naming the deciding evidence. " + STRUCTURAL_GAPS_NOTE
            + MEASURED_KR_RULE + "\n") in kr_hist
    # a US historical build has no kr_quote on its STRUCTURAL line: the same rule, no KR clause
    us_hist = build_trader_messages(full_state("ACME", flags=HISTORICAL_FLAGS))[1].content
    assert ("\n- rationale: 2-4 sentences naming the deciding evidence. " + STRUCTURAL_GAPS_NOTE
            + TRADER_STRUCTURAL_RULE.format(kr_quote_clause="") + "\n") in us_hist
    assert "kr_quote NOT_PIT" not in us_hist and TRADER_KR_QUOTE_CLAUSE not in us_hist
    # the rule and its KR clause are the spec's own blocks
    spec = SPEC_PATH.read_text(encoding="utf-8")
    assert "\n```\n" + TRADER_STRUCTURAL_RULE + "\n```\n" in spec
    assert "\n```\n" + TRADER_KR_QUOTE_CLAUSE + "\n```\n" in spec
    silent = {**state, "swing_debate": {"advocate": ADVOCATE_TEXT, "skeptic": "  "}}
    assert "\nNo-Trade Skeptic: (absent)\n" in build_trader_messages(silent)[1].content
    bare = build_trader_messages(quant_state())[1].content
    assert ("\nAnalyst headers: Setup: not parsed | Catalyst: not parsed | Sentiment: not parsed"
            "\nDebate:\nLong-Setup Advocate: (absent)\nNo-Trade Skeptic: (absent)\n") in bare


def test_trader_schema_is_this_menu(monkeypatch):
    _, book = _run(monkeypatch, C.ROLE_TRADER, make_trader_node, TRADER_B1, full_state())
    assert book.bound_tool()["schema"] == "SwingTraderPick"
    parameters = book.bound_tool()["parameters"]
    assert parameters["properties"]["bracket_id"]["enum"] == ["B1", "B2"]
    assert "bracket_id" in parameters["required"]
    _, book = _run(monkeypatch, C.ROLE_TRADER, make_trader_node, TRADER_B1, full_state("ACME"))
    parameters = book.bound_tool()["parameters"]
    assert parameters["properties"]["bracket_id"]["enum"] == ["B1", "B2", "B3"]
    assert "bracket_id" in parameters["required"]


def test_trader_node_outputs(monkeypatch):
    update, _ = _run(monkeypatch, C.ROLE_TRADER, make_trader_node, TRADER_B1, full_state())
    assert set(update) == TRADER_KEYS and update["swing_trader_obj"] == TRADER_B1
    assert update["swing_trader_report"].startswith(
        "**Decision**: PROPOSE\n**Bracket**: B1\n**No-trade reason**: n/a"
    )
    assert update["swing_trader_report"] == full_state()["swing_trader_report"]
    assert update["swing_trader_report"] == render_trader_report(TRADER_B1, None)
    assert update["swing_llm_log"] == [
        {"role": "swing_trader", "requests": 1, "miss_code": None}
    ]
    json.dumps(update)
    update, _ = _run(monkeypatch, C.ROLE_TRADER, make_trader_node, TRADER_NO_TRADE, full_state())
    assert update["swing_trader_obj"] == TRADER_NO_TRADE
    assert update["swing_trader_report"] == (
        "**Decision**: NO_TRADE\n**Bracket**: B1\n**No-trade reason**: n/a\n\nr"
    )
    update, _ = _run(monkeypatch, C.ROLE_TRADER, make_trader_node,
                     {**TRADER_B1, "bracket_id": " b2 "}, full_state())
    assert update["swing_trader_obj"]["bracket_id"] == "B2"  # the same id, normalized
    update, _ = _run(monkeypatch, C.ROLE_TRADER, make_trader_node,
                     {**TRADER_B1, "bracket_id": "B7"}, full_state())
    assert update["swing_trader_obj"] is None
    assert update["swing_trader_report"] == (
        "(no valid structured answer from this node: SCHEMA_INVALID)"
    )
    first = {"schema_calls": 1, "stop_reason": None, "output_tokens": 5,
             "errors": ["bracket_id:literal_error"]}
    assert update["swing_llm_log"] == [
        {"role": "swing_trader", "requests": 2, "miss_code": "SCHEMA_INVALID",
         "detail": {**first, "reask": {"kind": "validation", "first": first}}}
    ]


def test_critic_prompt():
    assert spec_template("#### 4.4.7 Swing Risk Critic", {
        "{brief_slice: header, data_status, events, kr_status}": "{brief}",
        '{report_or_absent(swing_catalyst_report, "catalyst and flow")}': "{catalyst_report}",
    }) == CRITIC_TEMPLATE
    state = full_state()
    body = assert_swing_prompt(build_critic_messages(state), market="KR", structured=True)
    assert body.startswith(
        "You are the Risk Critic. The deterministic risk gate has already passed the bracket "
        "below:"
    )
    assert "\n" + state["instrument_context"] + "\n<quant_brief>\n### HEADER\n" in body
    assert "\nChosen bracket: " + chosen_bracket_row(state, "B1") + "\n" in body
    assert chosen_bracket_row(state, "B1").endswith(KR_B1_ROW)
    assert ("\nTrader's recommendation: PROPOSE B1; rationale: " + TRADER_B1["rationale"] + "\n"
            in body)
    assert "\nCatalyst and flow report: **Catalyst bias**: supportive\n" in body
    assert "Debate:" not in body and ADVOCATE_TEXT not in body and SKEPTIC_TEXT not in body
    assert CRITIC_SECTIONS == ("header", "data_status", "events", "kr_status")
    assert _sections_in_order(body, CRITIC_SECTIONS)
    assert "### BRACKETS\n" not in body
    assert ("concern_codes (any of gap_risk, event_risk, limit_or_vi, data_gap,\nother), "
            "critique (2-4 sentences).") in body
    assert STRUCTURAL_GAPS_NOTE not in body
    historical = {**state, "swing_flags": {**state["swing_flags"], "historical": True}}
    assert STRUCTURAL_GAPS_NOTE in build_critic_messages(historical)[1].content
    b2 = with_objs(state, trader={**TRADER_B1, "bracket_id": "B2"})
    assert "\nChosen bracket: " + chosen_bracket_row(state, "B2") + "\n" in (
        build_critic_messages(b2)[1].content
    )
    assert trader_rationale(quant_state()) == "(absent)"
    bare = build_critic_messages(quant_state())[1].content
    assert ("\nTrader's recommendation: (absent); rationale: (absent)\n"
            "Catalyst and flow report: (No catalyst and flow report in this run: it is not "
            "available, not an empty finding.)\n\nverdict:") in bare
    # a catalyst miss: its R-34 marker stays in the report tree, the critic reads the absence
    missed = {**state, "swing_catalyst_obj": None,
              "swing_catalyst_report": render_catalyst_report(None, "NO_TOOL_CALL")}
    missed_body = assert_swing_prompt(build_critic_messages(missed), market="KR", structured=True)
    assert ("\nCatalyst and flow report: (No catalyst and flow report in this run: it is not "
            "available, not an empty finding.)\n\nverdict:") in missed_body
    assert "no valid structured answer" not in missed_body


def test_critic_node_outputs(monkeypatch):
    update, book = _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, CRITIC_OK, full_state())
    assert set(update) == CRITIC_KEYS
    assert update["swing_critic_obj"] == {
        "verdict": "acceptable", "concern_codes": [],
        "critique": "No execution risk beyond the stop.",
    }
    assert update["swing_critic_report"] == full_state()["swing_critic_report"]
    assert update["swing_critic_report"] == render_critic_report(CRITIC_OK, None)
    assert update["swing_llm_log"] == [
        {"role": "swing_risk_critic", "requests": 1, "miss_code": None}
    ]
    assert book.bound_tool()["schema"] == "SwingCriticPick"
    reduce = {"verdict": "reduce_risk", "concern_codes": ["GAP_RISK", "x"], "critique": "c"}
    update, _ = _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, reduce, full_state())
    assert update["swing_critic_obj"]["concern_codes"] == ["gap_risk", "other"]
    removed = {"verdict": "reduce_risk", "concern_codes": ["weak_regime", "Liquidity"],
               "critique": "c"}
    update_removed, _ = _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, removed, full_state())
    assert update_removed["swing_critic_obj"]["concern_codes"] == ["other"]
    assert update["swing_critic_report"].startswith(
        "**Verdict**: reduce_risk\n**Concerns**: gap_risk, other"
    )
    update, _ = _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, "fail", full_state())
    assert update["swing_critic_obj"] is None
    assert update["swing_llm_log"] == [
        {"role": "swing_risk_critic", "requests": 2, "miss_code": "NO_TOOL_CALL",
         "detail": {"schema_calls": 0, "stop_reason": None, "output_tokens": 5,
                    "reask": {"kind": "no_call"}}}
    ]


SENTINEL = "ZQX_SENTINEL_7731"
BAD_VERDICT = {**CRITIC_OK, "verdict": SENTINEL}


def _traced(trace: int) -> dict:
    state = full_state()
    return {**state, "swing_flags": {**state["swing_flags"], "trace": trace}}


def test_miss_line_at_trace_zero_names_the_field(monkeypatch, capsys):
    capsys.readouterr()
    update, _ = _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, [BAD_VERDICT] * 2,
                     _traced(0))
    assert update["swing_critic_obj"] is None
    err = capsys.readouterr().err
    assert err == ("[swing error] swing_risk_critic: SCHEMA_INVALID verdict:literal_error "
                   "calls=1 reask=validation\n")
    assert SENTINEL not in json.dumps(update)


def test_trace2_prints_tool_args_and_trace1_does_not(monkeypatch, capsys):
    capsys.readouterr()
    _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, [BAD_VERDICT] * 2, _traced(1))
    err = capsys.readouterr().err
    assert SENTINEL not in err and "[swing raw] " not in err
    _run(monkeypatch, C.ROLE_CRITIC, make_critic_node, [BAD_VERDICT] * 2, _traced(2))
    err = capsys.readouterr().err
    header = "[swing raw] swing_risk_critic\n"
    assert header in err and SENTINEL in err
    assert SENTINEL not in err[:err.index(header)]
    raw = err[err.index(header) + len(header):].splitlines()
    args = [json.loads(line.strip()) for line in raw if line.startswith("  {")]
    assert args == [BAD_VERDICT, BAD_VERDICT]  # the first and the re-ask reply, sorted JSON
    assert ("[swing error] swing_risk_critic: SCHEMA_INVALID verdict:literal_error calls=1 "
            "reask=validation") in err.splitlines()


def test_templates_ask_for_no_number_table():
    for template in (TRADER_TEMPLATE, CRITIC_TEMPLATE):
        assert_no_number_table_request(template)
