"""P1-18 / P2-14: state-key closure, node reads/writes, both workflows' path maps (§2.5, §2.6)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any, get_type_hints
from zoneinfo import ZoneInfo

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import ENTER_ROLES, TRADER_B1, install_fake_llm
from tests.swing._fakes import kr_breakout_fetchers
from tests.swing._llm_states import quant_state
from tradingagents.swing import contract as C
from tradingagents.swing.agents.catalyst_analyst import make_catalyst_node
from tradingagents.swing.agents.debaters import make_advocate_node, make_skeptic_node
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.portfolio_manager import make_pm_node
from tradingagents.swing.agents.risk_critic import make_critic_node
from tradingagents.swing.agents.sentiment import make_sentiment_node
from tradingagents.swing.agents.setup_analyst import make_setup_node
from tradingagents.swing.agents.trader import make_trader_node
from tradingagents.swing.book import book_to_state, parse_book
from tradingagents.swing.setup import (
    CRITIC_PATH_MAP,
    ENTRY_NODES,
    ENTRY_PREGATE_PATH_MAP,
    GATE_PATH_MAP,
    QUANT_ONLY_NODES,
    QUANT_ONLY_PATH_MAP,
    SETUP_PATH_MAP,
    TRADER_PATH_MAP,
    build_entry_workflow,
    build_quant_only_workflow,
    make_early_exit_node,
    make_quant_node,
    make_validator_node,
    pregate_node,
    quant_pick_node,
    risk_gate_node,
    route_after_critic,
    route_after_gate,
    route_after_pregate,
    route_after_pregate_quant,
    route_after_setup,
    route_after_trader,
)
from tradingagents.swing.state import SwingAgentState, initial_state

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"


def _clock() -> datetime:
    return GOLDEN_NOW


def _initial() -> dict:
    book = parse_book(book_json(), required=True, now=None)
    return initial_state(
        ticker="005930.KS",
        trade_date="2026-09-17",
        mode=C.MODE_ENTRY,
        run_id=RUN_ID,
        as_of=GOLDEN_NOW,
        flags=C.RunFlags("off", quant_only=True),
        book=book_to_state(book.book),
        position=None,
        manage_since=None,
        track_record="",
        instrument_context="ctx",
    )


class Recording(Mapping):
    """A read-only state view that remembers every key a node reads."""

    def __init__(self, data: Mapping[str, Any]):
        self._data, self.read = dict(data), set()

    def __getitem__(self, key: str) -> Any:
        self.read.add(key)
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


OUTCOME_KEYS = {"swing_outcome", "swing_plan", "swing_final_md", "swing_eval"}
NODE_WRITES = {
    C.N_QUANT: {"swing_quant", "swing_brief", "swing_news"},
    C.N_PREGATE: {"swing_pregate"},
    C.N_QUANT_PICK: {"swing_quant_pick"},
    C.N_VALIDATOR: OUTCOME_KEYS,
    C.N_EARLY_EXIT: OUTCOME_KEYS,
}
UPSTREAM = {
    C.N_QUANT: (),
    C.N_PREGATE: (C.N_QUANT,),
    C.N_QUANT_PICK: (C.N_QUANT, C.N_PREGATE),
    C.N_VALIDATOR: (C.N_QUANT, C.N_PREGATE, C.N_QUANT_PICK),
    C.N_EARLY_EXIT: (C.N_QUANT, C.N_PREGATE),
}


def _nodes() -> dict:
    return {
        C.N_QUANT: make_quant_node(kr_breakout_fetchers()),
        C.N_PREGATE: pregate_node,
        C.N_QUANT_PICK: quant_pick_node,
        C.N_VALIDATOR: make_validator_node(_clock),
        C.N_EARLY_EXIT: make_early_exit_node(_clock),
    }


def _run_nodes() -> tuple[dict, dict]:
    """The pass path applied node by node, plus the Early Exit on a failed Pre-Gate."""
    state, updates, nodes = _initial(), {}, _nodes()
    for name in (C.N_QUANT, C.N_PREGATE, C.N_QUANT_PICK, C.N_VALIDATOR):
        updates[name] = nodes[name](state)
        state = {**state, **updates[name]}
    failed = {
        **state,
        "swing_pregate": {**state["swing_pregate"], "passed": False, "codes": ["NO_SETUP"]},
    }
    updates[C.N_EARLY_EXIT] = nodes[C.N_EARLY_EXIT](failed)
    return state, updates


def test_state_schema_equals_contract_keys():
    assert set(get_type_hints(SwingAgentState, include_extras=True)) == set(C.SWING_STATE_KEYS)


def test_initial_state_keys():
    state = _initial()
    assert tuple(state) == C.SWING_STATE_KEYS
    assert state["messages"] == [("human", "005930.KS")] and state["asset_type"] == "stock"
    assert state["swing_as_of"] == "2026-09-17T23:00:00+09:00"
    assert state["swing_flags"] == {
        "live_level": "off",
        "quant_only": True,
        "historical": False,
        "dev": False,
        "trace": 0,
    }
    assert state["swing_debate"] == {"advocate": "", "skeptic": ""} and state["swing_llm_log"] == []


def test_nodes_write_only_declared_keys():
    _, updates = _run_nodes()
    for name, update in updates.items():
        assert set(update) == NODE_WRITES[name], name
        assert set(update) <= set(C.SWING_STATE_KEYS)
    assert updates[C.N_VALIDATOR]["swing_outcome"] == C.ACTION_NO_TRADE
    assert updates[C.N_EARLY_EXIT]["swing_plan"]["reason_codes"] == ["NO_SETUP"]


def test_readers_read_keys_written_earlier():
    state, _ = _run_nodes()
    node_written = set().union(*NODE_WRITES.values())
    for name, node in _nodes().items():
        view = Recording(state)
        node(view)
        allowed = set().union(set(), *(NODE_WRITES[u] for u in UPSTREAM[name]))
        assert view.read & node_written <= allowed, (name, sorted(view.read & node_written))
        if name == C.N_PREGATE:
            assert {"swing_quant", "swing_book", "swing_flags"} <= view.read
        if name == C.N_QUANT_PICK:
            assert "swing_pregate" in view.read
        if name in (C.N_VALIDATOR, C.N_EARLY_EXIT):
            assert {"swing_quant", "swing_pregate", "swing_run_id", "trade_date"} <= view.read


def test_path_map_targets_are_nodes_and_compile():
    graph = build_quant_only_workflow(fetchers=kr_breakout_fetchers(), clock=_clock)
    assert set(QUANT_ONLY_PATH_MAP.values()) <= set(graph.nodes) == set(QUANT_ONLY_NODES)
    graph.compile()
    for pregate in ({"passed": True}, {"passed": False}, {}, None):
        assert route_after_pregate_quant({"swing_pregate": pregate}) in QUANT_ONLY_PATH_MAP
    assert route_after_pregate_quant({}) == C.N_EARLY_EXIT
    assert route_after_pregate_quant({"swing_pregate": {"passed": "yes"}}) == C.N_EARLY_EXIT
    assert route_after_pregate_quant({"swing_pregate": {"passed": True}}) == C.N_QUANT_PICK


def test_graph_is_not_a_trading_agents_graph():
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from tradingagents.swing.graph import SwingTradingGraph

    assert not issubclass(SwingTradingGraph, TradingAgentsGraph)


# --- P2-14: the LLM entry workflow --------------------------------------------------------

ENTRY_NODE_WRITES = {
    C.N_QUANT: {"swing_quant", "swing_brief", "swing_news"},
    C.N_PREGATE: {"swing_pregate"},
    C.N_SETUP: {"swing_setup_report", "swing_setup_obj", "swing_llm_log"},
    C.N_CATALYST: {"swing_catalyst_report", "swing_catalyst_obj", "swing_llm_log"},
    C.N_SENTIMENT: {"messages", "sentiment_report", "swing_llm_log"},
    C.N_ADVOCATE: {"swing_debate", "swing_llm_log"},
    C.N_SKEPTIC: {"swing_debate", "swing_llm_log"},
    C.N_TRADER: {"swing_trader_report", "swing_trader_obj", "swing_llm_log"},
    C.N_RISK_GATE: {"swing_gate"},
    C.N_CRITIC: {"swing_critic_report", "swing_critic_obj", "swing_llm_log"},
    C.N_PM: {"swing_pm_report", "swing_pm_obj", "swing_llm_log"},
    C.N_VALIDATOR: OUTCOME_KEYS,
    C.N_EARLY_EXIT: OUTCOME_KEYS,
}
ENTRY_UPSTREAM = {
    name: ENTRY_NODES[:i] if name != C.N_EARLY_EXIT else ENTRY_NODES[: i - 1]
    for i, name in enumerate(ENTRY_NODES)
}
# Initial-state keys a node reads and rewrites itself (ruling R-59): the reused sentiment node
# formats ``state["messages"]``; the Advocate keeps the skeptic side of ``state["swing_debate"]``.
SELF_INITIAL = {C.N_SENTIMENT: {"messages"}, C.N_ADVOCATE: {"swing_debate"}}
ENTRY_ROLES = (
    C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_ADVOCATE, C.ROLE_SKEPTIC,
    C.ROLE_TRADER, C.ROLE_CRITIC, C.ROLE_PM,
)
ENTRY_MAPS = (ENTRY_PREGATE_PATH_MAP, SETUP_PATH_MAP, TRADER_PATH_MAP, GATE_PATH_MAP,
              CRITIC_PATH_MAP)


def _entry_initial() -> dict:
    book = parse_book(book_json(), required=True, now=None)
    return initial_state(
        ticker="005930.KS",
        trade_date="2026-09-17",
        mode=C.MODE_ENTRY,
        run_id=RUN_ID,
        as_of=GOLDEN_NOW,
        flags=C.RunFlags("off"),
        book=book_to_state(book.book),
        position=None,
        manage_since=None,
        track_record="",
        instrument_context="ctx",
    )


def _entry_nodes(book: Any, counter: SwingCallCounter) -> dict:
    """Every entry node, each LLM node on a fake model scripted for its role."""
    return {
        C.N_QUANT: make_quant_node(kr_breakout_fetchers()),
        C.N_PREGATE: pregate_node,
        C.N_SETUP: make_setup_node(book.llm(role=C.ROLE_SETUP), counter),
        C.N_CATALYST: make_catalyst_node(book.llm(role=C.ROLE_CATALYST), counter),
        C.N_SENTIMENT: make_sentiment_node(book.llm(role=C.ROLE_SENTIMENT), counter),
        C.N_ADVOCATE: make_advocate_node(book.llm(role=C.ROLE_ADVOCATE), counter),
        C.N_SKEPTIC: make_skeptic_node(book.llm(role=C.ROLE_SKEPTIC), counter),
        C.N_TRADER: make_trader_node(book.llm(role=C.ROLE_TRADER), counter),
        C.N_RISK_GATE: risk_gate_node,
        C.N_CRITIC: make_critic_node(book.llm(role=C.ROLE_CRITIC), counter),
        C.N_PM: make_pm_node(book.llm(role=C.ROLE_PM), counter),
        C.N_VALIDATOR: make_validator_node(_clock),
        C.N_EARLY_EXIT: make_early_exit_node(_clock),
    }


def _run_entry_nodes(monkeypatch) -> tuple[dict, dict, dict]:
    """The ENTER path applied node by node (state merged as langgraph's reducers would)."""
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    nodes = _entry_nodes(book, SwingCallCounter(cap=16))
    state, updates = _entry_initial(), {}
    for name in ENTRY_NODES:
        updates[name] = nodes[name](state)
        merged = {**state, **updates[name]}
        if "swing_llm_log" in updates[name]:
            merged["swing_llm_log"] = state["swing_llm_log"] + updates[name]["swing_llm_log"]
        if "messages" in updates[name]:
            merged["messages"] = state["messages"] + updates[name]["messages"]
        if name != C.N_VALIDATOR:
            state = merged
    return state, updates, nodes


def test_entry_path_maps_target_its_nodes_and_compile(monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = build_entry_workflow(
        fetchers=kr_breakout_fetchers(),
        clock=_clock,
        llm_for=lambda role: book.llm(),
        counter=SwingCallCounter(cap=16),
    )
    assert set(graph.nodes) == set(ENTRY_NODES)
    assert len(ENTRY_NODES) == len(set(ENTRY_NODES)) == 13
    for path_map in ENTRY_MAPS:
        assert set(path_map.values()) <= set(graph.nodes), path_map
    graph.compile()
    assert book.calls == []


def test_entry_routers_stay_on_the_safe_side():
    cases = (
        (route_after_pregate, "swing_pregate", ENTRY_PREGATE_PATH_MAP,
         [{"passed": True}], [{"passed": False}]),
        (route_after_setup, "swing_setup_obj", SETUP_PATH_MAP,
         [{"overall_grade": g} for g in ("A", "B", "C", "no_setup")], [{"overall_grade": "Z"}]),
        (route_after_trader, "swing_trader_obj", TRADER_PATH_MAP,
         [{"decision": "PROPOSE", "bracket_id": "B1"},
          {"decision": "NO_TRADE", "bracket_id": "B1"}],
         [{"decision": "PROPOSE", "bracket_id": None}, {"decision": "PROPOSE"},
          {"decision": "PROPOSE", "bracket_id": 1}, {"decision": "NO_TRADE", "bracket_id": None},
          {"decision": "MAYBE", "bracket_id": "B1"}]),
        (route_after_gate, "swing_gate", GATE_PATH_MAP,
         [{"passed": True, "codes": [], "bracket_id": "B1"}],
         [{"passed": False, "codes": ["RG_RR"], "bracket_id": "B1"}]),
        (route_after_critic, "swing_critic_obj", CRITIC_PATH_MAP,
         [{"verdict": v} for v in C.CRITIC_VERDICTS], [{"verdict": "maybe"}]),
    )
    passing = {route_after_pregate: C.N_SETUP, route_after_setup: C.N_CATALYST,
               route_after_trader: C.N_RISK_GATE, route_after_gate: C.N_CRITIC,
               route_after_critic: C.N_PM}
    for router, key, path_map, good, bad in cases:
        unsure = [{}, {key: None}, {key: "x"}, {key: {"passed": "yes"}}, {key: ["passed"]}]
        for state in unsure + [{key: value} for value in bad]:
            assert router(state) == C.N_EARLY_EXIT, (router.__name__, state)
            assert router(state) in path_map
        for value in good:
            assert router({key: value}) == passing[router] and passing[router] in path_map


def test_entry_nodes_write_only_declared_keys(monkeypatch):
    _, updates, _ = _run_entry_nodes(monkeypatch)
    for name, update in updates.items():
        assert set(update) == ENTRY_NODE_WRITES[name], name
        assert set(update) <= set(C.SWING_STATE_KEYS)
        for key, value in update.items():
            if key != "messages":
                json.dumps(value)
    assert updates[C.N_PM]["swing_pm_obj"]["decision"] == "ENTER"
    assert updates[C.N_VALIDATOR]["swing_outcome"] == C.ACTION_NO_TRADE
    assert updates[C.N_VALIDATOR]["swing_plan"]["reason_codes"] == ["ENTRY_DISABLED"]
    assert [e["role"] for u in updates.values() for e in u.get("swing_llm_log", [])] == list(
        ENTRY_ROLES
    )


def test_entry_readers_read_keys_written_earlier(monkeypatch):
    state, _, nodes = _run_entry_nodes(monkeypatch)
    node_written = set().union(*ENTRY_NODE_WRITES.values())
    reads = {}
    for name in ENTRY_NODES:
        view = Recording(state)
        nodes[name](view)
        reads[name] = view.read
        allowed = set().union(
            SELF_INITIAL.get(name, set()), *(ENTRY_NODE_WRITES[u] for u in ENTRY_UPSTREAM[name])
        )
        assert view.read & node_written <= allowed, (name, sorted(view.read & node_written))
    for name in (C.N_SKEPTIC, C.N_TRADER, C.N_PM):
        assert "swing_debate" in reads[name], name
    assert "swing_debate" not in reads[C.N_CRITIC]
    assert {"swing_quant", "swing_trader_obj", "swing_book"} <= reads[C.N_RISK_GATE]
    assert {"swing_pm_obj", "swing_llm_log", "swing_quant"} <= reads[C.N_VALIDATOR]
    assert {"swing_gate", "swing_critic_obj", "swing_setup_obj"} <= reads[C.N_EARLY_EXIT]


def test_risk_gate_node(monkeypatch):
    state = {**quant_state(), "swing_trader_obj": dict(TRADER_B1)}
    assert risk_gate_node(state) == {
        "swing_gate": {"passed": True, "codes": [], "bracket_id": "B1"}
    }
    unknown = {**state, "swing_trader_obj": {**TRADER_B1, "bracket_id": "B9"}}
    assert risk_gate_node(unknown) == {
        "swing_gate": {"passed": False, "codes": ["RG_UNKNOWN_ID"], "bracket_id": "B9"}
    }

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("gate exploded")

    monkeypatch.setattr("tradingagents.swing.setup.gates.check_bracket", broken)
    assert risk_gate_node(state) == {
        "swing_gate": {"passed": False, "codes": [], "bracket_id": "B1"}
    }


def test_entry_workflow_builds_each_role_once(monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    asked: list[str] = []

    def llm_for(role: str) -> Any:
        asked.append(role)
        return book.llm()

    build_entry_workflow(
        fetchers=kr_breakout_fetchers(), clock=_clock, llm_for=llm_for,
        counter=SwingCallCounter(cap=16),
    )
    assert sorted(asked) == sorted(ENTRY_ROLES) and len(asked) == 8
