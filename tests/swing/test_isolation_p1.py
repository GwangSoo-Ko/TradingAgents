"""P1 isolation (§3.1, §7.2(3)): only the quant builder reaches data fetchers, the swing data
modules never reach back into swing, and a quant-only run plus settle leave every long-term
file, the process-wide config and HOME untouched."""

from __future__ import annotations

import copy
from pathlib import Path

from tests.alphapulse_contract import _deploy_helpers as dh
from tests.swing._book_samples import book_json
from tests.swing._fakes import kr_breakout_fetchers
from tests.swing._runner_helpers import fixed_clock, run, swing_environ
from tradingagents.dataflows import config as config_module
from tradingagents.dataflows.router import VENDOR_METHODS
from tradingagents.swing.quant import builder

REPO_ROOT = Path(__file__).resolve().parents[2]
SWING_DIR = REPO_ROOT / "tradingagents" / "swing"
DATAFLOWS_DIR = REPO_ROOT / "tradingagents" / "dataflows"
DATA_IMPORT_PREFIXES = (
    "tradingagents.dataflows.swing_",
    "tradingagents.dataflows.vendors",
    "tradingagents.agents.tools",
    "tradingagents.agents.context",
    "tradingagents.graph.settlement",
)
SWING_DATA_MODULES = {"swing_bars.py", "swing_dart.py", "swing_naver.py", "swing_yahoo.py"}
# agents/prompts.py may take these pure formatters from agents.context (ruling R-51), nothing else
PROMPTS_CONTEXT_NAMES = frozenset(
    {"get_language_instruction", "report_or_absent", "opponent_argument_or_opening"}
)


def _targets(imp: dict) -> list[str]:
    """``from a.b import c`` may name module ``a.b.c``: check the module and each name."""
    return [imp["module"], *(f"{imp['module']}.{name}" for name in imp["names"])]


def _is_data_import(target: str) -> bool:
    return any(target.startswith(prefix) for prefix in DATA_IMPORT_PREFIXES)


def data_import_offenders(path: Path, rel: str) -> list[str]:
    offenders = []
    for imp in dh.scan_imports(path, rel):  # TYPE_CHECKING imports are excluded by scan_imports
        hits = sorted({t for t in _targets(imp) if _is_data_import(t)})
        if not hits or rel == "quant/builder.py":
            continue
        if rel == "runner.py" and imp["module"] == "tradingagents.dataflows.swing_bars":
            continue
        if (rel == "graph.py" and imp["module"] == "tradingagents.agents.context"
                and set(imp["names"]) <= {"build_instrument_context"}):
            continue
        if (rel == "agents/prompts.py" and imp["module"] == "tradingagents.agents.context"
                and set(imp["names"]) <= PROMPTS_CONTEXT_NAMES):
            continue
        offenders.append(f"{imp['where']}: {', '.join(hits)}")
    return offenders


def test_only_builder_imports_data_fetchers():
    offenders = []
    for path in sorted(SWING_DIR.rglob("*.py")):
        offenders += data_import_offenders(path, path.relative_to(SWING_DIR).as_posix())
    assert offenders == []


def test_data_import_checker_reports_a_quant_module(tmp_path):
    sample = tmp_path / "gates.py"
    sample.write_text(
        "from typing import TYPE_CHECKING\n"
        "from tradingagents.dataflows import swing_naver\n"
        "if TYPE_CHECKING:\n"
        "    from tradingagents.dataflows.swing_dart import DartFiling\n",
        encoding="utf-8",
    )
    assert data_import_offenders(sample, "quant/gates.py") == [
        "quant/gates.py:2: tradingagents.dataflows.swing_naver"
    ]
    assert data_import_offenders(sample, "quant/builder.py") == []


def test_dataflows_swing_never_import_swing():
    files = sorted(DATAFLOWS_DIR.glob("swing_*.py"))
    assert {p.name for p in files} == SWING_DATA_MODULES
    offenders = [
        imp["where"]
        for path in files
        for imp in dh.scan_imports(path, path.name)
        if any(t.startswith("tradingagents.swing") for t in _targets(imp))
    ]
    assert offenders == []


def test_router_still_has_no_swing_entries():
    for method, vendors in VENDOR_METHODS.items():
        assert "swing" not in method
        for vendor, impl in vendors.items():
            assert "swing" not in vendor
            assert "swing" not in getattr(impl, "__module__", "")


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def test_quant_only_run_leaves_long_term_state_untouched(tmp_path, capfd, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(builder, "default_fetchers", lambda: kr_breakout_fetchers())
    set_config_calls: list = []
    monkeypatch.setattr(config_module, "set_config", lambda *a, **k: set_config_calls.append(a))
    config_before = copy.deepcopy(config_module._config)
    before = _files(tmp_path)

    rc, lines, _ = run(
        capfd, ["entry", "005930.KS", "20260917", "--quant-only"],
        swing_environ(tmp_path, book=book_json()), fixed_clock(),
    )
    assert rc == 0 and lines[0] == "SWING_DECISION: NO_TRADE"
    rc, lines, _ = run(
        capfd, ["settle", "20260925"], swing_environ(tmp_path),
        fixed_clock("2026-09-25T23:00:00+09:00"),
    )
    assert rc == 0 and len(lines) == 1

    assert config_module._config == config_before
    assert set_config_calls == []
    results, cache = tmp_path / "results", tmp_path / "cache"
    new = sorted(_files(tmp_path) - before)
    assert new, "the run wrote nothing"
    swing_roots = (results / "swing", cache / "swing")
    outside = [p for p in new if not any(p.is_relative_to(root) for root in swing_roots)]
    assert outside == []
    assert not (results / "reports").exists()
    assert not (cache / "checkpoints").exists()
    names = {p.name for p in _files(tmp_path)}
    assert "trading_memory.md" not in names
    assert "opendart_corpcode.zip" not in names
    assert not any(n.endswith("-YFin-data.csv") for n in names)
    assert not any("TradingAgentsStrategy_logs" in p.parts for p in _files(tmp_path))
    assert list(home.rglob("*")) == []


def test_prompts_imports_only_pure_formatters(tmp_path):
    sample = tmp_path / "prompts.py"
    sample.write_text(
        "from tradingagents.agents.context import get_language_instruction, report_or_absent\n"
        "from tradingagents.agents.context import resolve_instrument_identity\n"
        "import tradingagents.agents.tools\n",
        encoding="utf-8",
    )
    assert data_import_offenders(sample, "agents/prompts.py") == [
        "agents/prompts.py:2: tradingagents.agents.context, "
        "tradingagents.agents.context.resolve_instrument_identity",
        "agents/prompts.py:3: tradingagents.agents.tools",
    ]
    assert data_import_offenders(sample, "agents/trader.py")[0] == (
        "agents/trader.py:1: tradingagents.agents.context, "
        "tradingagents.agents.context.get_language_instruction, "
        "tradingagents.agents.context.report_or_absent"
    )
    real = SWING_DIR / "agents" / "prompts.py"
    assert data_import_offenders(real, "agents/prompts.py") == []


def _long_term_llm_hit(target: str, rel: str) -> bool:
    if target.startswith("tradingagents.graph.trading_graph"):
        return rel != "graph.py"
    if target.startswith(("tradingagents.agents.structured", "tradingagents.agents.schemas")):
        return rel != "agents/prompts.py"
    return target == "cli" or target.startswith("cli.")


def long_term_llm_offenders(path: Path, rel: str) -> list[str]:
    """Imports of the long-term LLM side outside the module allowed to make them (R-51)."""
    offenders = []
    for imp in dh.scan_imports(path, rel):
        hits = sorted({t for t in _targets(imp) if _long_term_llm_hit(t, rel)})
        if hits:
            offenders.append(f"{imp['where']}: {', '.join(hits)}")
    return offenders


def test_long_term_llm_imports_are_confined(tmp_path):
    offenders = []
    for path in sorted(SWING_DIR.rglob("*.py")):
        offenders += long_term_llm_offenders(path, path.relative_to(SWING_DIR).as_posix())
    assert offenders == []
    sample = tmp_path / "sample.py"
    sample.write_text(
        "from tradingagents.graph.trading_graph import TradingAgentsGraph\n"
        "import cli.stats_handler\n"
        "from tradingagents.agents.structured import NO_EXTERNAL_TOOLS\n",
        encoding="utf-8",
    )
    assert long_term_llm_offenders(sample, "agents/trader.py") == [
        "agents/trader.py:1: tradingagents.graph.trading_graph, "
        "tradingagents.graph.trading_graph.TradingAgentsGraph",
        "agents/trader.py:2: cli.stats_handler",
        "agents/trader.py:3: tradingagents.agents.structured, "
        "tradingagents.agents.structured.NO_EXTERNAL_TOOLS",
    ]
    assert long_term_llm_offenders(sample, "agents/llm.py")[1] == (
        "agents/llm.py:2: cli.stats_handler")
    assert long_term_llm_offenders(sample, "graph.py") == [
        "graph.py:2: cli.stats_handler",
        "graph.py:3: tradingagents.agents.structured, "
        "tradingagents.agents.structured.NO_EXTERNAL_TOOLS",
    ]


def _imports_long_term_analysts(path: Path, rel: str) -> bool:
    return any(
        target.startswith("tradingagents.agents.analysts")
        for imp in dh.scan_imports(path, rel)
        for target in _targets(imp)
    )


def test_only_the_sentiment_wrapper_imports_long_term_analysts(tmp_path):
    """§2.2, ruling R-51: the reused sentiment node is the only long-term agent swing runs."""
    importers = []
    for path in sorted(SWING_DIR.rglob("*.py")):
        rel = path.relative_to(SWING_DIR).as_posix()
        if _imports_long_term_analysts(path, rel):
            importers.append(rel)
    assert importers == ["agents/sentiment.py"]
    sample = tmp_path / "trader.py"
    sample.write_text("from tradingagents.agents import analysts\n", encoding="utf-8")
    assert _imports_long_term_analysts(sample, "agents/trader.py") is True
