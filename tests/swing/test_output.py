"""stdout firewall, contract-line format and output guard (spec §5.7)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.alphapulse_contract import contract_reader
from tradingagents.swing import contract as C, output, schemas
from tradingagents.swing.output import (
    GuardViolation,
    StdoutFirewall,
    format_contract_lines,
    guard_lines,
)

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
SHA = "1e45d64f10a582249a15f78a1cef18ddd32d934f0f1ea6856e1709d56f2a5d90"
DAY = date(2026, 9, 17)
REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT = Path("/srv/results/swing/reports/005930.KS_20260917_230000_entry/complete_report.md")


def _review_entry() -> dict:
    env = schemas.entry_envelope(run_id=RUN_ID, ticker="005930.KS", trade_date=DAY,
                                 signal_date=DAY, generated_at=GOLDEN_NOW,
                                 long_term_holding=False,
                                 sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED))
    return schemas.build_entry_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_RUNNER,
                                    reason_codes=[C.PIPELINE_NOT_READY],
                                    warnings=[]).model_dump(mode="json")


def _hold_manage() -> dict:
    env = schemas.manage_envelope(run_id=RUN_ID, ticker="247540.KQ", trade_date=DAY,
                                  signal_date=DAY, generated_at=GOLDEN_NOW,
                                  sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK),
                                  position_id="swp-0001", entry_plan_id="sw1-3f2a0c9d11e4b7a2",
                                  position_snapshot_sha=SHA, previous_stop_price=112100,
                                  exit_before=None)
    return schemas.build_manage_plan(env, action=C.ACTION_HOLD, decided_by=C.STAGE_MANAGE_RULES,
                                     reason_codes=[C.NO_CHANGE],
                                     warnings=[]).model_dump(mode="json")


def _settle() -> dict:
    return schemas.build_settle_summary(as_of=GOLDEN_NOW, settled=0, still_pending=0, voided=0,
                                        errors=0, run_id=RUN_ID).model_dump(mode="json")


def _entry_lines() -> list[str]:
    return format_contract_lines(C.MODE_ENTRY, payload=_review_entry(), report_path=REPORT)


def test_firewall_redirects_print_and_fd1_writes(capfd):
    capfd.readouterr()
    with StdoutFirewall() as firewall:
        print("chatter")
        os.write(1, b"raw\n")
        mid_out, mid_err = capfd.readouterr()
        assert mid_out == ""
        assert "chatter" in mid_err and "raw" in mid_err
        firewall.write_contract_lines(["SWING_DECISION: REVIEW"])
    out, _ = capfd.readouterr()
    assert out == "SWING_DECISION: REVIEW\n"


def test_firewall_restores_fd1_after_exception(capfd):
    with pytest.raises(RuntimeError, match="boom"), StdoutFirewall():
        raise RuntimeError("boom")
    capfd.readouterr()
    print("after")
    os.write(1, b"fd-after\n")
    out, err = capfd.readouterr()
    assert out == "after\nfd-after\n" and "after" not in err


# A child process with stdout as a pipe (block-buffered; -I ignores PYTHONUNBUFFERED): the run's
# execute() writes through buffers that the firewall's own sys.stdout swap does not cover - an
# import-time reference to the real stdout object, sys.__stdout__, and libc's stdio buffer.
# Whatever they hold must drain to stderr before fd 1 is restored (final review F2).
_LEAK_CHILD = r"""
import ctypes, sys
from datetime import datetime
sys.path.insert(0, sys.argv[1])
from tests.swing._book_samples import book_json
from tests.swing._fakes import offline_fetchers
from tradingagents.swing import contract as C, runner
from tradingagents.swing.quant import builder

IMPORT_TIME_STDOUT = sys.stdout  # a `def f(file=sys.stdout)` default or StreamHandler(sys.stdout)
LIBC = ctypes.CDLL(None)
root, writer, fail = sys.argv[2], sys.argv[3], sys.argv[4] == "raise"
real_execute = runner.execute

def chatty_execute(ctx):
    if writer == "ref":
        IMPORT_TIME_STDOUT.write("CHATTER-ref\n")
    elif writer == "dunder":
        sys.__stdout__.write("CHATTER-dunder\n")
    else:
        LIBC.printf(b"CHATTER-printf\n")
    if fail:
        raise RuntimeError("data source exploded")
    return real_execute(ctx)

runner.execute = chatty_execute
builder.default_fetchers = offline_fetchers  # the in-memory P1 nights: no network call
env = {C.ENV_RESULTS_DIR: root + "/results", C.ENV_CACHE_DIR: root + "/cache",
       C.ENV_SWING_BOOK: book_json()}
now = datetime.fromisoformat("2026-09-17T23:00:00+09:00")
# --quant-only: this raw `python -I` child installs no model fake, and the quant-only workflow
# makes no model call (manage reads the store and the data since P3, ruling R-56).
argv = ["entry", "005930.KS", "20260917", "--quant-only"]
sys.exit(runner.main(argv, environ=env, clock=lambda: now))
"""


@pytest.mark.parametrize("writer", ["ref", "dunder", "printf"])
@pytest.mark.parametrize("fail", [False, True], ids=["rc0", "rc1"])
def test_firewall_drains_every_stdout_buffer_to_stderr(tmp_path, writer, fail):
    env = {k: v for k, v in os.environ.items()
           if k != "PYTHONUNBUFFERED" and not k.startswith("TRADINGAGENTS_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _LEAK_CHILD, str(REPO_ROOT), str(tmp_path), writer,
         "raise" if fail else "ok"],
        cwd=str(tmp_path), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
        check=False)
    out = proc.stdout.decode("utf-8")
    err = proc.stderr.decode("utf-8", errors="replace")
    if fail:
        assert (proc.returncode, out) == (1, ""), err[-4000:]
        assert "data source exploded" in err
    else:
        assert proc.returncode == 0, err[-4000:]
        lines = out.split("\n")
        assert lines[-1] == "" and len(lines) == 4, out
        prefixes = (C.DECISION_PREFIX, C.PLAN_PREFIX, C.REPORT_PREFIX)
        assert all(line.startswith(prefix)
                   for line, prefix in zip(lines[:3], prefixes, strict=True)), out
    assert f"CHATTER-{writer}" not in out
    assert f"CHATTER-{writer}" in err


def test_firewall_exit_resets_its_state_when_dup2_fails(monkeypatch):
    saved_fd1 = os.dup(1)  # the failed restore leaves fd 1 on stderr; this puts it back
    saved_stdout = sys.stdout
    real_dup2 = os.dup2

    def failing_dup2(fd: int, fd2: int) -> None:
        raise OSError(9, "Bad file descriptor")

    firewall = StdoutFirewall()
    try:
        firewall.__enter__()
        monkeypatch.setattr(os, "dup2", failing_dup2)
        with pytest.raises(OSError, match="Bad file descriptor"):
            firewall.__exit__(None, None, None)
        monkeypatch.setattr(os, "dup2", real_dup2)
        assert sys.stdout is saved_stdout
        assert firewall._orig is None
        firewall.__exit__(None, None, None)  # a second exit is a no-op
    finally:
        real_dup2(saved_fd1, 1)
        os.close(saved_fd1)
        sys.stdout = saved_stdout


def test_firewall_refuses_a_second_enter():
    firewall = StdoutFirewall()
    with firewall, pytest.raises(RuntimeError, match="already active"):
        firewall.__enter__()


def test_write_contract_lines_needs_an_active_firewall():
    with pytest.raises(RuntimeError):
        StdoutFirewall().write_contract_lines(["SWING_DECISION: REVIEW"])


def test_format_lines_per_mode():
    entry = _review_entry()
    lines = format_contract_lines(C.MODE_ENTRY, payload=entry, report_path=REPORT)
    assert lines == ["SWING_DECISION: REVIEW", "SWING_PLAN_JSON: " + C.canonical_json(entry),
                     "SWING_REPORT_SAVED: " + str(REPORT)]
    manage = _hold_manage()
    lines = format_contract_lines(C.MODE_MANAGE, payload=manage, report_path=REPORT)
    assert lines == ["SWING_DECISION: HOLD", "SWING_MANAGE_JSON: " + C.canonical_json(manage),
                     "SWING_REPORT_SAVED: " + str(REPORT)]
    settle = _settle()
    assert format_contract_lines(C.MODE_SETTLE, payload=settle, report_path=None) == [
        "SWING_SETTLE_JSON: " + C.canonical_json(settle)]
    with pytest.raises(ValueError):
        format_contract_lines(C.MODE_ENTRY, payload=entry, report_path=None)


def test_guard_accepts_valid_lines():
    guard_lines(_entry_lines(), mode=C.MODE_ENTRY)
    guard_lines(format_contract_lines(C.MODE_MANAGE, payload=_hold_manage(), report_path=REPORT),
                mode=C.MODE_MANAGE)
    guard_lines(format_contract_lines(C.MODE_SETTLE, payload=_settle(), report_path=None),
                mode=C.MODE_SETTLE)


def _replace(index: int, text: str) -> list[str]:
    lines = _entry_lines()
    lines[index] = text
    return lines


def _bad_cases():
    entry = _entry_lines()
    settle = format_contract_lines(C.MODE_SETTLE, payload=_settle(), report_path=None)
    return [
        ("plan token", C.MODE_ENTRY, _replace(0, "SWING_DECISION: TRADE_PLAN_JSON")),
        ("report saved prefix", C.MODE_ENTRY, _replace(2, "Report saved: /x")),
        ("report saved words", C.MODE_ENTRY, _replace(2, "SWING_REPORT_SAVED: /ok report SAVED here")),
        ("bare decision word", C.MODE_ENTRY, _replace(0, " Review ")),
        ("U+2028 in JSON", C.MODE_ENTRY, _replace(1, 'SWING_PLAN_JSON: {"a":"\u2028"}')),
        ("non-ASCII JSON", C.MODE_ENTRY, _replace(1, 'SWING_PLAN_JSON: {"a":"\u00e9"}')),
        ("two lines for entry", C.MODE_ENTRY, entry[:2]),
        ("three lines for settle", C.MODE_SETTLE, settle * 3),
        ("prefixes out of order", C.MODE_ENTRY, [entry[1], entry[0], entry[2]]),
        ("JSON array", C.MODE_ENTRY, _replace(1, "SWING_PLAN_JSON: [1]")),
        ("JSON NaN", C.MODE_ENTRY, _replace(1, "SWING_PLAN_JSON: NaN")),
        ("relative report path", C.MODE_ENTRY,
         _replace(2, "SWING_REPORT_SAVED: results/swing/reports/x/complete_report.md")),
        ("decision differs from JSON", C.MODE_ENTRY, _replace(0, "SWING_DECISION: ENTER")),
        ("manage action on entry", C.MODE_ENTRY, _replace(0, "SWING_DECISION: HOLD")),
        ("carriage return", C.MODE_ENTRY, _replace(0, "SWING_DECISION: REVIEW\r")),
    ]


@pytest.mark.parametrize("name,mode,lines", _bad_cases(), ids=[c[0] for c in _bad_cases()])
def test_guard_rejects_each_condition(name, mode, lines):
    with pytest.raises(GuardViolation):
        guard_lines(lines, mode=mode)


def test_long_term_reader_sees_nothing():
    for mode, payload, report in ((C.MODE_ENTRY, _review_entry(), REPORT),
                                  (C.MODE_MANAGE, _hold_manage(), REPORT),
                                  (C.MODE_SETTLE, _settle(), None)):
        text = "\n".join(format_contract_lines(mode, payload=payload, report_path=report)) + "\n"
        assert contract_reader.read_stdout(text) == (None, None), mode
        assert contract_reader.read_trade_plan(text) is None, mode


def test_stderr_line_writes_one_canonical_line(capfd):
    capfd.readouterr()
    output.stderr_line(C.STATS_PREFIX, {"b": 1, "a": "é"})
    output.stderr_line(C.INPUT_ERROR_PREFIX, "BOOK_MISSING detail")
    out, err = capfd.readouterr()
    assert out == ""
    assert err == 'SWING_STATS: {"a":"\\u00e9","b":1}\nSWING_INPUT_ERROR: BOOK_MISSING detail\n'


def test_trade_plan_token_only_in_output_py():
    holders = sorted(p.relative_to(REPO_ROOT).as_posix()
                     for p in (REPO_ROOT / "tradingagents" / "swing").rglob("*.py")
                     if "__pycache__" not in p.parts
                     and "TRADE_PLAN_JSON" in p.read_text(encoding="utf-8"))
    assert holders == ["tradingagents/swing/output.py"]


def test_guard_constants_are_the_long_term_grammar():
    assert contract_reader.DECISION_WORDS == output.GUARD_LONG_TERM_DECISION_WORDS
    assert contract_reader.REPORT_SAVED_PREFIX == output.GUARD_LONG_TERM_REPORT_PREFIX
    assert contract_reader.TRADE_PLAN_PREFIX == output.GUARD_LONG_TERM_PLAN_TOKEN + ":"
    assert json.loads(json.dumps(list(output.GUARD_LINE_BREAKERS))) == [
        "\n", "\r", "\u2028", "\u2029", "\u0085"]
