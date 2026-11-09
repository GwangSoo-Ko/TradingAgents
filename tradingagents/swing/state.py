"""Swing graph state (spec §2.6): every key declared, every value JSON-native.

``SwingAgentState`` does not extend the long-term ``AgentState``: position/portfolio/past context
and the long-term debate states are deliberately absent, so a mis-wired long-term node fails
instead of silently reading account data. langgraph drops undeclared keys, so all 41 are declared.
"""

from __future__ import annotations

import operator
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, TypedDict

from langgraph.graph import MessagesState

from tradingagents.swing import contract as C


class SwingDebate(TypedDict):
    advocate: str
    skeptic: str


class SwingAgentState(MessagesState):
    company_of_interest: str
    trade_date: str
    asset_type: str
    instrument_context: str
    sentiment_report: str
    swing_mode: str
    swing_run_id: str
    swing_as_of: str
    swing_flags: dict
    swing_book: dict | None
    swing_position: dict | None
    swing_manage_since: str | None
    swing_track_record: str
    swing_prior_plans: list[dict]
    swing_quant: dict
    swing_brief: dict
    swing_news: str
    swing_pregate: dict
    swing_setup_report: str
    swing_setup_obj: dict | None
    swing_catalyst_report: str
    swing_catalyst_obj: dict | None
    swing_debate: SwingDebate
    swing_trader_report: str
    swing_trader_obj: dict | None
    swing_gate: dict
    swing_critic_report: str
    swing_critic_obj: dict | None
    swing_pm_report: str
    swing_pm_obj: dict | None
    swing_quant_pick: dict | None
    swing_manage_precheck: dict
    swing_manage_catalyst_report: str
    swing_review_report: str
    swing_review_obj: dict | None
    swing_llm_log: Annotated[list[dict], operator.add]
    swing_outcome: str
    swing_plan: dict
    swing_final_md: str
    swing_eval: dict | None


def initial_state(
    *,
    ticker: str,
    trade_date: str,
    mode: str,
    run_id: str,
    as_of: datetime,
    flags: C.RunFlags,
    book: dict | None,
    position: dict | None,
    manage_since: str | None,
    track_record: str,
    instrument_context: str,
    prior_plans: Sequence[Mapping[str, Any]] = (),
) -> dict:
    """Every ``C.SWING_STATE_KEYS`` key with its empty value plus the run inputs
    (``prior_plans``: the same-level retry rows of ``store.prior_entry_plans``)."""
    state = {
        "messages": [("human", ticker)],
        "company_of_interest": ticker,
        "trade_date": trade_date,
        "asset_type": "stock",
        "instrument_context": instrument_context,
        "sentiment_report": "",
        "swing_mode": mode,
        "swing_run_id": run_id,
        "swing_as_of": as_of.isoformat(),
        "swing_flags": flags.to_state(),
        "swing_book": book,
        "swing_position": position,
        "swing_manage_since": manage_since,
        "swing_track_record": track_record,
        "swing_prior_plans": list(prior_plans),
        "swing_quant": {},
        "swing_brief": {},
        "swing_news": "",
        "swing_pregate": {},
        "swing_setup_report": "",
        "swing_setup_obj": None,
        "swing_catalyst_report": "",
        "swing_catalyst_obj": None,
        "swing_debate": {"advocate": "", "skeptic": ""},
        "swing_trader_report": "",
        "swing_trader_obj": None,
        "swing_gate": {},
        "swing_critic_report": "",
        "swing_critic_obj": None,
        "swing_pm_report": "",
        "swing_pm_obj": None,
        "swing_quant_pick": None,
        "swing_manage_precheck": {},
        "swing_manage_catalyst_report": "",
        "swing_review_report": "",
        "swing_review_obj": None,
        "swing_llm_log": [],
        "swing_outcome": "",
        "swing_plan": {},
        "swing_final_md": "",
        "swing_eval": None,
    }
    return state
