"""``scripts/smoke_swing_anthropic.py`` (spec §2.7, §10 P2): the operator's live smoke of swing's
own LLM block. Tests never reach the Anthropic API: they run the offline dry run, the exit codes
that stop before any client is built, and the live code path against the in-process fake
factory."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests.swing._fake_llm import install_fake_llm
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import UNATTRIBUTED_ROLE
from tradingagents.swing.config import build_swing_config

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_swing_anthropic.py"
QUICK_LINE = ("swing_trader anthropic claude-sonnet-5-5 effort=high thinking=adaptive "
              "max_tokens=32000")
DEEP_LINE = ("swing_portfolio_manager anthropic claude-opus-5-5 effort=xhigh "
             "thinking=adaptive max_tokens=32000")
KEY = "sk-ant-not-a-real-key-0123456789"
PLANNED = [
    {"role": "swing_trader", "provider": "anthropic", "model": "claude-sonnet-5-5",
     "effort": "high", "thinking": "adaptive", "max_tokens": 32000},
    {"role": "swing_portfolio_manager", "provider": "anthropic",
     "model": "claude-opus-5-5", "effort": "xhigh", "thinking": "adaptive", "max_tokens": 32000},
]
# One argument set that validates as both SwingCatalystPick and SwingPMPick (extra keys are
# ignored by the pick schemas), so the fake answers both cases whatever its call order.
BOTH_PICKS = {"catalyst_bias": "neutral", "flow_bias": "unavailable", "narrative": "smoke",
              "decision": "NO_TRADE", "risk_tier": "standard", "no_trade_reason": "other",
              "thesis": "smoke", "reduced_for": [], "decisive_evidence": "smoke",
              "objections": [], "would_be_wrong_if": "smoke"}


@pytest.fixture
def smoke():
    spec = importlib.util.spec_from_file_location("smoke_swing_anthropic", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refuse_client(*args, **kwargs):
    raise AssertionError("the smoke built an LLM client")


def test_dry_run_needs_no_key_and_prints_the_anthropic_pairs(smoke, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("tradingagents.graph.trading_graph.create_llm_client", _refuse_client)
    assert smoke.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert QUICK_LINE in out
    assert DEEP_LINE in out
    assert "anthropic claude-sonnet-5-5 effort=high" in out
    assert "anthropic claude-opus-5-5 effort=xhigh" in out
    assert "vertex" not in out.lower() and "GOOGLE_CLOUD" not in out
    assert "project=" not in out and "location=" not in out


def test_plan_matches_the_swing_config(smoke, tmp_path):
    cfg = build_swing_config(
        {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")},
        C.RunFlags("off"),
    )
    assert smoke.plan_calls(cfg) == PLANNED
    assert [case[0] for case in smoke.CASES] == [C.ROLE_TRADER, C.ROLE_PM]
    assert [smoke.describe(row) for row in PLANNED] == [QUICK_LINE, DEEP_LINE]


def test_missing_key_is_exit_2_and_prints_no_key(smoke, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("tradingagents.graph.trading_graph.create_llm_client", _refuse_client)
    assert smoke.main([]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_missing_anthropic_extra_is_exit_3(smoke, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(smoke, "_missing_dependency",
                        lambda: "langchain_anthropic is not importable")
    monkeypatch.setattr("tradingagents.graph.trading_graph.create_llm_client", _refuse_client)
    assert smoke.main([]) == 3
    captured = capsys.readouterr()
    assert "langchain_anthropic" in captured.err
    assert KEY not in captured.out + captured.err


def test_missing_dependency_names_langchain_anthropic(smoke, monkeypatch):
    def refuse(name):
        raise ImportError(f"no {name}")

    monkeypatch.setattr(smoke.importlib, "import_module", refuse)
    assert "langchain_anthropic" in smoke._missing_dependency()


def test_error_detail_masks_the_key(smoke, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert KEY not in smoke._short(f"401 invalid x-api-key {KEY}")


def test_script_has_no_vertex_or_google_branch(smoke):
    text = SCRIPT.read_text(encoding="utf-8").lower()
    for needle in ("vertex", "google", "--project", "--location", "adc"):
        assert needle not in text, needle
    assert smoke.OPTIONAL_MODULES == ("langchain_anthropic",)


def test_live_path_builds_swing_clients_and_reports_ok(smoke, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(smoke, "_missing_dependency", lambda: None)
    book = install_fake_llm(monkeypatch, {UNATTRIBUTED_ROLE: {"structured": BOTH_PICKS}})
    assert smoke.main([]) == 0
    captured = capsys.readouterr()
    out = captured.out
    assert KEY not in out + captured.err
    lines = [line for line in out.splitlines() if line.startswith(("[ok]", "[FAIL]"))]
    assert [line.split()[:3] for line in lines] == [
        ["[ok]", "swing_trader", "SwingCatalystPick"],
        ["[ok]", "swing_portfolio_manager", "SwingPMPick"],
    ]
    assert all("requests=1 miss=-" in line for line in lines)
    assert "RESULT: both calls answered through the tool" in out
    assert [(c["provider"], c["model"], c["kwargs"]) for c in book.constructions] == [
        ("anthropic", "claude-sonnet-5-5",
         {"effort": "high", "max_tokens": 32000, "thinking": "adaptive"}),
        ("anthropic", "claude-opus-5-5",
         {"effort": "xhigh", "max_tokens": 32000, "thinking": "adaptive"}),
    ]


def test_a_miss_is_exit_1(smoke, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(smoke, "_missing_dependency", lambda: None)
    install_fake_llm(monkeypatch, {UNATTRIBUTED_ROLE: {"structured": "fail"}})
    assert smoke.main([]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] swing_trader SwingCatalystPick requests=2 miss=NO_TOOL_CALL" in out
    assert "[FAIL] swing_portfolio_manager SwingPMPick requests=2 miss=NO_TOOL_CALL" in out
    assert "at least one call missed" in out
