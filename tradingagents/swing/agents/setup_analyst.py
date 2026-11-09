"""Swing Setup Analyst (spec §4.4.1): grades this run's code-built setups, prefers one bracket.

Role ``swing_setup_analyst`` (quick tier), schema ``SwingSetupPick`` built per run from this
run's menu ids. The grade is advisory (P4B-1, R2): every grade, ``no_setup`` included, goes on to
the Catalyst and the portfolio manager weighs it; the validator reduces the tier of an ENTER for
grade C or ``no_setup`` (``TIER_REDUCED_SETUP_C``). Only a miss ends the run, as
``REVIEW [SETUP_ANALYST_MISS]``.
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
from tradingagents.swing.agents.picks import setup_pick_schema
from tradingagents.swing.agents.prompts import (
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    brief_slice,
    language_instruction,
    market_of_state,
    menu_ids,
    signal_date_of,
    swing_messages,
)

SETUP_SECTIONS = ("header", "data_status", "regime", "trend_rs", "setups", "brackets")
SETUP_TEMPLATE = (
    "You are the Setup Analyst on the swing desk.\n"
    "{instrument_context}\n"
    "Signal session: {signal_date}. The scanner and the bracket builder are code; you judge "
    "their output, you do\n"
    "not look for new setups.\n"
    "\n"
    "{brief}\n"
    "\n"
    "Task:\n"
    "1. Regime: does the index regime in the brief support long swing entries now? A "
    "RESTRICTED regime lowers every grade.\n"
    "2. For each setup id: is it a clean example of its kind or a marginal one? Passing the "
    "conditions the brief lists\n"
    "   for every candidate of its kind does not separate candidates, nor do the score terms "
    "it says every candidate\n"
    "   earns: grade the evidence beyond them -- the stock's own score terms beyond the "
    "scanner, how far inside the\n"
    "   scanner limits the values sit (its limits line: for a BREAKOUT base tightness, "
    "extension above EMA10 and\n"
    "   distance to the 20-session high; for a PULLBACK depth, RSI14 and volume after the "
    "high), the\n"
    "   distance to the trigger level in ATR, and the pre-signal volume lines in TREND_RS, "
    "whose trend code states\n"
    "   (the signal session's own volume is provisional and must not decide anything).\n"
    "3. Code has already checked, for each bracket id, its stop basis (a structure stop that "
    "failed the risk gate is\n"
    "   listed as not offered, with its codes), its target basis (HORIZON_CAP or a named "
    "RESISTANCE) and that its\n"
    "   trigger is within one session's reach; take these as facts. Judge whether the setup's "
    "evidence suits the\n"
    "   bracket's stop distance and time stop.\n"
    "4. After the fill, a close below the setup's invalidation level exits at the next open; "
    "code enforces that from\n"
    "   the fill session on. Name any other price behaviour in the first 1-3 sessions that "
    "would show the setup\n"
    "   failed, by reference to the brief's levels.\n"
    "Grade A only when regime, structure, volume and relative strength all agree; B when one "
    "is soft; C when the\n"
    "setup exists but is marginal; no_setup when nothing is tradeable. no_setup is an "
    "ordinary answer and, like\n"
    "every grade, a recommendation: the run continues and the portfolio manager weighs it; if "
    "the trade is entered\n"
    "anyway, no_setup forces the reduced tier as grade C does. Do not copy numbers into a "
    "table: the brief already\n"
    "has them; refer to ids.\n"
    "\n"
    "Answer through the tool with:\n"
    "- overall_grade: A | B | C | no_setup\n"
    "- preferred_bracket_id: the bracket you would choose, or null\n"
    "- narrative: your analysis, at most 350 words\n"
    "{no_external_tools}{lang} {id_rule}"
)


def build_setup_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    body = SETUP_TEMPLATE.format(
        instrument_context=state["instrument_context"],
        signal_date=signal_date_of(state),
        brief=brief_slice(state, *SETUP_SECTIONS),
        no_external_tools=NO_EXTERNAL_TOOLS,
        lang=language_instruction(),
        id_rule=ID_RULE,
    )
    return swing_messages(market_of_state(state), body)


def render_setup_report(obj: dict | None, miss_code: str | None) -> str:
    """The code-rendered pick, or the fixed miss marker (raw prose never enters state, R-34)."""
    if obj is None:
        return miss_report(miss_code)
    return (
        f"**Setup grade**: {obj['overall_grade']}\n"
        f"**Preferred bracket**: {obj.get('preferred_bracket_id') or 'none'}\n\n"
        f"{obj['narrative']}"
    )


def make_setup_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    def setup_node(state: Mapping[str, Any]) -> dict:
        return run_structured_node(
            llm, counter, state, role=C.ROLE_SETUP, schema=lambda s: setup_pick_schema(menu_ids(s)),
            build_messages=build_setup_messages, render=render_setup_report,
            report_key="swing_setup_report", obj_key="swing_setup_obj",
        )

    return setup_node
