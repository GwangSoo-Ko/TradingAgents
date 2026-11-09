"""Swing Risk Critic (spec §4.4.7): the execution risk of the one bracket the gate passed.

Role ``swing_risk_critic`` (quick tier), static schema ``SwingCriticPick``. Its scope is narrow
on purpose: gap (the invalidation level included), event meaning, limit and VI dynamics, a data
gap -- never the gate's checks, the setup thesis, the regime or the flows. Every verdict is a
recommendation the portfolio manager weighs: the router sends all three to the PM, and the
validator reduces the tier for reduce_risk and reject when the PM enters; a miss is
``REVIEW [CRITIC_MISS]``.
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
from tradingagents.swing.agents.picks import SwingCriticPick
from tradingagents.swing.agents.prompts import (
    ABSENT,
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    brief_slice,
    chosen_bracket_row,
    language_instruction,
    market_of_state,
    report_or_absent,
    structural_gaps_note,
    swing_messages,
    trader_recommendation,
)

CRITIC_SECTIONS = ("header", "data_status", "events", "kr_status")
CRITIC_TEMPLATE = (
    "You are the Risk Critic. The deterministic risk gate has already passed the "
    "bracket below: R:R net of costs,\n"
    "stop distance in ATR, price-limit headroom, liquidity, the event window and "
    "designations are checked and are\n"
    "not yours to re-check or dispute. Do not re-argue the setup thesis, the "
    "regime or the flows either: the\n"
    "portfolio manager weighs those. Judge only the execution risk of THIS bracket "
    "that code cannot measure:\n"
    "- Gap risk: does the after-market price (KR), a pending filing or the news "
    "point to the next open gapping\n"
    "  through the limit price (a cancelled or chased entry), through the stop, or "
    "below the invalidation level?\n"
    "- Event meaning: something the news shows is already moving that the event "
    "list does not contain (a\n"
    "  preliminary result, guidance, a ruling).\n"
    "- Limit and VI dynamics: theme-stock moves where VI pauses and limit moves "
    "make the entry or the stop\n"
    "  unreliable.\n"
    "- A data gap that matters for this specific trade.{structural_gaps}\n"
    "{instrument_context}\n"
    "{brief}\n"
    "Chosen bracket: {bracket_row}\n"
    "Trader's recommendation: {trader_recommendation}; rationale: "
    "{trader_rationale}\n"
    "Catalyst and flow report: {catalyst_report}\n"
    "\n"
    "verdict: acceptable | reduce_risk | reject. Your verdict is a recommendation "
    "to the portfolio manager, who\n"
    "decides: reject recommends no trade and needs a specific, evidenced risk -- "
    "general uncertainty is what the\n"
    "stop is for; if the trade is entered anyway, reject forces the reduced tier. "
    "reduce_risk forces the reduced\n"
    "tier, which halves the risk budget.\n"
    "Answer through the tool with: verdict, concern_codes (any of gap_risk, "
    "event_risk, limit_or_vi, data_gap,\n"
    "other), critique (2-4 sentences).\n"
    "{no_external_tools}{lang} {id_rule}"
)


def _trader_obj(state: Mapping[str, Any]) -> Mapping[str, Any]:
    trader = state["swing_trader_obj"]
    return trader if isinstance(trader, Mapping) else {}


def trader_rationale(state: Mapping[str, Any]) -> str:
    """The trader's rationale, or ``"(absent)"`` when there is no trader object."""
    text = _trader_obj(state).get("rationale")
    return text.strip() if isinstance(text, str) and text.strip() else ABSENT


def _catalyst_report(state: Mapping[str, Any]) -> str:
    """The catalyst report when the Catalyst node left a valid object, else ``""``.

    A miss keeps ruling R-34's fixed marker in the report key for the report tree; the critic
    reads it as an absent report (spec §4.4.7), never as the diagnostic code.
    """
    if state.get("swing_catalyst_obj") is None:
        return ""
    return state["swing_catalyst_report"]


def build_critic_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    body = CRITIC_TEMPLATE.format(
        structural_gaps=structural_gaps_note(state),
        instrument_context=state["instrument_context"],
        brief=brief_slice(state, *CRITIC_SECTIONS),
        bracket_row=chosen_bracket_row(state, _trader_obj(state).get("bracket_id")),
        trader_recommendation=trader_recommendation(state),
        trader_rationale=trader_rationale(state),
        catalyst_report=report_or_absent(_catalyst_report(state), "catalyst and flow"),
        no_external_tools=NO_EXTERNAL_TOOLS,
        lang=language_instruction(),
        id_rule=ID_RULE,
    )
    return swing_messages(market_of_state(state), body)


def render_critic_report(obj: dict | None, miss_code: str | None) -> str:
    """The code-rendered pick, or the fixed miss marker (raw prose never enters state, R-34)."""
    if obj is None:
        return miss_report(miss_code)
    concerns = ", ".join(obj.get("concern_codes") or []) or "none"
    return f"**Verdict**: {obj['verdict']}\n**Concerns**: {concerns}\n\n{obj['critique']}"


def make_critic_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    def critic_node(state: Mapping[str, Any]) -> dict:
        return run_structured_node(
            llm, counter, state, role=C.ROLE_CRITIC, schema=SwingCriticPick,
            build_messages=build_critic_messages, render=render_critic_report,
            report_key="swing_critic_report", obj_key="swing_critic_obj",
        )

    return critic_node
