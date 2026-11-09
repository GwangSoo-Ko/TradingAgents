"""P2 isolation (spec §7.1 I3, I4, I8; §7.2(3)): a standard entry — the whole LLM workflow,
the reused long-term sentiment node included — and the settle that scores its shadow leave the
process config, the long-term files and HOME untouched.

The model is the in-process scripted fake (``tests/swing/_fake_llm.py``, which also stubs the
reused sentiment node's sources) and the data the offline fixture set (``offline_fetchers``).
The subprocess version, where those sources run for real against the fake HTTP layer, is
``tests/swing_contract/test_swing_contract_p2.py::test_kr_enter_live_entry_contract``.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import offline_fetchers
from tests.swing._runner_helpers import fixed_clock, payload_of, run, swing_environ
from tradingagents.dataflows import config as config_module
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.swing.quant import builder


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def test_standard_run_leaves_long_term_state_untouched(tmp_path, capfd, monkeypatch):
    """Breaks if the LLM path (a swing node, the reused sentiment node or the resolver) calls
    set_config, writes outside <results>/swing and <cache>/swing, or writes under HOME."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers())
    llm_book = install_fake_llm(monkeypatch, ENTER_ROLES)
    set_config_calls: list = []
    monkeypatch.setattr(config_module, "set_config", lambda *a, **k: set_config_calls.append(a))
    config_before = copy.deepcopy(config_module._config)
    memory_log = Path(DEFAULT_CONFIG["memory_log_path"])
    memory_before = _digest(memory_log)
    before = _files(tmp_path)

    rc, lines, err = run(
        capfd, ["entry", "005930.KS", "20260917"],
        swing_environ(tmp_path, book=book_json()), fixed_clock(),
    )
    assert rc == 0, err
    assert lines[0] == "SWING_DECISION: NO_TRADE"
    assert set(llm_book.roles_called()) == set(ENTER_ROLES)  # the whole LLM path ran
    rc, lines, err = run(
        capfd, ["settle", "20260925"], swing_environ(tmp_path),
        fixed_clock("2026-09-25T23:00:00+09:00"),
    )
    assert rc == 0, err
    assert len(lines) == 1
    assert payload_of(lines)["settled"] == 1  # the standard shadow was scored

    assert config_module._config == config_before
    assert config_module._run_config.get() is None
    assert set_config_calls == []
    assert _digest(memory_log) == memory_before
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
