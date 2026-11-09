"""The swing LLM block is the deep-analysis one (spec §2.7, user decision 8).

swing copies main.build_config()'s values instead of importing main.py; this test (the only
place that imports main) fails when the deep-analysis models or efforts move, so swing moves
with them in the same change.
"""

from __future__ import annotations

import types

import main
from tests.swing._fake_llm import install_fake_llm
from tests.swing.test_graph_resolver import resolver_graph
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config

_TOP_KEYS = ("llm_provider", "deep_think_llm", "quick_think_llm", "anthropic_effort",
             "anthropic_thinking", "anthropic_max_tokens", "output_language")
_SPEC_KEYS = ("provider", "model", "anthropic_effort")


def test_swing_llm_block_matches_main_build_config(tmp_path):
    long_term = main.build_config()
    swing = build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "r"),
                                C.ENV_CACHE_DIR: str(tmp_path / "c")}, C.RunFlags(C.LIVE_OFF))
    assert {k: swing[k] for k in _TOP_KEYS} == {k: long_term[k] for k in _TOP_KEYS}
    deep_judge = long_term["role_models"]["portfolio_manager"]
    for role in (C.ROLE_PM, C.ROLE_REVIEWER):
        spec = swing["role_models"][role]
        assert {k: spec[k] for k in _SPEC_KEYS} == {k: deep_judge[k] for k in _SPEC_KEYS}, role


def test_swing_resolver_kwargs_match_main_resolver(tmp_path, monkeypatch):
    """The borrowed resolver gives swing's quick and deep roles the clients main.py's resolver
    builds for its trader (quick tier) and portfolio manager (role path)."""
    book = install_fake_llm(monkeypatch, {})
    long_term = types.SimpleNamespace(config=main.build_config(), _llm_cache={}, callbacks=[])
    for name in ("_provider_kwargs_for", "_base_url_for", "_build_cached", "_llm_for_tier",
                 "_llm_for"):
        setattr(long_term, name, types.MethodType(getattr(TradingAgentsGraph, name), long_term))
    long_term._llm_for("trader")
    long_term._llm_for("portfolio_manager")
    main_built = [(c["provider"], c["model"], c["kwargs"]) for c in book.constructions]
    book.constructions.clear()
    graph = resolver_graph(tmp_path)
    graph._llm_for(C.ROLE_TRADER)
    graph._llm_for(C.ROLE_PM)
    swing_built = [(c["provider"], c["model"], c["kwargs"]) for c in book.constructions]
    assert len(main_built) == 2
    assert swing_built == main_built
