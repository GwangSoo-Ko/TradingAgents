"""The swing source set, shared by the isolation, import-all, 3.10 and deploy-probe tests.

Swing sources are ``tradingagents/swing/**/*.py`` and ``tradingagents/dataflows/swing_*.py``
(spec §7.1 I2). Derived from the tree, never from a hand-kept list of module names.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _py_files(paths) -> list[Path]:
    return sorted(p for p in paths if p.suffix == ".py" and "__pycache__" not in p.parts)


def swing_sources(repo_root: Path = REPO_ROOT) -> list[Path]:
    package = _py_files((repo_root / "tradingagents" / "swing").rglob("*.py"))
    dataflows = _py_files((repo_root / "tradingagents" / "dataflows").glob("swing_*.py"))
    return package + dataflows


def module_name(repo_root: Path, path: Path) -> str:
    parts = list(path.relative_to(repo_root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def is_swing_module(name: str) -> bool:
    return (name == "tradingagents.swing" or name.startswith("tradingagents.swing.")
            or name.startswith("tradingagents.dataflows.swing_"))


SWING_SOURCES: list[Path] = swing_sources()
SWING_MODULES: list[str] = [module_name(REPO_ROOT, p) for p in SWING_SOURCES]
SWING_TESTS: list[Path] = _py_files([*(REPO_ROOT / "tests" / "swing").rglob("*.py"),
                                     *(REPO_ROOT / "tests" / "swing_contract").rglob("*.py")])
