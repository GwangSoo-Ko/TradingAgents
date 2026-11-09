"""Swing source stays Python 3.10-compatible (spec §9; helper check, the authoritative one is
the CI 3.10 lane running test_import_all_swing_modules.py)."""

from __future__ import annotations

import ast
import sys
import warnings
from pathlib import Path

import pytest

from tests.alphapulse_contract import _deploy_helpers as dh
from tests.swing._sources import REPO_ROOT, SWING_SOURCES, SWING_TESTS

FILES = [*SWING_SOURCES, REPO_ROOT / "swing_main.py", *SWING_TESTS]
# module -> names that do not exist on Python 3.10
FORBIDDEN = {
    "enum": {"StrEnum"},
    "datetime": {"UTC"},
    "typing": {"Self", "LiteralString", "Never", "assert_never", "reveal_type", "Required",
               "NotRequired", "Unpack", "TypeVarTuple", "override", "assert_type"},
    "asyncio": {"TaskGroup", "timeout", "timeout_at", "Runner"},
    "contextlib": {"chdir"},
    "itertools": {"batched"},
    "hashlib": {"file_digest"},
}
FORBIDDEN_MODULES = {"tomllib"}
FORBIDDEN_BUILTINS = {"ExceptionGroup", "BaseExceptionGroup"}
NEW_NODES = tuple(getattr(ast, n) for n in ("TryStar", "TypeAlias", "TypeVar", "ParamSpec",
                                            "TypeVarTuple") if hasattr(ast, n))


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def py310_offenses(source: str) -> list[str]:
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
    found = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            found += [f"{line}: import {a.name}" for a in node.names
                      if a.name.split(".")[0] in FORBIDDEN_MODULES]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in FORBIDDEN_MODULES:
                found.append(f"{line}: from {node.module}")
            found += [f"{line}: from {node.module} import {a.name}" for a in node.names
                      if a.name in FORBIDDEN.get(node.module, ())]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = aliases.get(node.value.id)
            if module and node.attr in FORBIDDEN.get(module, ()):
                found.append(f"{line}: {module}.{node.attr}")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_BUILTINS:
            found.append(f"{line}: {node.id}")
        if NEW_NODES and isinstance(node, NEW_NODES):
            found.append(f"{line}: {type(node).__name__} syntax")
        if getattr(node, "type_params", None):
            found.append(f"{line}: generic type parameters")
    return found


def test_checker_sees_forbidden_names():
    planted = ("import enum, tomllib\nimport datetime as dt\nfrom typing import Self\n"
               "x = dt.UTC\nclass S(enum.StrEnum): pass\nraise ExceptionGroup('x', [])\n")
    found = py310_offenses(planted)
    for needle in ("import tomllib", "datetime.UTC", "from typing import Self", "enum.StrEnum",
                   "ExceptionGroup"):
        assert any(needle in f for f in found), (needle, found)
    assert py310_offenses("from typing_extensions import Self\nimport datetime\n"
                          "x = datetime.timezone.utc\n") == []


def test_the_file_set_covers_sources_entry_point_and_tests():
    names = {_rel(p) for p in FILES}
    assert {"swing_main.py", "tradingagents/swing/runner.py",
            "tests/swing/test_py310_compat.py"} <= names


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_no_forbidden_names(path):
    assert py310_offenses(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_no_pep701_fstrings(path):
    assert dh.pep701_offenses(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", FILES, ids=_rel)
def test_sources_parse_as_python_3_10(path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ast.parse(path.read_text(encoding="utf-8"), filename=_rel(path), feature_version=(3, 10))


def test_running_interpreter_is_supported():
    assert sys.version_info >= (3, 10)
