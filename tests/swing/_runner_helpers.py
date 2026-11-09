"""In-process helpers for runner tests: environ builder, fixed clock, captured runs."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from tradingagents.swing import contract as C, runner

FIXED_NOW = "2026-09-17T23:00:00+09:00"
_JSON_PREFIXES = (C.PLAN_PREFIX, C.MANAGE_PREFIX, C.SETTLE_PREFIX)


def fixed_clock(iso: str = FIXED_NOW) -> Callable[[], datetime]:
    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:
        raise ValueError(f"fixed_clock needs an offset: {iso!r}")
    return lambda: moment


def swing_environ(tmp_path: Path, *, book: str | None = None, live: str = "",
                  **extra: str) -> dict[str, str]:
    """The caller snapshot of a standard run: results/cache under tmp_path, no test clock."""
    env = {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache"),
           C.ENV_SWING_LIVE: live, C.ENV_SWING_BOOK: book or ""}
    env.update(extra)
    return env


def run(capfd: Any, argv: list[str], environ: Mapping[str, str] | None,
        clock: Callable[[], datetime] | None = None) -> tuple[int, list[str], str]:
    """(rc, stdout lines, stderr text) of one in-process ``runner.main`` call."""
    capfd.readouterr()
    rc = runner.main(argv, environ=environ, clock=clock)
    out, err = capfd.readouterr()
    lines = out.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return rc, lines, err


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def payload_of(lines: list[str]) -> dict:
    """Strict-JSON parse of the PLAN / MANAGE / SETTLE line."""
    for line in lines:
        for prefix in _JSON_PREFIXES:
            if line.startswith(prefix):
                value = json.loads(line[len(prefix):], parse_constant=_refuse_constant)
                if not isinstance(value, dict):
                    raise ValueError("the JSON line is not an object")
                return value
    raise AssertionError(f"no JSON contract line in {lines!r}")


def input_error_codes(err: str) -> list[str]:
    """The codes of every ``SWING_INPUT_ERROR:`` line on stderr."""
    return [line[len(C.INPUT_ERROR_PREFIX):].split(" ", 1)[0]
            for line in err.splitlines() if line.startswith(C.INPUT_ERROR_PREFIX)]
