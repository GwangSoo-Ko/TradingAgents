"""Portfolio Manager (spec §4.4.8): the spec template, the swing-sleeve block, the node update
and a schema without a bracket id."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import (
    ADVOCATE_TEXT,
    CRITIC_OK,
    PM_ENTER,
    PM_OBJECTIONS,
    PM_PASS,
    SETUP_B1,
    SKEPTIC_TEXT,
    TRADER_B1,
    install_fake_llm,
    run_node,
)
from tests.swing._llm_states import full_state, quant_state, with_objs
from tests.swing._prompt_checks import assert_no_number_table_request, assert_swing_prompt
from tests.swing._spec_text import spec_block, spec_template
from tradingagents.llm_clients.claude_structured import ANSWER_THROUGH_TOOL
from tradingagents.swing import contract as C
from tradingagents.swing.agents import decision_facts, portfolio_manager
from tradingagents.swing.agents.catalyst_analyst import CATALYST_SECTIONS
from tradingagents.swing.agents.debaters import DEBATE_SECTIONS
from tradingagents.swing.agents.decision_facts import render_decision_facts
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.miss_detail import memo_correction
from tradingagents.swing.agents.picks import SwingPMPick
from tradingagents.swing.agents.portfolio_manager import (
    LONG_TERM_NOTE,
    NO_BOOK_SLEEVE,
    PM_SECTIONS,
    PM_TEMPLATE,
    SLEEVE_TEMPLATE,
    build_pm_messages,
    build_swing_sleeve_block,
    make_pm_node,
    memo_coverage_gaps,
    render_pm_report,
)
from tradingagents.swing.agents.prompts import STRUCTURAL_GAPS_NOTE, chosen_bracket_row
from tradingagents.swing.agents.risk_critic import CRITIC_SECTIONS
from tradingagents.swing.agents.setup_analyst import SETUP_SECTIONS
from tradingagents.swing.agents.trader import TRADER_SECTIONS
from tradingagents.swing.book import book_to_state, parse_book

PM_HEADING = "#### 4.4.8 Swing Portfolio Manager"
PM_KEYS = {"swing_pm_report", "swing_pm_obj", "swing_llm_log"}
EXAMPLE_SLEEVE = (
    "**SWING SLEEVE** -- 1/5 positions open, 0 working entries, open risk\n"
    "120 bps of sleeve against a cap of 300 bps."
)


def _run(monkeypatch, script, state=None):
    book = install_fake_llm(monkeypatch, {C.ROLE_PM: {"structured": script}})
    counter = SwingCallCounter(cap=16)
    node = make_pm_node(book.llm(role=C.ROLE_PM, model="claude-opus-5-5"), counter)
    return run_node(node, full_state() if state is None else state, counter), book


def test_sleeve_block_from_the_example_book():
    assert spec_block(PM_HEADING, 1) == (
        SLEEVE_TEMPLATE + "\n[if long_term_holding] " + LONG_TERM_NOTE
    )
    state = quant_state()
    assert build_swing_sleeve_block(state) == EXAMPLE_SLEEVE
    held = parse_book(book_json(long_term_tickers=["005930.KS"]), required=True, now=None)
    long_term = {**state, "swing_book": book_to_state(held.book)}
    assert build_swing_sleeve_block(long_term) == EXAMPLE_SLEEVE + "\n" + LONG_TERM_NOTE
    assert build_swing_sleeve_block({**state, "swing_book": None}) == NO_BOOK_SLEEVE
    assert NO_BOOK_SLEEVE == (
        "**SWING SLEEVE** -- not provided in this run (no book; sleeve limits were not applied)."
    )


def test_pm_prompt(monkeypatch):
    assert spec_template(PM_HEADING, {
        "{build_swing_sleeve_block(state)}": "{sleeve_block}",
        "{brief_slice: header, data_status, regime, trend_rs, setups, brackets, events, kr_flow, "
        "kr_status, disclosures, track_record}": "{brief}",
    }) == PM_TEMPLATE
    state = full_state()
    body = assert_swing_prompt(build_pm_messages(state), market="KR", structured=True)
    assert body.startswith(
        "As the Swing Portfolio Manager you are the desk's CIO and make the final decision on "
        "this candidate: your\nENTER becomes the order."
    )
    assert ("\n" + state["instrument_context"] + "\n" + EXAMPLE_SLEEVE + "\n<quant_brief>\n"
            ) in body
    # the CIO sees every brief section but manage (a fixed text in ENTRY), design §5.4
    assert PM_SECTIONS == ("header", "data_status", "regime", "trend_rs", "setups", "brackets",
                           "events", "kr_flow", "kr_status", "disclosures", "track_record")
    positions = [body.index(f"### {name.upper()}\n") for name in PM_SECTIONS]
    assert positions == sorted(positions)
    assert "### MANAGE\n" not in body
    assert "\n" + render_decision_facts(state) + "\n" in body
    assert "\nChosen bracket: " + chosen_bracket_row(state, "B1") + "\n" in body
    for needle in (
        "\nSetup report: " + state["swing_setup_report"] + "\n",
        "\nCatalyst and flow report: " + state["swing_catalyst_report"] + "\n",
        "\nSentiment report: " + state["sentiment_report"] + "\n",
        "\nLong-Setup Advocate: " + ADVOCATE_TEXT + "\nNo-Trade Skeptic: " + SKEPTIC_TEXT + "\n",
        "\nTrader's rationale: " + TRADER_B1["rationale"] + "\n",
        "\nRisk critic's critique: " + CRITIC_OK["critique"] + "\n",
        "keep risk_tier standard unless you name a further risk.",
        "  gap_risk, event_proximity, data_gap, regime, flow, setup_quality; with standard, empty"
        " (with NO_TRADE\n  keep standard and empty)\n",
        "source is one of advocate | skeptic | setup | catalyst | sentiment | trader | critic.",
        "  weak_setup | skeptic_stronger | catalyst_risk | extended_or_crowded | flow_against |"
        " regime | data_doubt | other\n",
    ):
        assert needle in body, needle
    no_setup = {**state, "swing_setup_obj": None}
    assert ("Setup report: (No setup report in this run: it is not available, not an empty "
            "finding.)") in build_pm_messages(no_setup)[1].content
    no_critic = {**state, "swing_critic_obj": None}
    assert "\nRisk critic's critique: (absent)\n" in build_pm_messages(no_critic)[1].content
    assert STRUCTURAL_GAPS_NOTE not in body
    hist = {**state, "swing_flags": {**state["swing_flags"], "historical": True}}
    assert STRUCTURAL_GAPS_NOTE in build_pm_messages(hist)[1].content
    _, book = _run(monkeypatch, PM_ENTER, state)
    assert assert_swing_prompt(book.prompts(C.ROLE_PM)[0], market="KR", structured=True) == body
    us = assert_swing_prompt(build_pm_messages(full_state("ACME")), market="US", structured=True)
    assert "\n" + EXAMPLE_SLEEVE + "\n" in us


def test_decision_facts_example_is_the_spec_block():
    assert render_decision_facts(full_state()) == spec_block(PM_HEADING, 2)


def test_decision_facts_cases():
    refused = with_objs(full_state(), setup={**SETUP_B1, "overall_grade": "no_setup"},
                        trader={**TRADER_B1, "decision": "NO_TRADE",
                                "no_trade_reason": "skeptic_stronger"},
                        critic={"verdict": "reject", "concern_codes": ["gap_risk"],
                                "critique": "c"})
    lines = render_decision_facts(refused).splitlines()
    for line in ("- Setup: grade no_setup, preferred B1",
                 "- Trader: NO_TRADE B1 (skeptic_stronger)",
                 "- Risk critic: reject; concern codes: gap_risk",
                 "Tier: code forces reduced (TIER_REDUCED_CRITIC, TIER_REDUCED_SETUP_C); your "
                 "risk_tier cannot raise it.",
                 "Sizing of B1 at reduced: risk 25 bps of sleeve, position at most 2000 bps of "
                 "sleeve."):
        assert line in lines, line
    assert "/10" not in render_decision_facts(full_state())    # no model-made score here
    live = render_decision_facts(full_state(flags=C.RunFlags("entry")))
    assert ("Execution: executable -- an ENTER becomes the order for the next session."
            in live.splitlines())
    state = full_state()
    hist = {**state, "swing_flags": {**state["swing_flags"], "historical": True}}
    assert ("Execution: shadow (ENTRY_DISABLED, HISTORICAL) -- an ENTER becomes a shadow plan "
            "scored by the same rules; no order is sent.") in render_decision_facts(hist)
    missed = {**state, "swing_catalyst_obj": None, "swing_llm_log": [
        {**e, "miss_code": "SCHEMA_INVALID"} if e["role"] == C.ROLE_CATALYST else e
        for e in state["swing_llm_log"]]}
    text = render_decision_facts(missed)
    assert "Node misses: swing_catalyst_analyst SCHEMA_INVALID." in text.splitlines()
    assert "- Catalyst: not parsed" in text and "TIER_REDUCED_EVIDENCE_MISS" in text


def test_role_inputs_are_the_role_section_tuples():
    sections = [row[1] for row in decision_facts.ROLE_INPUTS]
    assert len(sections) == 7 and sections[2] == ()        # the Sentiment row reads no brief
    for got, tup in zip(sections[:2] + sections[3:],
                        (SETUP_SECTIONS, CATALYST_SECTIONS, DEBATE_SECTIONS, TRADER_SECTIONS,
                         CRITIC_SECTIONS, decision_facts.PM_SECTIONS), strict=True):
        assert got is tup
    assert portfolio_manager.PM_SECTIONS is decision_facts.PM_SECTIONS


def test_decision_facts_never_raise():
    base = full_state()
    q = base["swing_quant"]
    clean = render_decision_facts(base).splitlines()
    cases = {
        "gate None": {**base, "swing_gate": None},
        "gate without id": {**base, "swing_gate": {"passed": True, "codes": []}},
        "trader id off the menu": {**base, "swing_trader_obj": {**TRADER_B1, "bracket_id": "B9"}},
        "gap NaN": {**base, "swing_quant": {**q, "levels": {**q["levels"],
                                                            "gap_p99_adverse": float("nan")}}},
        "gap None": {**base, "swing_quant": {**q, "levels": {**q["levels"],
                                                             "gap_p99_adverse": None}}},
        "menu item unreadable": {**base, "swing_quant": {**q, "menu": [{"bracket_id": "B1"}]}},
        "pregate without flags": {**base, "swing_pregate": {"passed": True, "codes": []}},
        "log without miss_code": {**base, "swing_llm_log": [{"role": C.ROLE_SETUP,
                                                             "requests": 1}]},
        "sentiment unparsed": {**base, "sentiment_report": "free text without a header"},
        "critic codes None": {**base, "swing_critic_obj": {
            "verdict": "reduce_risk", "concern_codes": None, "critique": "c"}},
        "no debate": {k: v for k, v in base.items() if k != "swing_debate"},
    }
    for name, state in cases.items():
        lines = render_decision_facts(state).splitlines()
        assert (lines[0], lines[-1]) == ("<decision_facts>", "</decision_facts>"), name
        assert len(lines) == len(clean), name                # a broken part is one n/a line
    assert "Sizing of B9: n/a." in render_decision_facts(cases["trader id off the menu"])
    assert "Sizing of B1: n/a." in render_decision_facts(cases["menu item unreadable"])
    for name in ("gap NaN", "gap None"):                     # sizing_for reads them as no gap
        assert render_decision_facts(cases[name]).splitlines()[10].startswith(
            "Sizing of B1: standard -- risk 50 bps of sleeve"), name
    assert "- Sentiment: not parsed" in render_decision_facts(cases["sentiment unparsed"])
    lines = render_decision_facts(cases["critic codes None"]).splitlines()
    assert "- Risk critic: reduce_risk; concern codes: none" in lines
    assert ("Tier: code forces reduced (TIER_REDUCED_CRITIC); your risk_tier cannot raise it."
            in lines)
    assert ("Tier: code forces reduced (TIER_REDUCED_EVIDENCE_MISS); your risk_tier cannot raise "
            "it.") in render_decision_facts(cases["no debate"]).splitlines()


def test_pm_node_outputs(monkeypatch):
    update, _ = _run(monkeypatch, PM_ENTER)
    assert set(update) == PM_KEYS and update["swing_pm_obj"] == PM_ENTER
    assert update["swing_pm_report"].startswith(
        "**Decision**: ENTER\n**Risk tier**: standard\n**Reduced for**: none\n"
        "**No-trade reason**: n/a"
    )
    assert update["swing_pm_report"] == full_state()["swing_pm_report"]
    assert update["swing_pm_report"] == render_pm_report(PM_ENTER, None)
    assert update["swing_llm_log"] == [
        {"role": "swing_portfolio_manager", "requests": 1, "miss_code": None}
    ]
    json.dumps(update)
    objections = [{"source": source, "issue": "i", "response": "r"}
                  for source in (" Advocate ", "trader", "critic")]
    update, _ = _run(monkeypatch, {"decision": "NO_TRADE", "no_trade_reason": " Regime ",
                                   "decisive_evidence": "e", "objections": objections,
                                   "would_be_wrong_if": "w", "thesis": "t"})
    assert update["swing_pm_obj"] == {
        "decision": "NO_TRADE", "risk_tier": "standard", "reduced_for": [],
        "no_trade_reason": "regime", "decisive_evidence": "e",
        "objections": [{"source": "advocate", "issue": "i", "response": "r"},
                       {"source": "trader", "issue": "i", "response": "r"},
                       {"source": "critic", "issue": "i", "response": "r"}],
        "would_be_wrong_if": "w", "thesis": "t"}
    update, _ = _run(monkeypatch, "cut")
    assert update["swing_pm_obj"] is None
    assert update["swing_pm_report"] == "(no valid structured answer from this node: CUT_SHORT)"
    assert update["swing_llm_log"] == [
        {"role": "swing_portfolio_manager", "requests": 1, "miss_code": "CUT_SHORT",
         "detail": {"schema_calls": 0, "stop_reason": "max_tokens", "output_tokens": 5}}
    ]


def test_pm_schema_has_no_bracket_id(monkeypatch):
    _, book = _run(monkeypatch, PM_ENTER)
    assert book.bound_tool()["schema"] == "SwingPMPick"
    assert "bracket_id" not in book.bound_tool()["parameters"]["properties"]
    assert set(book.bound_tool()["parameters"]["properties"]) == {
        "decision", "risk_tier", "reduced_for", "no_trade_reason", "decisive_evidence",
        "objections", "would_be_wrong_if", "thesis"}


def test_templates_ask_for_no_number_table():
    for template in (PM_TEMPLATE, SLEEVE_TEMPLATE, LONG_TERM_NOTE):
        assert_no_number_table_request(template)


def test_memo_schema_rules():
    base = {k: v for k, v in PM_ENTER.items() if k != "reduced_for"}
    assert SwingPMPick.model_validate(base).reduced_for == []
    assert SwingPMPick.model_validate({**base, "risk_tier": "reduced",
                                       "reduced_for": [" Gap_Risk ", "flow", "gap_risk"]}
                                      ).reduced_for == ["gap_risk", "flow"]
    assert SwingPMPick.model_validate({**base, "no_trade_reason": "regime"}).no_trade_reason is None
    no_trade = {**base, "decision": "NO_TRADE", "no_trade_reason": "regime"}
    for odd in ({**no_trade, "risk_tier": "reduced"},                  # a NO_TRADE's tier is moot
                {**no_trade, "reduced_for": ["regime"]},
                {**no_trade, "risk_tier": "reduced", "reduced_for": ["regime"]},
                {**no_trade, "reduced_for": ["event_risk"]},       # outside the list: moot
                {**no_trade, "reduced_for": ["liquidity", "other"]},
                {**no_trade, "risk_tier": None},
                {**no_trade, "risk_tier": "none"},
                {**no_trade, "risk_tier": "Reduced"}):
        pick = SwingPMPick.model_validate(odd)
        assert (pick.risk_tier, pick.reduced_for) == ("standard", [])
    for bad in ({**base, "decision": "NO_TRADE"},                      # no reason
                {**base, "risk_tier": "reduced"},                      # reduced, nothing named
                {**base, "reduced_for": ["gap_risk"]},                 # standard, something named
                {**base, "risk_tier": "reduced", "reduced_for": ["vibes"]},
                {**base, "risk_tier": None},                           # an ENTER's tier matters
                {**base, "decisive_evidence": "  "},
                {**base, "objections": [{"source": "pm", "issue": "i", "response": "r"}]}):
        with pytest.raises(ValidationError):
            SwingPMPick.model_validate(bad)


def test_objection_sources_and_reduced_for_spellings():
    spelled = [" Risk Critic ", "risk_critic", "Long-Setup Advocate", "No-Trade Skeptic",
               "setup_analyst", "Catalyst and Flow Analyst", "sentiment analyst", "swing_trader",
               "SKEPTIC", "the critic's concern"]
    memo = SwingPMPick.model_validate({**PM_ENTER, "objections": [
        {"source": x, "issue": "i", "response": "r"} for x in spelled]})
    assert [o.source for o in memo.objections] == [
        "critic", "critic", "advocate", "skeptic", "setup", "catalyst", "sentiment", "trader",
        "skeptic", "critic"]
    for bad in ("pm", "portfolio_manager", "CIO", ""):
        with pytest.raises(ValidationError):
            SwingPMPick.model_validate({**PM_ENTER, "objections": [
                {"source": bad, "issue": "i", "response": "r"}]})
    reduced = SwingPMPick.model_validate({**PM_ENTER, "risk_tier": "reduced",
                                          "reduced_for": ["Event proximity", "data-gap", "REGIME"]})
    assert reduced.reduced_for == ["event_proximity", "data_gap", "regime"]


def test_memo_coverage_gaps():
    state = full_state()
    assert memo_coverage_gaps(state, PM_ENTER) == []
    assert memo_coverage_gaps(state, {**PM_ENTER, "objections": []}) == ["skeptic"]
    refused = with_objs(state, setup={**SETUP_B1, "overall_grade": "no_setup"},
                        trader={**TRADER_B1, "decision": "NO_TRADE"},
                        critic={"verdict": "reject", "concern_codes": ["gap_risk", "event_risk"],
                                "critique": "c"},
                        debate={"advocate": ADVOCATE_TEXT, "skeptic": SKEPTIC_TEXT})
    only_skeptic = {**PM_ENTER, "objections": [PM_OBJECTIONS[1]]}
    assert memo_coverage_gaps(refused, only_skeptic) == [
        "critic:gap_risk", "critic:event_risk", "setup", "trader", "critic"]
    pm_pass = {**PM_ENTER, "decision": "NO_TRADE", "no_trade_reason": "regime", "objections": []}
    assert memo_coverage_gaps(state, pm_pass) == ["advocate", "trader", "critic"]


def test_memo_coverage_accepts_spellings_and_skips_silent_sides():
    state = with_objs(full_state(), critic={"verdict": "reduce_risk",
                                            "concern_codes": ["gap_risk", "event_risk"],
                                            "critique": "c"},
                      debate={"advocate": ADVOCATE_TEXT, "skeptic": SKEPTIC_TEXT})
    memo = {**PM_ENTER, "objections": [
        PM_OBJECTIONS[1],
        {"source": "critic", "issue": "Gap-risk on the open", "response": "The limit caps it."},
        {"source": "critic", "issue": "The filing", "response": "Answers the EVENT RISK."},
        {"source": "sentiment", "issue": "extra", "response": "extra"}]}
    assert memo_coverage_gaps(state, memo) == []
    silent = with_objs(full_state(), debate={"advocate": "", "skeptic": ""})
    assert memo_coverage_gaps(silent, {**PM_ENTER, "objections": []}) == []


def test_memo_coverage_survives_degenerate_state():
    state = full_state()
    state["swing_critic_obj"] = {"verdict": "reduce_risk", "concern_codes": None, "critique": "c"}
    del state["swing_debate"]
    empty = {**PM_ENTER, "objections": []}
    assert memo_coverage_gaps(state, empty) == []
    bare = {**state, "swing_setup_obj": None, "swing_trader_obj": None, "swing_critic_obj": None}
    assert memo_coverage_gaps(bare, empty) == []
    assert memo_coverage_gaps(bare, {**empty, "decision": "NO_TRADE",
                                     "no_trade_reason": "regime"}) == []


# -- P4B3-06: one re-ask after the CIO memo check --

MEMO_GAP = {**PM_ENTER, "objections": []}          # full_state(): the skeptic spoke, unanswered
MEMO_SENTINEL = "ZQX_SENTINEL_7731"
MEMO_GAP_FIRST = {"kind": "memo", "first": {"memo_gaps": ["skeptic"]}}
MEMO_MISS_LINE = "[swing error] swing_portfolio_manager: SCHEMA_INVALID MemoCoverageError\n"


def test_memo_reask_recovers_and_keeps_a_flipped_decision(monkeypatch, capsys):
    update, book = _run(monkeypatch, [MEMO_GAP, PM_PASS])
    assert update["swing_pm_obj"]["decision"] == "NO_TRADE"
    entry = update["swing_llm_log"][0]
    assert (entry["requests"], entry["miss_code"]) == (2, None)
    assert entry["detail"] == {"reask": {**MEMO_GAP_FIRST, "first_decision": "ENTER"}}
    corr = book.calls[1]["messages"][-1][1]
    assert "`skeptic`" in corr and "ENTER" not in corr and "NO_TRADE" not in corr
    assert corr == memo_correction(["skeptic"], name="SwingPMPick")
    assert len(book.calls) == 2 and capsys.readouterr().err == ""


def test_memo_reask_same_decision_has_no_first_decision(monkeypatch):
    update, book = _run(monkeypatch, [MEMO_GAP, PM_ENTER])
    assert update["swing_pm_obj"]["decision"] == "ENTER"
    assert update["swing_llm_log"] == [
        {"role": "swing_portfolio_manager", "requests": 2, "miss_code": None,
         "detail": {"reask": MEMO_GAP_FIRST}}]
    assert len(book.calls) == 2
    first, second = book.calls  # one schema call per reply, the R10 order (ruling P4B-3)
    assert first["tool_choice"] == second["tool_choice"] == {
        "type": "auto", "disable_parallel_tool_use": True}
    assert second["messages"][:-1] == first["messages"]
    assert second["messages"][-2] == ("human", ANSWER_THROUGH_TOOL.format(name="SwingPMPick"))


def test_memo_reask_that_fails_again_is_pm_miss(monkeypatch, capsys):
    update, book = _run(monkeypatch, MEMO_GAP)
    assert update["swing_pm_obj"] is None
    assert update["swing_pm_report"] == (
        "(no valid structured answer from this node: SCHEMA_INVALID)")
    entry = update["swing_llm_log"][0]
    assert (entry["requests"], entry["miss_code"]) == (2, "SCHEMA_INVALID")
    assert entry["detail"]["memo_gaps"] == ["skeptic"]
    assert entry["detail"]["reask"]["kind"] == "memo"
    assert entry["detail"] == {"schema_calls": 1, "stop_reason": None, "output_tokens": 5,
                               "memo_gaps": ["skeptic"], "reask": MEMO_GAP_FIRST}
    assert len(book.calls) == 2
    assert capsys.readouterr().err == MEMO_MISS_LINE


def test_memo_check_after_a_prose_reask_is_not_reasked(monkeypatch, capsys):
    update, book = _run(monkeypatch, ["fail", MEMO_GAP])
    assert update["swing_pm_obj"] is None
    entry = update["swing_llm_log"][0]
    assert (entry["requests"], entry["miss_code"]) == (2, "SCHEMA_INVALID")
    assert entry["detail"] == {
        "reask": {"kind": "no_call", "stop_reason": None, "output_tokens": 5},
        "memo_gaps": ["skeptic"]}
    assert len(book.calls) == 2
    assert capsys.readouterr().err == MEMO_MISS_LINE


def test_memo_reask_skipped_on_budget(monkeypatch, capsys):
    book = install_fake_llm(monkeypatch, {C.ROLE_PM: {"structured": [MEMO_GAP, PM_ENTER]}})
    counter = SwingCallCounter(cap=1)
    node = make_pm_node(book.llm(role=C.ROLE_PM, model="claude-opus-5-5"), counter)
    update = run_node(node, full_state(), counter)
    assert update["swing_pm_obj"] is None
    assert update["swing_llm_log"] == [
        {"role": "swing_portfolio_manager", "requests": 1, "miss_code": "SCHEMA_INVALID",
         "detail": {"memo_gaps": ["skeptic"], "reask_skipped": "budget"}}]
    assert len(book.calls) == 1
    assert capsys.readouterr().err == MEMO_MISS_LINE


def test_memo_reask_provider_error_is_llm_error(monkeypatch, capsys):
    update, book = _run(monkeypatch, [MEMO_GAP, "raise"])     # the node returns, never raises
    assert update["swing_pm_obj"] is None
    assert update["swing_pm_report"] == "(no valid structured answer from this node: LLM_ERROR)"
    assert update["swing_llm_log"] == [
        {"role": "swing_portfolio_manager", "requests": 2, "miss_code": "LLM_ERROR",
         "detail": {"reask": MEMO_GAP_FIRST}}]
    assert len(book.calls) == 2
    assert capsys.readouterr().err == (
        "[swing error] swing_portfolio_manager: LLM_ERROR RuntimeError\n")


def test_memo_reask_invalid_second_reply_has_no_error_object(monkeypatch, capsys):
    update, _ = _run(monkeypatch, [MEMO_GAP, {**MEMO_GAP, "decision": MEMO_SENTINEL}])
    assert update["swing_pm_obj"] is None
    entry = update["swing_llm_log"][0]
    assert (entry["requests"], entry["miss_code"]) == (2, "SCHEMA_INVALID")
    assert entry["detail"] == {"schema_calls": 1, "stop_reason": None, "output_tokens": 5,
                               "errors": ["decision:literal_error"], "reask": MEMO_GAP_FIRST}
    err = capsys.readouterr().err
    # the code-built line (no exception object: a ValidationError never rides in error, R5)
    assert err == ("[swing error] swing_portfolio_manager: SCHEMA_INVALID decision:literal_error"
                   " calls=1 reask=memo\n")
    assert MEMO_SENTINEL not in err and MEMO_SENTINEL not in json.dumps(update["swing_llm_log"])


@pytest.mark.parametrize(("second", "miss_code", "line"), [
    ("fail", "NO_TOOL_CALL", "NO_TOOL_CALL calls=0 reask=memo"),
    ("empty", "NO_TOOL_CALL", "NO_TOOL_CALL calls=0 reask=memo"),
    ("cut", "CUT_SHORT", "CUT_SHORT calls=0 stop=max_tokens reask=memo"),
    ("refuse", "CUT_SHORT", "CUT_SHORT calls=0 stop=refusal reask=memo"),
    ({"tool_calls": [PM_ENTER, PM_ENTER]}, "SCHEMA_INVALID", "SCHEMA_INVALID calls=2 reask=memo"),
    ({"other_tool": PM_ENTER}, "NO_TOOL_CALL", "NO_TOOL_CALL calls=0 reask=memo")])
def test_memo_reask_second_reply_is_judged_and_never_reasked(monkeypatch, capsys, second,
                                                             miss_code, line):
    """The memo re-ask's second reply is judged like any reply and never asked a third time.
    The third scripted reply is never consumed, so a third request fails the test."""
    update, book = _run(monkeypatch, [MEMO_GAP, second, PM_ENTER])
    assert update["swing_pm_obj"] is None and len(book.calls) == 2
    entry = update["swing_llm_log"][0]
    assert (entry["requests"], entry["miss_code"]) == (2, miss_code)
    assert entry["detail"]["reask"] == MEMO_GAP_FIRST
    assert capsys.readouterr().err == f"[swing error] swing_portfolio_manager: {line}\n"


def test_memo_reask_traces_the_second_reply_at_trace_2(monkeypatch, capsys):
    state = {**full_state(), "swing_flags": {"trace": 2}}
    update, _ = _run(monkeypatch, [MEMO_GAP, PM_ENTER], state=state)
    assert update["swing_pm_obj"]["decision"] == "ENTER"
    err = capsys.readouterr().err
    assert err.count("[swing raw] swing_portfolio_manager\n") == 2
    first, second = err.split("[swing raw] swing_portfolio_manager\n")[1:]
    assert '"objections": []' in first and '"objections": []' not in second
    assert "The limit caps the chase." in second


def test_memo_coverage_error_carries_its_gaps():
    exc = portfolio_manager.MemoCoverageError(["skeptic", "critic:gap_risk"])
    assert exc.gaps == ("skeptic", "critic:gap_risk")
    assert str(exc) == "memo misses: skeptic, critic:gap_risk"
    with pytest.raises(portfolio_manager.MemoCoverageError) as raised:
        portfolio_manager.check_memo(full_state(), MEMO_GAP)
    assert raised.value.gaps == ("skeptic",)


def test_pm_report_renders_the_memo():
    assert render_pm_report(PM_ENTER, None) == (
        "**Decision**: ENTER\n**Risk tier**: standard\n**Reduced for**: none\n"
        "**No-trade reason**: n/a\n\n"
        "**Decisive evidence**: S1 closes in the upper half of its base under the 20-session "
        "high.\n\n**Objections answered**:\n"
        + "".join(f"- {o['source']}: {o['issue']} -- {o['response']}\n" for o in PM_OBJECTIONS)
        + "\n**Would be wrong if**: A close below the S1 invalidation level after the fill.\n\n"
        "**Thesis**: Breakout over the base; the ATR stop protects a failed break.")


def test_pm_template_states_exits_gaps_and_retry_levels():
    """P4B1-13a: the CIO states an exit by its own number, never lets the stop or the
    invalidation cap a gap, and reads each same-level retry at its own level."""
    flat = " ".join(PM_TEMPLATE.split())
    for needle in (
        "use its own number",
        "a close below the bracket's invalidation level -- not the signal close, the trigger, a "
        "high or the breakout level -- exits at the next open.",
        "Neither the stop nor the invalidation caps a gap",
        "an open at or below the stop exits at that open",
        "SAME-LEVEL RETRIES lists the recent plans of the same setup kind and entry kind near "
        "tonight's level (its header names the window), each row with its own entry level;",
        "a plan the track record shows but that list does not is not a same-level retry: it was "
        "at another level, of another setup or entry kind, or older than the window.",
    ):
        assert needle in flat, needle
    # P4B1-13a review: the list's own filters bound the inference, never "every plan" or "was at
    # another level" alone (a track-record plan of another setup kind or an older one is not).
    assert "lists every plan" not in flat and "does not was at another level" not in flat
    assert "Neither the stop nor the\n" in PM_TEMPLATE
    assert max(len(line) for line in PM_TEMPLATE.split("\n")) <= 121   # the longest before
