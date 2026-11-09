"""Swing workflows (spec §2.3, §2.5): the LLM entry, quant-only and deterministic manage ones.

Entry (standard variant)::

    START → Swing Quant → Swing Pre-Gate ─(passed)→ Swing Setup Analyst ─(any grade)→
        Swing Catalyst Flow Analyst → Swing Sentiment Analyst → Swing Long Advocate →
        Swing No-Trade Skeptic → Swing Trader ─(any pick, Bk)→ Swing Risk Gate ─(passed)→
        Swing Risk Critic ─(any verdict)→ Swing Portfolio Manager →
        Swing Plan Validator → END
    every "else" branch ──────────────────────────────→ Swing Early Exit → END

Quant-only (P1 baseline, no LLM node)::

    START → Swing Quant → Swing Pre-Gate ─(passed)→ Swing Quant Pick → Swing Plan Validator → END
                                         └(else)──→ Swing Early Exit ───────────────────────→ END

Manage (P3, deterministic, no LLM node)::

    START → Swing Quant → Swing Manage Pre-Check → Swing Manage Validator → END

The Risk Gate is deterministic (``gates.check_bracket`` on the trader's bracket). Routers read
state with ``.get``, treat a non-mapping as empty and fall to the safe side (Early Exit) whenever
unsure. Each workflow owns its path maps: langgraph refuses a map naming a node the graph does
not have. The entry workflow resolves each role's LLM once, when it is built.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from langgraph.graph import END, START, StateGraph

from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import make_catalyst_node
from tradingagents.swing.agents.debaters import make_advocate_node, make_skeptic_node
from tradingagents.swing.agents.llm import SwingCallCounter, report_error
from tradingagents.swing.agents.portfolio_manager import make_pm_node
from tradingagents.swing.agents.risk_critic import make_critic_node
from tradingagents.swing.agents.sentiment import make_sentiment_node
from tradingagents.swing.agents.setup_analyst import make_setup_node
from tradingagents.swing.agents.trader import make_trader_node
from tradingagents.swing.book import book_from_state
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.brief import render_brief
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.types import Bracket, QuantSnapshot
from tradingagents.swing.rules import RULES
from tradingagents.swing.state import SwingAgentState
from tradingagents.swing.validator import (
    Materialized,
    materialize_early_exit,
    materialize_entry,
    materialize_manage,
)

QUANT_ONLY_NODES = (C.N_QUANT, C.N_PREGATE, C.N_QUANT_PICK, C.N_VALIDATOR, C.N_EARLY_EXIT)
QUANT_ONLY_PATH_MAP = {C.N_QUANT_PICK: C.N_QUANT_PICK, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
ENTRY_NODES = (C.N_QUANT, C.N_PREGATE, C.N_SETUP, C.N_CATALYST, C.N_SENTIMENT, C.N_ADVOCATE,
               C.N_SKEPTIC, C.N_TRADER, C.N_RISK_GATE, C.N_CRITIC, C.N_PM, C.N_VALIDATOR,
               C.N_EARLY_EXIT)
ENTRY_PREGATE_PATH_MAP = {C.N_SETUP: C.N_SETUP, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
SETUP_PATH_MAP = {C.N_CATALYST: C.N_CATALYST, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
TRADER_PATH_MAP = {C.N_RISK_GATE: C.N_RISK_GATE, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
GATE_PATH_MAP = {C.N_CRITIC: C.N_CRITIC, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
CRITIC_PATH_MAP = {C.N_PM: C.N_PM, C.N_EARLY_EXIT: C.N_EARLY_EXIT}
MANAGE_NODES = (C.N_QUANT, C.N_MANAGE_PRECHECK, C.N_MANAGE_VALIDATOR)
# P3: no Catalyst or Reviewer node exists yet, so the map names the validator only (R-14)
MANAGE_PRECHECK_PATH_MAP = {C.N_MANAGE_VALIDATOR: C.N_MANAGE_VALIDATOR}


def route_after_pregate_quant(state: Mapping[str, Any]) -> str:
    """Quant Pick only when the Pre-Gate explicitly passed; anything else exits early."""
    return (
        C.N_QUANT_PICK
        if (state.get("swing_pregate") or {}).get("passed") is True
        else C.N_EARLY_EXIT
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def route_after_pregate(state: Mapping[str, Any]) -> str:
    """Setup only when the Pre-Gate explicitly passed."""
    passed = _mapping(state.get("swing_pregate")).get("passed") is True
    return C.N_SETUP if passed else C.N_EARLY_EXIT


def route_after_setup(state: Mapping[str, Any]) -> str:
    """Catalyst for any parsed grade, no_setup included (advisory, R2); a miss exits early."""
    grade = _mapping(state.get("swing_setup_obj")).get("overall_grade")
    return C.N_CATALYST if grade in C.SETUP_GRADES else C.N_EARLY_EXIT


def route_after_trader(state: Mapping[str, Any]) -> str:
    """Risk Gate for either recommendation (PROPOSE or NO_TRADE, R3) that names a bracket id."""
    trader = _mapping(state.get("swing_trader_obj"))
    bracket_id = trader.get("bracket_id")
    if trader.get("decision") in C.TRADER_DECISIONS and isinstance(bracket_id, str) and bracket_id:
        return C.N_RISK_GATE
    return C.N_EARLY_EXIT


def route_after_gate(state: Mapping[str, Any]) -> str:
    """Critic only when the Risk Gate explicitly passed."""
    passed = _mapping(state.get("swing_gate")).get("passed") is True
    return C.N_CRITIC if passed else C.N_EARLY_EXIT


def route_after_critic(state: Mapping[str, Any]) -> str:
    """The CIO for every verdict (reject included: advisory, R4); a miss exits early."""
    verdict = _mapping(state.get("swing_critic_obj")).get("verdict")
    return C.N_PM if verdict in C.CRITIC_VERDICTS else C.N_EARLY_EXIT


def make_quant_node(fetchers: QuantFetchers) -> Callable[[Mapping[str, Any]], dict]:
    def quant_node(state: Mapping[str, Any]) -> dict:
        ticker = state["company_of_interest"]
        flags = C.RunFlags.from_state(state["swing_flags"])
        q = build_quant(
            ticker,
            as_of=datetime.fromisoformat(state["swing_as_of"]),
            mode=state["swing_mode"],
            book=book_from_state(state["swing_book"]),
            position=state["swing_position"],
            track_record=state["swing_track_record"],
            executable=C.is_executable(flags, C.market_of(ticker), RULES.live_markets),
            fetchers=fetchers,
            realtime=C.is_realtime(flags),
            # the KR bar store: operational realtime runs only (P-13)
            persist_kr_bars=C.is_realtime(flags) and not flags.dev,
        )
        try:
            brief = render_brief(q, prior_plans=state["swing_prior_plans"])
        except Exception as exc:  # a rendering error is QUANT_ERROR (fail closed), never a crash
            q = dataclasses.replace(
                q, quant_error=q.quant_error or f"brief: {type(exc).__name__}: {exc}"
            )
            brief = _fallback_brief(q.quant_error)
        return {
            "swing_quant": q.to_state(),
            "swing_brief": brief,
            "swing_news": q.news_text,
        }

    return quant_node


def _fallback_brief(error: str) -> dict[str, str]:
    """Every BRIEF_SECTIONS key with one QUANT_ERROR marker (the Pre-Gate then exits early)."""
    text = f"QUANT_ERROR: the quant brief could not be rendered ({error})."
    return dict.fromkeys(C.BRIEF_SECTIONS, text)


def pregate_node(state: Mapping[str, Any]) -> dict:
    q = QuantSnapshot.from_state(state["swing_quant"])
    result = gates.pregate(
        q, book_from_state(state["swing_book"]), C.RunFlags.from_state(state["swing_flags"])
    )
    return {"swing_pregate": result.to_state()}


def quant_pick_node(state: Mapping[str, Any]) -> dict:
    """The menu's first bracket (§3.9 ranking) with the tier the four quant-known reasons force."""
    flags = (state.get("swing_pregate") or {}).get("flags") or {}
    return {
        "swing_quant_pick": {"bracket_id": C.BRACKET_IDS[0], "tier": gates.quant_tier(flags)[0]}
    }


def risk_gate_node(state: Mapping[str, Any]) -> dict:
    """§2.3 Risk Gate: ``gates.check_bracket`` on the trader's bracket; never raises.

    An id outside this run's menu is ``RG_UNKNOWN_ID``; an internal error is a failed gate
    without codes, which the Early Exit turns into ``VALIDATION_FAILED``, and ``report_error``
    names it on stderr (spec §3.11: a gate failure is a bug signal; final review F4).
    """
    raw = _mapping(state.get("swing_trader_obj")).get("bracket_id")
    bracket_id = raw if isinstance(raw, str) else None
    try:
        q = QuantSnapshot.from_state(state["swing_quant"])
        item = next((b for b in q.menu or () if b.get("bracket_id") == bracket_id), None)
        if item is None:
            passed, codes = False, [C.RG_UNKNOWN_ID]
        else:
            book = book_from_state(state["swing_book"])
            result = gates.check_bracket(Bracket.from_state(item), q, book)
            passed, codes = result.passed is True, list(result.codes)
    except Exception as exc:  # noqa: BLE001 — the node never raises; the Early Exit fails closed
        passed, codes = False, []
        report_error(state, C.N_RISK_GATE, C.VALIDATION_FAILED, exc)
    return {"swing_gate": {"passed": passed, "codes": codes, "bracket_id": bracket_id}}


def _outcome_update(m: Materialized) -> dict:
    return {
        "swing_outcome": m.outcome,
        "swing_plan": m.payload,
        "swing_final_md": m.markdown,
        "swing_eval": m.swing_eval,
    }


def make_validator_node(clock: Callable[[], datetime]) -> Callable[[Mapping[str, Any]], dict]:
    def validator_node(state: Mapping[str, Any]) -> dict:
        return _outcome_update(materialize_entry(state, generated_at=clock()))

    return validator_node


def make_early_exit_node(clock: Callable[[], datetime]) -> Callable[[Mapping[str, Any]], dict]:
    def early_exit_node(state: Mapping[str, Any]) -> dict:
        return _outcome_update(materialize_early_exit(state, generated_at=clock()))

    return early_exit_node


def build_quant_only_workflow(
    *, fetchers: QuantFetchers, clock: Callable[[], datetime]
) -> StateGraph:
    g = StateGraph(SwingAgentState)
    g.add_node(C.N_QUANT, make_quant_node(fetchers))
    g.add_node(C.N_PREGATE, pregate_node)
    g.add_node(C.N_QUANT_PICK, quant_pick_node)
    g.add_node(C.N_VALIDATOR, make_validator_node(clock))
    g.add_node(C.N_EARLY_EXIT, make_early_exit_node(clock))
    g.add_edge(START, C.N_QUANT)
    g.add_edge(C.N_QUANT, C.N_PREGATE)
    g.add_conditional_edges(C.N_PREGATE, route_after_pregate_quant, QUANT_ONLY_PATH_MAP)
    g.add_edge(C.N_QUANT_PICK, C.N_VALIDATOR)
    g.add_edge(C.N_VALIDATOR, END)
    g.add_edge(C.N_EARLY_EXIT, END)
    return g


def build_entry_workflow(
    *,
    fetchers: QuantFetchers,
    clock: Callable[[], datetime],
    llm_for: Callable[[str], Any],
    counter: SwingCallCounter,
) -> StateGraph:
    """§2.3 entry workflow; ``llm_for`` is called once per LLM node, here, at build time."""
    g = StateGraph(SwingAgentState)
    g.add_node(C.N_QUANT, make_quant_node(fetchers))
    g.add_node(C.N_PREGATE, pregate_node)
    g.add_node(C.N_SETUP, make_setup_node(llm_for(C.ROLE_SETUP), counter))
    g.add_node(C.N_CATALYST, make_catalyst_node(llm_for(C.ROLE_CATALYST), counter))
    g.add_node(C.N_SENTIMENT, make_sentiment_node(llm_for(C.ROLE_SENTIMENT), counter))
    g.add_node(C.N_ADVOCATE, make_advocate_node(llm_for(C.ROLE_ADVOCATE), counter))
    g.add_node(C.N_SKEPTIC, make_skeptic_node(llm_for(C.ROLE_SKEPTIC), counter))
    g.add_node(C.N_TRADER, make_trader_node(llm_for(C.ROLE_TRADER), counter))
    g.add_node(C.N_RISK_GATE, risk_gate_node)
    g.add_node(C.N_CRITIC, make_critic_node(llm_for(C.ROLE_CRITIC), counter))
    g.add_node(C.N_PM, make_pm_node(llm_for(C.ROLE_PM), counter))
    g.add_node(C.N_VALIDATOR, make_validator_node(clock))
    g.add_node(C.N_EARLY_EXIT, make_early_exit_node(clock))
    g.add_edge(START, C.N_QUANT)
    g.add_edge(C.N_QUANT, C.N_PREGATE)
    g.add_conditional_edges(C.N_PREGATE, route_after_pregate, ENTRY_PREGATE_PATH_MAP)
    g.add_conditional_edges(C.N_SETUP, route_after_setup, SETUP_PATH_MAP)
    g.add_edge(C.N_CATALYST, C.N_SENTIMENT)
    g.add_edge(C.N_SENTIMENT, C.N_ADVOCATE)
    g.add_edge(C.N_ADVOCATE, C.N_SKEPTIC)
    g.add_edge(C.N_SKEPTIC, C.N_TRADER)
    g.add_conditional_edges(C.N_TRADER, route_after_trader, TRADER_PATH_MAP)
    g.add_conditional_edges(C.N_RISK_GATE, route_after_gate, GATE_PATH_MAP)
    g.add_conditional_edges(C.N_CRITIC, route_after_critic, CRITIC_PATH_MAP)
    g.add_edge(C.N_PM, C.N_VALIDATOR)
    g.add_edge(C.N_VALIDATOR, END)
    g.add_edge(C.N_EARLY_EXIT, END)
    return g


# --- MANAGE (spec §2.3 manage; rulings R-12 … R-14, R-38, R-43) --------------------------


def route_after_manage_precheck(state: Mapping[str, Any]) -> str:
    """The validator unless a verified, unforced night may go to the P4 reviewer (spec:499)."""
    pre = _mapping(state.get("swing_manage_precheck"))
    if pre.get("verified") is True and not pre.get("forced_by") and RULES.manage_reviewer_enabled:
        return C.N_MANAGE_CATALYST if pre.get("refresh") is True else C.N_REVIEWER
    return C.N_MANAGE_VALIDATOR


def make_manage_quant_node(fetchers: QuantFetchers) -> Callable[[Mapping[str, Any]], dict]:
    def manage_quant_node(state: Mapping[str, Any]) -> dict:
        flags = C.RunFlags.from_state(state["swing_flags"])
        q = build_quant(
            state["company_of_interest"],
            as_of=datetime.fromisoformat(state["swing_as_of"]),
            mode=C.MODE_MANAGE,
            book=book_from_state(state["swing_book"]),
            position=state["swing_position"],
            track_record=state["swing_track_record"],
            executable=False,
            fetchers=fetchers,
            realtime=True,
            persist_kr_bars=not flags.dev,  # MANAGE writes the KR bar store unless --dev (P-13)
        )
        return {"swing_quant": q.to_state(), "swing_brief": {}, "swing_news": ""}

    return manage_quant_node


def manage_precheck_node(state: Mapping[str, Any]) -> dict:
    q = QuantSnapshot.from_state(state["swing_quant"])
    return {"swing_manage_precheck": gates.manage_precheck(q, state["swing_position"]).to_state()}


def make_manage_validator_node(
    clock: Callable[[], datetime],
) -> Callable[[Mapping[str, Any]], dict]:
    def manage_validator_node(state: Mapping[str, Any]) -> dict:
        return _outcome_update(materialize_manage(state, generated_at=clock()))

    return manage_validator_node


def build_manage_workflow(*, fetchers: QuantFetchers, clock: Callable[[], datetime]) -> StateGraph:
    """§2.3 manage workflow (P3: deterministic, no LLM node)."""
    if RULES.manage_reviewer_enabled:
        raise NotImplementedError("the P4 reviewer branch is not built")
    g = StateGraph(SwingAgentState)
    g.add_node(C.N_QUANT, make_manage_quant_node(fetchers))
    g.add_node(C.N_MANAGE_PRECHECK, manage_precheck_node)
    g.add_node(C.N_MANAGE_VALIDATOR, make_manage_validator_node(clock))
    g.add_edge(START, C.N_QUANT)
    g.add_edge(C.N_QUANT, C.N_MANAGE_PRECHECK)
    g.add_conditional_edges(C.N_MANAGE_PRECHECK, route_after_manage_precheck,
                            MANAGE_PRECHECK_PATH_MAP)
    g.add_edge(C.N_MANAGE_VALIDATOR, END)
    return g
