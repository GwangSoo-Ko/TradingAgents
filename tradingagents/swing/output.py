"""stdout firewall, contract-line formatting and the output guard (spec §5.7).

During a run fd 1 points at stderr, so prints, library chatter, C-level writes and child
processes never reach the caller's stdout; the contract lines are written last, through a
duplicate of the saved fd 1, and only after ``guard_lines`` accepted them. Before the contract
lines and before fd 1 is restored, every buffer still bound for fd 1 (the original stdout
object, ``sys.__stdout__``, libc's stdio buffer) is flushed into stderr. The ``GUARD_*``
constants are the long-term grammar the swing lines must never resemble; this module is the
only swing file allowed to spell them.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tradingagents.swing import contract as C

GUARD_LONG_TERM_PLAN_TOKEN = "TRADE_PLAN_JSON"
GUARD_LONG_TERM_REPORT_PREFIX = "Report saved:"
GUARD_LONG_TERM_REPORT_WORDS = "report saved"
GUARD_LONG_TERM_DECISION_WORDS = frozenset({"buy", "overweight", "hold", "underweight", "sell",
                                            "review"})
GUARD_LINE_BREAKERS = ("\n", "\r", "\u2028", "\u2029", "\u0085")

_LAYOUT = {
    C.MODE_ENTRY: (C.DECISION_PREFIX, C.PLAN_PREFIX, C.REPORT_PREFIX),
    C.MODE_MANAGE: (C.DECISION_PREFIX, C.MANAGE_PREFIX, C.REPORT_PREFIX),
    C.MODE_SETTLE: (C.SETTLE_PREFIX,),
    C.MODE_BACKTEST: (C.BACKTEST_PREFIX,),
}
_JSON_PREFIXES = (C.PLAN_PREFIX, C.MANAGE_PREFIX, C.SETTLE_PREFIX, C.BACKTEST_PREFIX)
_ACTIONS = {C.MODE_ENTRY: C.ENTRY_ACTIONS, C.MODE_MANAGE: C.MANAGE_ACTIONS}


class GuardViolation(Exception):
    """The contract lines were refused; nothing is printed and the run ends with rc 1."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class StdoutFirewall:
    """Point fd 1 (and ``sys.stdout``) at stderr for the whole run; restore both on exit.

    ``sys.stdout`` is swapped as well as fd 1 because a test harness (pytest's capfd/capsys)
    or an embedding host may have replaced ``sys.stdout`` with an object that does not write
    through fd 1.
    """

    def __init__(self) -> None:
        self._orig: int | None = None
        self._sys_stdout: Any = None

    def __enter__(self) -> StdoutFirewall:
        if self._orig is not None:
            raise RuntimeError("StdoutFirewall is already active")
        sys.stdout.flush()
        orig = os.dup(1)
        try:
            os.dup2(2, 1)
        except BaseException:
            os.close(orig)
            raise
        self._orig = orig
        self._sys_stdout = sys.stdout
        sys.stdout = sys.stderr
        return self

    def _drain_to_stderr(self) -> None:
        """Flush every buffer that may hold bytes bound for fd 1 while fd 1 is still stderr.

        Besides the swapped-in ``sys.stdout`` that is the original stdout object (a reference a
        module took before the run: a ``file=sys.stdout`` default, ``StreamHandler(sys.stdout)``),
        ``sys.__stdout__`` (a different object under pytest or an embedding host) and libc's
        stdio buffer (C-level ``printf``). Left unflushed, they would drain to the caller's
        stdout once fd 1 is restored, at process exit.
        """
        streams = [sys.stdout, self._sys_stdout]
        if sys.__stdout__ is not None:
            streams.append(sys.__stdout__)
        for stream in streams:
            with contextlib.suppress(OSError, ValueError, AttributeError):
                stream.flush()
        with contextlib.suppress(OSError, AttributeError, TypeError):
            ctypes.CDLL(None).fflush(None)

    def write_contract_lines(self, lines: Sequence[str]) -> None:
        if self._orig is None:
            raise RuntimeError("StdoutFirewall is not active")
        self._drain_to_stderr()
        fd = os.dup(self._orig)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            out.write("\n".join(lines) + "\n")
            out.flush()

    def __exit__(self, *exc: object) -> None:
        if self._orig is None:
            return
        orig, self._orig = self._orig, None
        try:
            self._drain_to_stderr()
            os.dup2(orig, 1)
        finally:
            os.close(orig)
            sys.stdout = self._sys_stdout


def format_contract_lines(mode: str, *, payload: Mapping[str, Any],
                          report_path: Path | None) -> list[str]:
    """entry/manage: decision, JSON, report path; settle and backtest: the single JSON line."""
    body = C.canonical_json(dict(payload))
    if mode == C.MODE_SETTLE:
        return [C.SETTLE_PREFIX + body]
    if mode == C.MODE_BACKTEST:
        return [C.BACKTEST_PREFIX + body]
    if mode not in C.MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if report_path is None:
        raise ValueError(f"{mode} lines need a report path")
    json_prefix = C.PLAN_PREFIX if mode == C.MODE_ENTRY else C.MANAGE_PREFIX
    return [C.DECISION_PREFIX + str(payload["action"]), json_prefix + body,
            C.REPORT_PREFIX + str(report_path)]


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _check_long_term_grammar(line: str) -> None:
    for breaker in GUARD_LINE_BREAKERS:
        if breaker in line:
            raise GuardViolation(f"line holds a line break {breaker!r}")
    if GUARD_LONG_TERM_PLAN_TOKEN in line:
        raise GuardViolation("line holds the long-term plan token")
    if line.startswith(GUARD_LONG_TERM_REPORT_PREFIX):
        raise GuardViolation("line starts like the long-term report line")
    if GUARD_LONG_TERM_REPORT_WORDS in line.lower():
        raise GuardViolation("line holds the long-term report words")
    if line.strip().lower() in GUARD_LONG_TERM_DECISION_WORDS:
        raise GuardViolation("line is a bare long-term decision word")


def guard_lines(lines: Sequence[str], *, mode: str) -> None:
    """Raise ``GuardViolation`` unless ``lines`` are exactly the §5.7 contract lines of ``mode``."""
    layout = _LAYOUT.get(mode)
    if layout is None:
        raise GuardViolation(f"unknown mode {mode!r}")
    if len(lines) != len(layout):
        raise GuardViolation(f"{mode} prints {len(layout)} lines, got {len(lines)}")
    payload: dict | None = None
    for line, prefix in zip(lines, layout, strict=True):
        if not isinstance(line, str):
            raise GuardViolation("a contract line is not a string")
        _check_long_term_grammar(line)
        if not line.startswith(prefix):
            raise GuardViolation(f"expected a line starting with {prefix!r}")
        body = line[len(prefix):]
        if prefix in _JSON_PREFIXES:
            if not body.isascii():
                raise GuardViolation("the JSON line is not ASCII")
            try:
                payload = json.loads(body, parse_constant=_refuse_constant)
            except ValueError:
                raise GuardViolation("the JSON line is not strict JSON") from None
            if not isinstance(payload, dict):
                raise GuardViolation("the JSON line is not an object")
        elif prefix == C.REPORT_PREFIX and not Path(body).is_absolute():
            raise GuardViolation("the report path is not absolute")
    if mode in _ACTIONS:
        decision = lines[0][len(C.DECISION_PREFIX):]
        if decision not in _ACTIONS[mode]:
            raise GuardViolation(f"{decision!r} is not a {mode} action")
        if payload is None or payload.get("action") != decision:
            raise GuardViolation("the decision line differs from the JSON action")


def stderr_line(prefix: str, body: str | Mapping[str, Any]) -> None:
    """One diagnostic line on stderr: ``prefix + body`` (a mapping is written canonically)."""
    text = body if isinstance(body, str) else C.canonical_json(dict(body))
    sys.stderr.write(prefix + text + "\n")
    sys.stderr.flush()
