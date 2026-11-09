"""Swing Catalyst Flow Analyst (spec §4.4.2): catalysts, filings and KR flows in the window.

Role ``swing_catalyst_analyst`` (quick tier), static schema ``SwingCatalystPick``. It never
trades by itself: an adverse or binary_risk read reduces the tier, and a miss is the evidence
warning ``CATALYST_ANALYST_MISS`` the validator adds (the run goes on, degraded).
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
from tradingagents.swing.agents.picks import SwingCatalystPick
from tradingagents.swing.agents.prompts import (
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    TREND_RS_RETURNS,
    brief_slice,
    language_instruction,
    market_of_state,
    signal_date_of,
    swing_messages,
)

CATALYST_SECTIONS = (
    "header", "data_status", TREND_RS_RETURNS, "events", "kr_flow", "kr_status", "disclosures",
)
CATALYST_TEMPLATE = (
    "You are the Catalyst and Flow Analyst on the swing desk.\n"
    "{instrument_context}\n"
    "Signal session: {signal_date}. Holding window under review: from the next session for "
    "at most {max_time_stop}\n"
    "sessions{exit_before_clause}.\n"
    "\n"
    "{brief}\n"
    "<news>\n"
    "{swing_news}\n"
    "</news>\n"
    "\n"
    "Task:\n"
    "1. Catalysts: code already blocks known earnings, reference-price and corporate-action "
    "events -- do not\n"
    "   re-flag those. Look for what code cannot read: a ruling, a contract decision, a "
    "product launch, guidance, a\n"
    "   regulatory date named in the news or a filing. For each: tailwind, headwind, or "
    "binary gap risk. News from\n"
    "   the last 1-5 sessions outweighs older items; news already absorbed by a large move "
    "(see the returns line)\n"
    "   is not a new catalyst.\n"
    "2. Disclosures: the filings in the brief are already classified. Say whether any filing "
    "classed OTHER could\n"
    "   matter for a 2-10 session hold, and why.\n"
    "3. Flows (KR only): foreign and institutional net buying over 1/5/20 sessions as the "
    "brief gives them, whether\n"
    "   they agree with the price action in the returns line (a rise on foreign and "
    "institutional buying is\n"
    "   accumulation), and what the after-market price implies for the next open. For other\n"
    "   markets write one line saying flows are not applicable.\n"
    "\n"
    "Answer through the tool with:\n"
    "- catalyst_bias: supportive | neutral | adverse | binary_risk\n"
    "  (binary_risk = a dated event inside the window that could gap the stock either way)\n"
    "- flow_bias: accumulation | neutral | distribution | unavailable\n"
    "- narrative: at most 350 words; name each event with the date the brief or the article "
    "gives\n"
    "{no_external_tools}{lang} {id_rule}"
)


def holding_window_terms(state: Mapping[str, Any]) -> tuple[int, str]:
    """The menu's longest time stop and its ``exit_before`` clause (empty without one)."""
    quant = state["swing_quant"]
    max_time_stop = max(int(b["time_stop"]) for b in quant["menu"])
    exit_before = (quant.get("exit_before_by_ts") or {}).get(str(max_time_stop)) or {}
    if not exit_before.get("exit_before"):
        return max_time_stop, ""
    return max_time_stop, (
        f", ending before {exit_before['exit_before']} ({exit_before['reason']})"
    )


def build_catalyst_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    max_time_stop, exit_before_clause = holding_window_terms(state)
    body = CATALYST_TEMPLATE.format(
        instrument_context=state["instrument_context"],
        signal_date=signal_date_of(state),
        max_time_stop=max_time_stop,
        exit_before_clause=exit_before_clause,
        brief=brief_slice(state, *CATALYST_SECTIONS),
        swing_news=state["swing_news"],
        no_external_tools=NO_EXTERNAL_TOOLS,
        lang=language_instruction(),
        id_rule=ID_RULE,
    )
    return swing_messages(market_of_state(state), body)


def render_catalyst_report(obj: dict | None, miss_code: str | None) -> str:
    """The code-rendered pick, or the fixed miss marker (raw prose never enters state, R-34)."""
    if obj is None:
        return miss_report(miss_code)
    return (
        f"**Catalyst bias**: {obj['catalyst_bias']}\n"
        f"**Flow bias**: {obj['flow_bias']}\n\n"
        f"{obj['narrative']}"
    )


def make_catalyst_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    def catalyst_node(state: Mapping[str, Any]) -> dict:
        return run_structured_node(
            llm, counter, state, role=C.ROLE_CATALYST, schema=SwingCatalystPick,
            build_messages=build_catalyst_messages, render=render_catalyst_report,
            report_key="swing_catalyst_report", obj_key="swing_catalyst_obj",
        )

    return catalyst_node
