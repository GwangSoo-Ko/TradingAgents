"""The MANAGE workflow (spec §2.3 manage; rulings R-12 … R-14, R-16, R-17, R-38, R-43)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._llm_states import KR_MANAGE_HOLD_PLAN_ID, OFF_FLAGS
from tests.swing._manage_samples import (
    KR_POSITION_SHA_N3,
    N3,
    N3_MANAGE_FACTS,
    kr_manage_fetchers,
    manage_initial_state,
    night_as_of,
)
from tests.swing.test_state_keys import Recording
from tradingagents.swing import contract as C, setup, validator
from tradingagents.swing.quant import gates
from tradingagents.swing.rules import RULES
from tradingagents.swing.setup import (
    MANAGE_NODES,
    MANAGE_PRECHECK_PATH_MAP,
    build_manage_workflow,
    make_manage_quant_node,
    make_manage_validator_node,
    manage_precheck_node,
    route_after_manage_precheck,
)
from tradingagents.swing.validator import ForcedExitError

QUIET = {"verified": True, "codes": [], "forced_by": None, "forced_hits": [], "warnings": [],
         "exit_before": None, "options": [], "refresh": False}


MANAGE_NODE_WRITES = {
    C.N_QUANT: {"swing_quant", "swing_brief", "swing_news"},
    C.N_MANAGE_PRECHECK: {"swing_manage_precheck"},
    C.N_MANAGE_VALIDATOR: {"swing_outcome", "swing_plan", "swing_final_md", "swing_eval"},
}
MANAGE_UPSTREAM = {
    C.N_QUANT: (),
    C.N_MANAGE_PRECHECK: (C.N_QUANT,),
    C.N_MANAGE_VALIDATOR: (C.N_QUANT, C.N_MANAGE_PRECHECK),
}


def _manage_nodes() -> dict:
    return {C.N_QUANT: make_manage_quant_node(kr_manage_fetchers()),
            C.N_MANAGE_PRECHECK: manage_precheck_node,
            C.N_MANAGE_VALIDATOR: make_manage_validator_node(lambda: night_as_of(N3))}


def _run_manage_nodes() -> tuple[dict, dict]:
    """The N3 manage path applied node by node (spec §2.6: the manage workflow's three checks)."""
    state, updates, nodes = manage_initial_state(N3), {}, _manage_nodes()
    for name in MANAGE_NODES:
        updates[name] = nodes[name](state)
        state = {**state, **updates[name]}
    return state, updates


def _app(**fetch):
    return build_manage_workflow(fetchers=kr_manage_fetchers(**fetch),
                                 clock=lambda: night_as_of(N3)).compile()


def _run(flags=OFF_FLAGS, **position_overrides):
    return _app().invoke(manage_initial_state(N3, flags=flags, **position_overrides))


def test_manage_workflow_nodes_and_map():
    nodes = set(_app().get_graph().nodes)
    assert nodes == {"__start__", "__end__", *MANAGE_NODES}
    assert MANAGE_NODES == (C.N_QUANT, C.N_MANAGE_PRECHECK, C.N_MANAGE_VALIDATOR)
    assert MANAGE_PRECHECK_PATH_MAP == {C.N_MANAGE_VALIDATOR: C.N_MANAGE_VALIDATOR}


def test_the_router_takes_the_validator_while_the_reviewer_is_off(monkeypatch):
    quiet = {"swing_manage_precheck": QUIET}
    assert route_after_manage_precheck(quiet) == C.N_MANAGE_VALIDATOR
    monkeypatch.setattr(setup, "RULES", dataclasses.replace(RULES, manage_reviewer_enabled=True))
    assert route_after_manage_precheck(quiet) == C.N_REVIEWER
    refresh = {"swing_manage_precheck": {**QUIET, "refresh": True}}
    assert route_after_manage_precheck(refresh) == C.N_MANAGE_CATALYST
    for pre in ({**QUIET, "forced_by": "STOP_BREACHED"}, {**QUIET, "verified": False},
                {**QUIET, "verified": "yes"}, ["not", "a", "mapping"], None):
        assert route_after_manage_precheck({"swing_manage_precheck": pre}) == C.N_MANAGE_VALIDATOR
    with pytest.raises(NotImplementedError):
        build_manage_workflow(fetchers=kr_manage_fetchers(), clock=lambda: night_as_of(N3))


def test_the_manage_workflow_holds_on_the_n3_night():
    final = _run()
    assert final["swing_outcome"] == "HOLD"
    assert final["swing_plan"]["plan_id"] == KR_MANAGE_HOLD_PLAN_ID
    assert (final["swing_brief"], final["swing_news"], final["swing_eval"]) == ({}, "", None)
    assert final["swing_manage_precheck"] == QUIET
    assert final["swing_quant"]["manage"] == N3_MANAGE_FACTS
    assert final["swing_quant"]["executable"] is False and final["swing_llm_log"] == []
    assert final["swing_final_md"].startswith("**Swing Decision**: HOLD (decided by MANAGE_RULES")


def test_no_model_is_built_or_called(monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    _run()
    assert book.calls == [] and book.constructions == []


def test_the_manage_quant_node_renders_no_brief(monkeypatch):
    def boom(q):
        raise AssertionError("render_brief called on a manage run")

    monkeypatch.setattr(setup, "render_brief", boom)
    assert _run()["swing_outcome"] == "HOLD"


def test_a_precheck_bug_is_not_swallowed(monkeypatch):
    def broken(q, position):
        raise ZeroDivisionError("precheck bug")

    monkeypatch.setattr(gates, "manage_precheck", broken)
    with pytest.raises(ZeroDivisionError):
        _run()


def test_a_forced_exit_that_cannot_be_built_propagates(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("cannot build")

    monkeypatch.setattr(validator, "build_manage_plan", broken)
    with pytest.raises(ForcedExitError):
        _run(current_stop=77200)


def test_manage_initial_state_keys():
    """spec §2.6: the manage initial state declares exactly the contract keys and is JSON."""
    state = manage_initial_state(N3)
    assert tuple(state) == C.SWING_STATE_KEYS
    json.dumps(state)  # JSON-native: the state log writes it as is
    assert (state["swing_mode"], state["swing_manage_since"]) == ("manage", "2026-09-18")
    assert state["swing_position"]["snapshot_sha"] == KR_POSITION_SHA_N3
    assert state["swing_track_record"] == "" and state["swing_llm_log"] == []


def test_manage_nodes_write_only_declared_keys():
    _, updates = _run_manage_nodes()
    for name, update in updates.items():
        assert set(update) == MANAGE_NODE_WRITES[name], name
        assert set(update) <= set(C.SWING_STATE_KEYS)
    assert updates[C.N_MANAGE_VALIDATOR]["swing_outcome"] == C.ACTION_HOLD


def test_manage_readers_read_keys_written_earlier():
    state, _ = _run_manage_nodes()
    node_written = set().union(*MANAGE_NODE_WRITES.values())
    for name, node in _manage_nodes().items():
        view = Recording(state)
        node(view)
        allowed = set().union(set(), *(MANAGE_NODE_WRITES[u] for u in MANAGE_UPSTREAM[name]))
        assert view.read & node_written <= allowed, (name, sorted(view.read & node_written))
        if name == C.N_MANAGE_PRECHECK:
            assert {"swing_quant", "swing_position"} <= view.read
        if name == C.N_MANAGE_VALIDATOR:
            assert {"swing_quant", "swing_manage_precheck", "swing_position", "swing_run_id",
                    "trade_date"} <= view.read
    router = Recording(state)
    assert route_after_manage_precheck(router) == C.N_MANAGE_VALIDATOR
    assert router.read & node_written <= {"swing_manage_precheck"}
