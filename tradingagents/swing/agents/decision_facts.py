"""The CIO's code-built decision facts (design §5.4, §5.6; rulings R6, R7).

``role_recommendations`` keeps what each advisory role recommended -- the Setup grade and
preferred bracket, the Catalyst and flow biases, the Trader's decision, bracket and reason, the
Critic's verdict and concern codes -- read from state by code, never from model prose. The entry
run stores it beside the memo (``recommendations`` of the plan record, spec §6.2), so a CIO
decision can be scored against each recommendation it overruled or followed.

``render_decision_facts`` is the CIO's ``<decision_facts>`` block (spec §4.4.8): each role's
recommendation, the gates code passed, the tier code forces and why, the chosen bracket's
sizing, the execution status, the node misses and what each role saw (``ROLE_INPUTS``, the
role modules' own section tuples). Every line is built from state by code; a part that
cannot be built renders ``n/a``, so the block keeps its shape and never raises (a raise in
the PM's message builder would be a PM miss on every candidate).
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import CATALYST_SECTIONS
from tradingagents.swing.agents.debaters import DEBATE_SECTIONS
from tradingagents.swing.agents.prompts import (
    catalyst_header,
    critic_recommendation,
    sentiment_header,
    setup_header,
    trader_recommendation,
)
from tradingagents.swing.agents.risk_critic import CRITIC_SECTIONS
from tradingagents.swing.agents.setup_analyst import SETUP_SECTIONS
from tradingagents.swing.agents.trader import TRADER_SECTIONS
from tradingagents.swing.quant.brackets import sizing_for
from tradingagents.swing.quant.types import Bracket
from tradingagents.swing.validator import execution_gate_codes, forced_tier_reasons

# the CIO sees every brief section but manage (a fixed text in ENTRY): data_status and the whole
# bracket menu included (design §5.4); track_record last, so it holds the same-level retries
PM_SECTIONS = (
    "header", "data_status", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow",
    "kr_status", "disclosures", "track_record",
)
# (label, the role's brief sections -- the role module's own tuple --, its other inputs), in
# pipeline order; the facts block prints one line per row
ROLE_INPUTS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("Setup analyst", SETUP_SECTIONS, "the signal session"),
    ("Catalyst and flow analyst", CATALYST_SECTIONS, "the holding window and the news"),
    ("Sentiment analyst", (),
     "its own news and social sources, no brief (a fixed stub on a historical run)"),
    ("Long-Setup Advocate and No-Trade Skeptic", DEBATE_SECTIONS,
     "the setup, catalyst and sentiment reports; the skeptic also the advocate's argument"),
    ("Trader", TRADER_SECTIONS, "the analyst headers and both debate sides"),
    ("Risk critic", CRITIC_SECTIONS,
     "the chosen bracket's row, the trader's recommendation and rationale, and the catalyst "
     "and flow report"),
    ("You", PM_SECTIONS, "everything above"),
)
FACTS_HEAD = (
    "DECISION FACTS -- computed by code from this run's state; every number here is "
    "authoritative."
)
RECOMMENDATIONS_HEAD = "Recommendations (advisory; code's gates are the only vetoes):"
EXECUTABLE = "an ENTER becomes the order for the next session."
SHADOW = "an ENTER becomes a shadow plan scored by the same rules; no order is sent."

# the recommending roles are memo objection sources (no new vocabulary)
_, _, SETUP, CATALYST, _, TRADER, CRITIC = C.OBJECTION_SOURCES
RECOMMENDATION_FIELDS = (
    (SETUP, "swing_setup_obj", ("overall_grade", "preferred_bracket_id")),
    (CATALYST, "swing_catalyst_obj", ("catalyst_bias", "flow_bias")),
    (TRADER, "swing_trader_obj", ("decision", "bracket_id", "no_trade_reason")),
    (CRITIC, "swing_critic_obj", ("verdict", "concern_codes")),
)


def role_recommendations(state: Mapping[str, Any]) -> dict[str, dict | None]:
    """``{setup, catalyst, trader, critic}``: each role's recommendation fields from its pick,
    or ``None`` when that pick is not a mapping (a miss, or a node that never ran)."""
    out: dict[str, dict | None] = {}
    for source, obj_key, fields in RECOMMENDATION_FIELDS:
        obj = state.get(obj_key)
        out[source] = ({name: copy.deepcopy(obj.get(name)) for name in fields}
                       if isinstance(obj, Mapping) else None)
    return out


def _line(label: str, build: Callable[[], str]) -> str:
    """``build()``, or ``"{label}: n/a."`` when it raises: one part never breaks the block."""
    try:
        return build()
    except Exception:
        return f"{label}: n/a."


def _recommendation(label: str, build: Callable[[], str]) -> str:
    try:
        return f"- {build()}"
    except Exception:
        return f"- {label}: n/a"


def _gates_line(state: Mapping[str, Any]) -> str:
    pregate, gate = state["swing_pregate"], state["swing_gate"]
    pre = "passed" if pregate["passed"] else "did not pass"
    risk = "passed" if gate["passed"] else "refused"
    return f"Code gates: the Pre-Gate {pre}; the Risk Gate {risk} {gate['bracket_id']}."


def _tier_line(forced: list[str]) -> str:
    if not forced:
        return "Tier: code forces no reduction; standard unless you choose reduced."
    return f"Tier: code forces reduced ({', '.join(forced)}); your risk_tier cannot raise it."


def _trader_id(state: Mapping[str, Any]) -> str:
    trader = state.get("swing_trader_obj")
    bracket_id = trader.get("bracket_id") if isinstance(trader, Mapping) else None
    return bracket_id if isinstance(bracket_id, str) and bracket_id else "n/a"


def _sizing_phrase(sizing: Mapping[str, Any]) -> str:
    return (f"risk {sizing['risk_bps_of_sleeve']} bps of sleeve, position at most "
            f"{sizing['max_position_bps_of_sleeve']} bps of sleeve")


def _sizing_line(state: Mapping[str, Any], bracket_id: str) -> str:
    q = state["swing_quant"]
    item = next(b for b in q["menu"] if b.get("bracket_id") == bracket_id)
    bracket = Bracket.from_state(item)

    def phrase(tier: str) -> str:
        return _sizing_phrase(sizing_for(bracket, tier=tier, market=q["market"],
                                         gap_p99_adverse=q["levels"]["gap_p99_adverse"]))

    if forced_tier_reasons(state):
        return f"Sizing of {bracket_id} at reduced: {phrase(C.TIER_REDUCED)}."
    return (f"Sizing of {bracket_id}: standard -- {phrase(C.TIER_STANDARD)}; "
            f"reduced -- {phrase(C.TIER_REDUCED)}.")


def _execution_line(state: Mapping[str, Any]) -> str:
    q = state["swing_quant"]
    codes = execution_gate_codes(
        C.RunFlags.from_state(state["swing_flags"]), q["market"],
        as_of=datetime.fromisoformat(state["swing_as_of"]),
        signal_date=date.fromisoformat(q["signal_date"]),
    )
    if not codes:
        return f"Execution: executable -- {EXECUTABLE}"
    return f"Execution: shadow ({', '.join(codes)}) -- {SHADOW}"


def _misses_line(state: Mapping[str, Any]) -> str:
    misses = [f"{e['role']} {e['miss_code']}" for e in state.get("swing_llm_log") or ()
              if isinstance(e, Mapping) and e.get("miss_code")]
    return f"Node misses: {'; '.join(misses) or 'none'}."


def _role_input_line(label: str, sections: tuple[str, ...], other: str) -> str:
    if not sections:
        return f"- {label}: {other}"
    return f"- {label}: brief {', '.join(sections)}; {other}"


def render_decision_facts(state: Mapping[str, Any]) -> str:
    """The CIO's ``<decision_facts>`` block (spec §4.4.8, design §5.4, ruling R7); never raises."""
    bracket_id = _trader_id(state)
    lines = [
        "<decision_facts>",
        FACTS_HEAD,
        RECOMMENDATIONS_HEAD,
        _recommendation("Setup", lambda: setup_header(state)),
        _recommendation("Catalyst", lambda: catalyst_header(state)),
        _recommendation("Sentiment", lambda: sentiment_header(state, with_score=False)),
        _recommendation("Trader", lambda: f"Trader: {trader_recommendation(state)}"),
        _recommendation("Risk critic", lambda: f"Risk critic: {critic_recommendation(state)}"),
        _line("Code gates", lambda: _gates_line(state)),
        _line("Tier", lambda: _tier_line(forced_tier_reasons(state))),
        _line(f"Sizing of {bracket_id}", lambda: _sizing_line(state, bracket_id)),
        _line("Execution", lambda: _execution_line(state)),
        _line("Node misses", lambda: _misses_line(state)),
        "What each role saw:",
        *(_role_input_line(*row) for row in ROLE_INPUTS),
        "</decision_facts>",
    ]
    return "\n".join(lines)
