"""P2-07: SwingTradingGraph's LLM resolver and counter wiring (spec §2.2, §2.7, §4.2; rulings
R-09, R-36, R-37, R-39)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import install_fake_llm
from tests.swing._fakes import kr_breakout_fetchers
from tests.swing._llm_states import GOLDEN_NOW
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.store import SwingStore, store_path_for

QUICK_ENTRY_ROLES = (C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_ADVOCATE,
                     C.ROLE_SKEPTIC, C.ROLE_TRADER, C.ROLE_CRITIC)
_SHARED = {"max_tokens": 32000, "thinking": "adaptive"}
QUICK_CONSTRUCTION = {"provider": "anthropic", "model": "claude-sonnet-5-5",
                      "base_url": None, "kwargs": {"effort": "high", **_SHARED}}
DEEP_CONSTRUCTION = {"provider": "anthropic", "model": "claude-opus-5-5",
                     "base_url": None, "kwargs": {"effort": "xhigh", **_SHARED}}
BORROWED = ("_provider_kwargs_for", "_base_url_for", "_build_cached", "_llm_for_tier")
OFF = C.RunFlags(C.LIVE_OFF)


def resolver_graph(tmp_path: Path, *, flags: C.RunFlags = OFF,
                   callbacks: list | None = None, **env: str) -> SwingTradingGraph:
    environ = {C.ENV_RESULTS_DIR: str(tmp_path / "results"),
               C.ENV_CACHE_DIR: str(tmp_path / "cache"), **env}
    cfg = build_swing_config(environ, flags)
    root = Path(cfg["swing_root"])
    return SwingTradingGraph(
        cfg,
        store=SwingStore(store_path_for(root, flags)),
        ops_store=SwingStore(root / "store" / "swing_store.jsonl"),
        clock=lambda: GOLDEN_NOW,
        callbacks=callbacks,
        fetchers=kr_breakout_fetchers(),
    )


def test_quick_roles_share_one_tier_client(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path)
    clients = {id(graph._llm_for(role)) for role in QUICK_ENTRY_ROLES}
    assert len(clients) == 1
    assert book.constructions == [QUICK_CONSTRUCTION]
    assert graph._llm_for(C.ROLE_MANAGE_CATALYST) is graph._llm_for(C.ROLE_SETUP)


def test_deep_role_takes_the_role_path(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path)
    quick = graph._llm_for(C.ROLE_TRADER)
    deep = graph._llm_for(C.ROLE_PM)
    assert deep is not quick
    assert graph._llm_for(C.ROLE_REVIEWER) is deep  # same spec -> one client (dedup)
    assert book.constructions == [QUICK_CONSTRUCTION, DEEP_CONSTRUCTION]
    assert (deep.model_name, quick.model_name) == ("claude-opus-5-5", "claude-sonnet-5-5")


def test_max_retries_reaches_both_tiers(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path, **{C.ENV_LLM_MAX_RETRIES: "3"})
    graph._llm_for(C.ROLE_TRADER)
    graph._llm_for(C.ROLE_PM)
    assert [c["kwargs"].get("max_retries") for c in book.constructions] == [3, 3]
    assert [c["model"] for c in book.constructions] == ["claude-sonnet-5-5", "claude-opus-5-5"]
    assert {k: v for k, v in book.constructions[1]["kwargs"].items() if k != "max_retries"} == (
        DEEP_CONSTRUCTION["kwargs"])


def test_roles_outside_swing_are_key_errors(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path)
    for role in ("portfolio_manager", "trader", "bogus", ""):
        with pytest.raises(KeyError, match="is not a swing role"):
            graph._llm_for(role)
    assert book.constructions == []
    assert graph._llm_for(C.ROLE_REFLECTOR) is graph._llm_for(C.ROLE_TRADER)
    assert book.constructions == [QUICK_CONSTRUCTION]


def test_missing_deep_spec_is_a_key_error(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    graph = resolver_graph(tmp_path)
    graph.config["role_models"] = {
        role: spec for role, spec in graph.config["role_models"].items() if role != C.ROLE_PM}
    with pytest.raises(KeyError):
        graph._llm_for(C.ROLE_PM)
    graph.config["role_models"] = None
    with pytest.raises(KeyError):
        graph._llm_for(C.ROLE_REVIEWER)
    assert book.constructions == []  # never a silent fallback to the tier (Sonnet) client


def test_no_client_at_construction_and_counter_cap(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    external = SwingCallCounter(cap=1)
    graph = resolver_graph(tmp_path, callbacks=[external])
    assert book.constructions == []
    assert graph._llm_cache == {}
    assert isinstance(graph.counter, SwingCallCounter)
    assert graph.counter.cap == 16 and graph.counter.requests == 0
    assert graph.callbacks == [external]
    assert all(cb is not graph.counter for cb in graph.callbacks)


def test_borrowed_methods_are_the_long_term_functions():
    for name in BORROWED:
        assert getattr(SwingTradingGraph, name) is getattr(TradingAgentsGraph, name), name
    assert SwingTradingGraph._llm_for is not TradingAgentsGraph._llm_for
    assert not issubclass(SwingTradingGraph, TradingAgentsGraph)


class _App:
    """Records the config each invoke/stream call receives."""

    def __init__(self) -> None:
        self.configs: list[dict] = []

    def invoke(self, state, config=None):
        self.configs.append(config)
        return {"done": True}

    def stream(self, state, config=None, stream_mode=None):
        self.configs.append(config)
        yield "values", {"done": True}


def test_invoke_passes_the_counter_only_in_the_config(tmp_path):
    external = SwingCallCounter(cap=1)
    graph = resolver_graph(tmp_path, callbacks=[external])
    app = _App()
    assert graph._invoke(app, {}) == {"done": True}
    graph.trace = 1
    assert graph._invoke(app, {}) == {"done": True}
    for config in app.configs:
        assert config["callbacks"] == [external, graph.counter]
    plain = resolver_graph(tmp_path / "plain")
    plain._invoke(app, {})
    assert app.configs[-1] == {"callbacks": [plain.counter]}


def test_quant_only_run_builds_no_client_and_counts_nothing(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, {})
    flags = C.RunFlags(C.LIVE_OFF, quant_only=True)
    graph = resolver_graph(tmp_path, flags=flags)
    result = graph.run_entry("005930.KS", "2026-09-17", as_of=GOLDEN_NOW,
                             book=parse_book(book_json(), required=True, now=None),
                             flags=flags, run_id="0" * 32)
    assert result.payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    assert (graph.counter.requests, graph.counter.by_role) == (0, {})
    assert book.constructions == [] and book.calls == []
