"""swing_main.py keeps its three literals in sync with the contract and blanks TRADINGAGENTS_*.

swing_main.py runs before the package can be imported (the package import loads .env), so
it spells ``SWING_INPUT_ERROR:``, ``IMPORT_FAILED`` and rc 3 as literals (spec §2.1); the
vocabulary AST rules do not cover it, this file does.
"""

from __future__ import annotations

import ast
import importlib
import os
import sys
from pathlib import Path

from tradingagents.swing import contract as C

REPO_ROOT = Path(__file__).resolve().parents[2]
SWING_MAIN = REPO_ROOT / "swing_main.py"


def _tree() -> ast.Module:
    return ast.parse(SWING_MAIN.read_text(encoding="utf-8"))


def _function(name: str) -> ast.FunctionDef:
    (fn,) = [n for n in _tree().body if isinstance(n, ast.FunctionDef) and n.name == name]
    return fn


def test_import_failed_literal_matches_contract():
    (handler,) = [n for n in ast.walk(_function("_main")) if isinstance(n, ast.ExceptHandler)]
    (call,) = [n for n in ast.walk(handler) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Name) and n.func.id == "print"]
    message = call.args[0]
    assert isinstance(message, ast.JoinedStr)
    head = message.values[0]
    assert isinstance(head, ast.Constant)
    assert head.value == C.INPUT_ERROR_PREFIX + C.IMPORT_FAILED + " "
    assert any(k.arg == "file" and ast.unparse(k.value) == "sys.stderr" for k in call.keywords)
    (ret,) = [n for n in handler.body if isinstance(n, ast.Return)]
    assert isinstance(ret.value, ast.Constant) and ret.value.value == C.RC_INPUT


def test_snapshot_is_taken_before_neutralizing_and_importing():
    body = _function("_main").body
    snapshot, neutralize, guarded = body[0], body[1], body[2]
    assert ast.unparse(snapshot) == "caller_env = dict(os.environ)"
    assert ast.unparse(neutralize) == "_neutralize_long_term_settings()"
    assert isinstance(guarded, ast.Try)
    (imp,) = guarded.body
    assert isinstance(imp, ast.ImportFrom) and imp.module == "tradingagents.swing.runner"
    assert ast.unparse(body[3]) == "return main(sys.argv[1:], environ=caller_env)"


def test_neutralize_blanks_every_tradingagents_var(tmp_path, monkeypatch):
    sys.modules.pop("swing_main", None)
    swing_main = importlib.import_module("swing_main")
    (tmp_path / ".env").write_text("TRADINGAGENTS_FOO=1\nOTHER_SETTING=kept\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRADINGAGENTS_SWING_LIVE", "full")
    monkeypatch.setenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", "abc")
    monkeypatch.delenv("OTHER_SETTING", raising=False)
    try:
        swing_main._neutralize_long_term_settings()
        assert os.environ["TRADINGAGENTS_FOO"] == ""
        assert os.environ["TRADINGAGENTS_SWING_LIVE"] == ""
        assert os.environ["TRADINGAGENTS_MAX_DEBATE_ROUNDS"] == ""
        assert "OTHER_SETTING" not in os.environ        # only TRADINGAGENTS_* is touched
    finally:
        os.environ.pop("TRADINGAGENTS_FOO", None)


def test_swing_main_has_no_module_level_side_effects():
    before = dict(os.environ)
    sys.modules.pop("swing_main", None)
    swing_main = importlib.import_module("swing_main")
    assert callable(swing_main._main) and callable(swing_main._neutralize_long_term_settings)
    assert dict(os.environ) == before
    kinds = [type(n).__name__ for n in _tree().body]
    assert kinds == ["Expr", "Import", "Import", "FunctionDef", "FunctionDef", "If"]
    imported = [a.name for n in _tree().body if isinstance(n, ast.Import) for a in n.names]
    assert imported == ["os", "sys"]
