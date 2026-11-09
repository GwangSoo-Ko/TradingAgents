"""Swing Trader (spec §4.4.6): names one bracket id and recommends PROPOSE or NO_TRADE for it.

Role ``swing_trader`` (quick tier). The schema ``SwingTraderPick`` is built per run with a
required ``Literal`` of this run's menu ids, so a missing id or one outside the table is a
``SCHEMA_INVALID`` miss (``REVIEW [TRADER_MISS]``) and never selects another bracket's numbers.
Both decisions are recommendations (R3): the Risk Gate checks the named bracket either way, a
refusal there is ``NO_TRADE`` decided by ``RISK_GATE``, and a passing bracket goes on to the
Risk Critic and the portfolio manager, who weighs the recommendation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.messages import BaseMessage

from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import (
    SwingCallCounter,
    miss_report,
    run_structured_node,
)
from tradingagents.swing.agents.picks import trader_pick_schema
from tradingagents.swing.agents.prompts import (
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    brief_slice,
    catalyst_header,
    debate_side,
    language_instruction,
    market_of_state,
    menu_ids,
    sentiment_header,
    setup_header,
    structural_gaps_note,
    swing_messages,
)

TRADER_SECTIONS = (
    "header", "data_status", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow",
    "kr_status", "track_record",
)
TRADER_TEMPLATE = (
    "You are the Swing Trader.\n"
    "{instrument_context}\n"
    "{brief}\n"
    "Analyst headers: {setup_header} | {catalyst_header} | {sentiment_header}\n"
    "Debate:\n"
    "Long-Setup Advocate: {advocate}\n"
    "No-Trade Skeptic: {skeptic}\n"
    "\n"
    "Name ONE bracket id from the table and recommend PROPOSE or NO_TRADE for it. The id "
    "fixes everything\n"
    "executable -- entry type, trigger, limit, stop, the invalidation level (after the fill, "
    "a close below it exits\n"
    "at the next open), target, time stop and exit date; code computes the size. You write "
    "no numbers. Code checks\n"
    "the bracket you name and the portfolio manager makes the final decision, weighing your "
    "recommendation.\n"
    "- decision: PROPOSE when the bracket has a valid setup, no unanswered binary risk "
    "inside its window, and the\n"
    "  skeptic's strongest substantive objection is answered by evidence. Otherwise NO_TRADE "
    "with the closest\n"
    "  no_trade_reason. That the skeptic spoke last is not itself a reason; an unanswered "
    "substantive objection is.\n"
    "- bracket_id: always one id -- with PROPOSE the bracket to place, with NO_TRADE the "
    "bracket you would place if\n"
    "  the desk traded.\n"
    "- no_trade_reason: weak_setup | skeptic_stronger | catalyst_risk | extended_or_crowded "
    "| flow_against |\n"
    "  regime | data_doubt | other (NO_TRADE only).\n"
    "- rationale: 2-4 sentences naming the deciding evidence.{structural_gaps}\n"
    "{no_external_tools}{lang} {id_rule}"
)

# on a historical run, after the shared note: the absence rule's own carve-out for those sources
# (P4B-4: the note alone, on the no_trade_reason line, left confidence cuts for them on 41 of 46
# nights; moved to the rationale line with this rule, 3 of 46). The KR clause only where the
# STRUCTURAL line names kr_quote NOT_PIT (a US build's kr_quote is OUT_OF_SCOPE).
TRADER_STRUCTURAL_RULE = (
    " The rule to name an absent section and lower your confidence does not apply to those "
    "sources, nor to what they leave blank{kr_quote_clause}: do not lower your confidence for "
    "them, do not list them as a weakness or a risk, and leave them out of the rationale."
)
TRADER_KR_QUOTE_CLAUSE = " (kr_quote NOT_PIT is why the KR status shows no after-market price)"


def trader_structural_gaps(state: Mapping[str, Any]) -> str:
    """The shared ``STRUCTURAL_GAPS_NOTE`` plus ``TRADER_STRUCTURAL_RULE`` on a historical run
    (with ``TRADER_KR_QUOTE_CLAUSE`` when the quote source is ``NOT_PIT``), else ``""``."""
    note = structural_gaps_note(state)
    if not note:
        return ""
    sources = (state.get("swing_quant") or {}).get("sources") or {}
    clause = TRADER_KR_QUOTE_CLAUSE if sources.get("kr_quote") == C.SRC_NOT_PIT else ""
    return note + TRADER_STRUCTURAL_RULE.format(kr_quote_clause=clause)


def build_trader_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    body = TRADER_TEMPLATE.format(
        instrument_context=state["instrument_context"],
        brief=brief_slice(state, *TRADER_SECTIONS),
        setup_header=setup_header(state),
        catalyst_header=catalyst_header(state),
        sentiment_header=sentiment_header(state),
        advocate=debate_side(state, "advocate"),
        skeptic=debate_side(state, "skeptic"),
        no_external_tools=NO_EXTERNAL_TOOLS,
        lang=language_instruction(),
        id_rule=ID_RULE,
        structural_gaps=trader_structural_gaps(state),
    )
    return swing_messages(market_of_state(state), body)


def render_trader_report(obj: dict | None, miss_code: str | None) -> str:
    """The code-rendered pick, or the fixed miss marker (raw prose never enters state, R-34)."""
    if obj is None:
        return miss_report(miss_code)
    return (
        f"**Decision**: {obj['decision']}\n"
        f"**Bracket**: {obj.get('bracket_id') or 'none'}\n"
        f"**No-trade reason**: {obj.get('no_trade_reason') or 'n/a'}\n\n"
        f"{obj['rationale']}"
    )


def make_trader_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    def trader_node(state: Mapping[str, Any]) -> dict:
        return run_structured_node(
            llm, counter, state, role=C.ROLE_TRADER, schema=lambda s: trader_pick_schema(menu_ids(s)),
            build_messages=build_trader_messages, render=render_trader_report,
            report_key="swing_trader_report", obj_key="swing_trader_obj",
        )

    return trader_node
