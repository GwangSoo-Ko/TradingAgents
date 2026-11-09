"""Every swing module imports on this interpreter (the authoritative 3.10 check on CI's 3.10
lane, spec §9), and swing_main imports in a fresh process."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys

import pytest

from tests.swing._sources import REPO_ROOT, SWING_MODULES


def test_the_swing_module_list_is_derived_from_the_tree():
    assert "tradingagents.swing" in SWING_MODULES
    assert "tradingagents.swing.runner" in SWING_MODULES
    assert "tradingagents.swing.quant.ticks" in SWING_MODULES


@pytest.mark.parametrize("name", SWING_MODULES)
def test_every_swing_module_imports(name):
    importlib.import_module(name)


def test_swing_main_imports_in_a_subprocess(tmp_path):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import swing_main; "
            "from tradingagents.swing import runner; "
            "assert callable(swing_main._main) and callable(runner.main)")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run([sys.executable, "-c", code, str(REPO_ROOT)], cwd=str(tmp_path),
                          env=env, capture_output=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-4000:]
    assert proc.stdout == b""
