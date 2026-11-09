"""Importing every swing module and swing_main writes nothing, needs no network and spawns
nothing (spec §7.2(2)): the long-term deploy walk does not check writes outside main.py's
import set, so swing runs the same probe over its own modules."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests.alphapulse_contract.harness import PACKAGE_DIR as ALPHAPULSE_DIR, base_env
from tests.swing._sources import REPO_ROOT, SWING_MODULES


def _run_probe(tmp_path: Path, spec: dict) -> tuple[dict, Path]:
    run_dir = tmp_path / "probe"
    for sub in ("home", "tmp", "cwd", "fake_app", "selftest"):
        (run_dir / sub).mkdir(parents=True)
    spec = {**spec, "self_test": str(run_dir / "selftest")}
    (run_dir / "probe_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(ALPHAPULSE_DIR / "_deploy_helpers.py"), str(REPO_ROOT),
         str(run_dir)],
        cwd=str(run_dir / "cwd"), env=base_env(run_dir, "005930.KS"), capture_output=True,
        timeout=600, check=False)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-4000:]
    return json.loads((run_dir / "probe.json").read_text(encoding="utf-8")), run_dir


def test_importing_swing_writes_nothing_and_needs_no_network(tmp_path):
    """Breaks if any swing module (or swing_main) writes a file, makes a directory, opens a
    connection or spawns a process at import time: a cache warm-up, a mkdir of the swing root,
    an eager yfinance cache move, a reachability probe."""
    modules = [*SWING_MODULES, "swing_main"]
    probe, run_dir = _run_probe(tmp_path, {"modules": modules})
    seen = probe["self_test"]
    assert ("open", seen["canary"]) in [tuple(w) for w in seen["writes"]], seen
    assert "socket.create_connection" in seen["blocked"], seen
    assert [r["module"] for r in probe["imports"]] == modules
    failed = [f"{r['module']}: {r['error']}" for r in probe["imports"] if not r["ok"]]
    assert failed == []
    for r in probe["imports"]:
        assert Path(r["file"]).resolve().is_relative_to(REPO_ROOT.resolve()), r
    assert probe["writes"] == [], json.dumps(probe["writes"], indent=1)[:4000]
    assert probe["network"] == [] and probe["blocked"] == []
    assert probe["processes"] == []
    for sub in ("cwd", "home", "tmp"):
        assert list((run_dir / sub).rglob("*")) == [], sub
