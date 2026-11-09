"""Swing P4A subprocess contract, the operator backtest (spec §6.6; rulings R-34, R-36, R-44,
R-46, R-60, R-69, R-81, K26): ``swing_main.py backtest`` from the real entry point, on the fixture
data, with the env test clock 2026-09-28 09:00 KST (LIVE off) unless a test says otherwise.

Three subprocess functions, each at most 10 cells (the M15 lesson): a quant-only KR+US run and
its re-run, a library-mode ``--llm`` run, and a cell that outlives its alarm and the resume after
it. The plan ids come from ``tests/swing/_llm_states.py``; ``backtest_id``s are recomputed, never
pinned. Each docstring names the production change the test catches (mutation rule)."""

from __future__ import annotations

import json
from datetime import date

from tests.swing._fake_llm import ENTER_ROLES
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS, US_BT_QUANT_PLAN_IDS
from tests.swing_contract.harness_swing import (
    BACKTEST_LINE_RE,
    DART_KEY,
    ENTER_SPEC,
    SwingProc,
    assert_home_and_roots_untouched,
    backtest_dir,
    backtest_records,
    manage_spec,
    run_swing,
)
from tradingagents.swing import contract as C
from tradingagents.swing.backtest import BacktestRequest, backtest_id_for, read_cells
from tradingagents.swing.schemas import SwingBacktestSummary

BT_NOW = "2026-09-28T09:00:00+09:00"
BT_DATA = {"swing_data": {"dart_b_status": "013"}}
KR = "005930.KS"
ZERO_SKIPS = {"ALREADY_IN_SWING": 0, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}


def _backtest(tmp_path, argv, *, run_dir, swing_spec=None, patches=None) -> SwingProc:
    return run_swing(tmp_path, argv, run_dir=run_dir, now=BT_NOW, book=None,
                     extra={"DART_API_KEY": DART_KEY}, swing_spec=swing_spec or BT_DATA,
                     patches=patches, timeout=240)


def _summary(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 1 and BACKTEST_LINE_RE.match(proc.lines[0]), proc.lines
    payload = proc.payload
    SwingBacktestSummary.model_validate(payload)
    assert proc.captures["network"]["blocked"] == []
    assert proc.captures["network"]["unrouted"] == []
    return payload


def _stats(proc: SwingProc) -> dict:
    (line,) = [line for line in proc.stderr.splitlines() if line.startswith(C.STATS_PREFIX)]
    return json.loads(line[len(C.STATS_PREFIX):])


def test_backtest_quant_only_contract(tmp_path):
    """Break: print a second stdout line or another prefix, write the run outside
    ``<swing_root>/backtest/<backtest_id>/`` (the operational store or reports), let the KR or
    US cells of the subprocess differ from the in-process engine, or re-run complete cells on a
    second invocation -- the line alpha-pulse's guard and the operator read changes, a backtest
    pollutes production state, or a resume duplicates plans."""
    run_dir = tmp_path / "quant"
    argv = ["backtest", f"{KR},ACME", "--start", "2026-09-14", "--end", "2026-09-17"]
    proc = _backtest(tmp_path, argv, run_dir=run_dir)
    payload = _summary(proc)
    backtest_id = backtest_id_for(
        BacktestRequest(("005930.KS", "ACME"), date(2026, 9, 14), date(2026, 9, 17)))
    assert payload["backtest_id"] == backtest_id
    assert (payload["tickers"], payload["llm"], payload["as_of"]) == (
        ["005930.KS", "ACME"], False, BT_NOW)
    assert payload["cells"] == {"quant_only": {"plans": 8, **ZERO_SKIPS}}
    days = ("2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17")
    plans = backtest_records(run_dir, backtest_id)
    assert [r["plan"]["plan_id"] for r in plans] == [
        ids[d] for d in days for ids in (KR_BT_QUANT_PLAN_IDS, US_BT_QUANT_PLAN_IDS)]
    out_dir = backtest_dir(run_dir, backtest_id)
    assert payload["summary_path"] == str((out_dir / "summary.json").resolve())
    assert (out_dir / "summary.json").is_file() and (out_dir / "summary.md").is_file()
    assert_home_and_roots_untouched(proc)
    swing_root = run_dir / "results" / "swing"
    assert not (swing_root / "store").exists() and not (swing_root / "reports").exists()
    outcomes = backtest_records(run_dir, backtest_id, "outcome")

    again = _backtest(tmp_path, argv, run_dir=run_dir)
    repeat = _summary(again)
    assert repeat["backtest_id"] == backtest_id and repeat["cells"] == payload["cells"]
    assert len(backtest_records(run_dir, backtest_id)) == len(plans)
    assert backtest_records(run_dir, backtest_id, "outcome") == outcomes
    assert (_stats(again)["cells_run"], _stats(again)["cells_complete_before"]) == (0, 8)


def test_backtest_llm_library_mode_contract(tmp_path):
    """Break: drop the standard variant under ``--llm``, let a backtest cell run at the env's
    live level or without ``HISTORICAL``, or lose the per-run LLM request count -- an operator
    reads quant-only numbers as the LLM's, or a backtest cell prints an executable plan."""
    run_dir = tmp_path / "llm"
    argv = ["backtest", KR, "--start", "2026-09-16", "--end", "2026-09-17", "--llm"]
    spec = {**BT_DATA, "swing_llm": {"roles": ENTER_ROLES}}
    proc = _backtest(tmp_path, argv, run_dir=run_dir, swing_spec=spec)
    assert proc.captures["bootstrap_mode"] == "library"
    payload = _summary(proc)
    assert payload["llm"] is True
    assert payload["cells"] == {"quant_only": {"plans": 2, **ZERO_SKIPS},
                                "standard": {"plans": 2, **ZERO_SKIPS}}
    plans = backtest_records(run_dir, payload["backtest_id"])
    standard = [r["plan"] for r in plans if r["key"]["variant"] == "standard"]
    assert [p["trade_date"] for p in standard] == ["2026-09-16", "2026-09-17"]
    for plan in standard:
        assert (plan["action"], plan["decided_by"], plan["reason_codes"]) == (
            "NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED", "HISTORICAL"])
    assert _stats(proc)["llm"]["requests"] > 0
    assert_home_and_roots_untouched(proc)


def test_backtest_cell_timeout_contract(tmp_path):
    """Break: let a hung cell keep the run alive past its alarm, print the summary line after a
    timeout, or forget the ``CELL_TIMEOUT`` ledger line -- the run never ends, a partial grid
    reads as complete, or every resume runs the hung cell again."""
    run_dir = tmp_path / "timeout"
    argv = ["backtest", KR, "--start", "2026-09-16", "--end", "2026-09-17"]
    proc = _backtest(tmp_path, argv, run_dir=run_dir,
                     patches={"timeout_s": 1, "slow_execute_s": 0, "slow_cell_s": 3})
    assert (proc.rc, proc.stdout) == (1, ""), proc.stderr[-4000:]
    assert "SWING_TIMEOUT backtest exceeded 1s" in proc.stderr
    backtest_id = backtest_id_for(BacktestRequest((KR,), date(2026, 9, 16), date(2026, 9, 17)))
    ledger = read_cells(backtest_dir(run_dir, backtest_id) / "cells.jsonl")
    assert [(r["date"], r["ticker"], r["variant"], r["status"], r["detail"]) for r in ledger] == [
        ("2026-09-16", KR, "quant_only", "CELL_TIMEOUT", "exceeded 1s")]
    assert backtest_records(run_dir, backtest_id) == []

    resumed = _summary(_backtest(tmp_path, argv, run_dir=run_dir))
    assert resumed["backtest_id"] == backtest_id
    assert resumed["cells"] == {"quant_only": {"plans": 1, **ZERO_SKIPS, "CELL_TIMEOUT": 1}}
    plans = backtest_records(run_dir, backtest_id)
    assert [r["plan"]["plan_id"] for r in plans] == [KR_BT_QUANT_PLAN_IDS["2026-09-17"]]


def test_enter_spec_is_a_copy_and_manage_spec_takes_none():
    """Break (K26): alias ``ENTER_ROLES`` inside ``ENTER_SPEC`` or refuse ``kr_basic=None`` -- a
    scenario that edits the spec's roles edits every later scenario's script, and a caller that
    passes ``None`` for "no override" gets a TypeError."""
    assert ENTER_SPEC["swing_llm"]["roles"] is not ENTER_ROLES
    assert ENTER_SPEC["swing_llm"]["roles"] == ENTER_ROLES
    spec = manage_spec("2026-09-22", kr_basic=None)
    assert spec["swing_data"]["kr_basic"] == {"localTradedAt": "2026-09-22T20:00:00+09:00"}
