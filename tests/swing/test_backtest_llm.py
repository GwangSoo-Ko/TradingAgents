"""The ``--llm`` backtest path (spec §6.6; rulings R-39, R-41, R-45, R-51, R-52, R-66, R-74).

Every run is in process on the in-memory fakes through ``run_bt(..., llm=True)`` with the scripted
chat model of ``tests.swing._fake_llm``; the expected plan ids are the skeleton's ``--llm``
scenarios (``tests.swing._llm_states``).
"""

from __future__ import annotations

import dataclasses
import json
from datetime import date
from pathlib import Path

import pytest

from tests.swing._backtest_samples import ledger_lines, outcome_lines, plan_lines, run_bt
from tests.swing._fake_llm import ENTER_ROLES, PM_ENTER, SETUP_B1, install_fake_llm, roles_with
from tests.swing._llm_states import (
    KR_BT_PM_MISS_PLAN_IDS,
    KR_BT_PM_PASS_PLAN_IDS,
    KR_BT_QUANT_PLAN_IDS,
    KR_BT_SETUP_LLM_ERROR_PLAN_IDS,
    KR_BT_STANDARD_PLAN_IDS,
)
from tradingagents.swing import backtest, contract as C
from tradingagents.swing.backtest import BacktestHalted
from tradingagents.swing.graph import SwingRunResult
from tradingagents.swing.store import SwingStore

KR = "005930.KS"
COUNTS_ZERO = {"ALREADY_IN_SWING": 0, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}
PM_PASS = {**PM_ENTER, "decision": "NO_TRADE", "no_trade_reason": "regime",
           "thesis": "Regime too weak for a breakout."}


def _by_variant(result, variant: str) -> list[dict]:
    return [r for r in plan_lines(result) if r["key"]["variant"] == variant]


def _ids(records: list[dict]) -> list[str]:
    return [r["plan"]["plan_id"] for r in records]


def _outcome(result, plan_id: str) -> dict:
    (out,) = [o for o in outcome_lines(result) if o["plan_id"] == plan_id]
    return out["result"]


def _ledger(result) -> list[tuple[str, str, str, str]]:
    return [(r["date"], r["variant"], r["status"], r["detail"]) for r in ledger_lines(result)]


def _prompt_text(prompt: list[tuple[str, object]]) -> str:
    return "\n".join(content for _, content in prompt if isinstance(content, str))


def test_llm_cells_run_both_variants_date_major(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", llm=True)
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    plans = plan_lines(result)
    assert [(r["plan"]["trade_date"], r["key"]["variant"]) for r in plans] == [
        (d, v) for d in days for v in ("quant_only", "standard")]
    assert _ids(_by_variant(result, "quant_only")) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    standard = _by_variant(result, "standard")
    assert _ids(standard) == [KR_BT_STANDARD_PLAN_IDS[d] for d in days]
    for record in standard:
        plan = record["plan"]
        assert plan["action"] == "NO_TRADE" and plan["decided_by"] == "VALIDATOR"
        assert plan["reason_codes"] == ["ENTRY_DISABLED", "HISTORICAL"]
        assert plan["warnings"] == ["KR_STATUS_NOT_PIT", "SENTIMENT_NOT_PIT"]
        assert plan["shadow"]["pm_decision"] == "ENTER"
        assert record["eval_source"] == "SHADOW" and record["claims_key"] is True
        assert record["llm"] == {"requests": 7, "misses": []}
    assert _ledger(result) == [
        ("2026-09-18", "quant_only", "ALREADY_IN_SWING", KR_BT_QUANT_PLAN_IDS["2026-09-17"]),
        ("2026-09-18", "standard", "ALREADY_IN_SWING", KR_BT_STANDARD_PLAN_IDS["2026-09-17"]),
    ]
    target = _outcome(result, KR_BT_STANDARD_PLAN_IDS["2026-09-17"])
    assert (target["exit_class"], target["planned_r"]) == ("TARGET", 3.1339)
    assert len(book.constructions) == 2
    assert C.ROLE_SENTIMENT not in book.roles_called()
    assert result.cells == {"quant_only": {"plans": 4, **COUNTS_ZERO, "ALREADY_IN_SWING": 1},
                            "standard": {"plans": 4, **COUNTS_ZERO, "ALREADY_IN_SWING": 1}}
    assert result.stats["llm"] == {"requests": 28, "misses": 0}
    assert result.stats["cells_run"] == 8
    assert result.stats["cells_skipped"] == {**COUNTS_ZERO, "ALREADY_IN_SWING": 2}
    # a completed --llm run is re-run without building a client (no standard cell left)
    again = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", llm=True, run_id="c" * 32)
    assert (again.stats["cells_run"], len(book.constructions)) == (0, 2)


def test_the_pm_reads_the_run_store_track_record(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", llm=True)
    prompts = [_prompt_text(p) for p in book.prompts(C.ROLE_PM)]
    assert len(prompts) == 4
    assert "- This ticker, last 3: none" in prompts[0]
    second = prompts[1]
    assert ("SWING TRACK RECORD (code-computed from simulated plan outcomes settled by "
            "2026-09-15; small samples are noise):") in second
    assert "- BREAKOUT: n=1 settled (0 filled, 0 executed)" in second
    assert "- This ticker, last 3: 2026-09-14 BREAKOUT B1 NO_FILL +0.00R in 0 sessions" in second
    baseline = second[second.index("QUANT-ONLY BASELINE"):]
    assert "- BREAKOUT: n=1 settled (0 filled)" in baseline


def test_standard_cells_before_the_cutoff_are_refused(tmp_path, monkeypatch, capfd):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    capfd.readouterr()
    result = run_bt(tmp_path, [KR], "2026-06-29", "2026-07-01", llm=True)
    err = capfd.readouterr().err
    assert _ledger(result) == [
        ("2026-06-29", "standard", "CONTAMINATED_PRE_CUTOFF", "before 2026-07-01"),
        ("2026-06-30", "standard", "CONTAMINATED_PRE_CUTOFF", "before 2026-07-01"),
    ]
    days = ["2026-06-29", "2026-06-30", "2026-07-01"]
    assert _ids(_by_variant(result, "quant_only")) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    (standard,) = _by_variant(result, "standard")
    assert standard["plan"]["trade_date"] == "2026-07-01"
    assert standard["plan"]["action"] == "NO_TRADE"
    assert standard["plan"]["reason_codes"] == ["DATA_INSUFFICIENT"]
    assert standard["plan"]["decided_by"] == "PRE_GATE"
    assert standard["plan"]["plan_id"] == KR_BT_QUANT_PLAN_IDS["2026-07-01"]
    assert standard["llm"]["requests"] == 0
    assert len(book.constructions) == 2
    assert ("swing backtest: 2 standard cells before 2026-07-01 refused "
            "(CONTAMINATED_PRE_CUTOFF)\n") in err
    assert result.cells["standard"] == {"plans": 1, **COUNTS_ZERO, "CONTAMINATED_PRE_CUTOFF": 2}
    assert result.stats["cells_skipped"]["CONTAMINATED_PRE_CUTOFF"] == 2
    assert backtest.llm_cutoff() == date(2026, 7, 1)


def test_an_all_pre_cutoff_llm_grid_builds_no_client(tmp_path, monkeypatch, capfd):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    capfd.readouterr()
    result = run_bt(tmp_path, [KR], "2026-06-29", "2026-06-30", llm=True)
    assert book.constructions == [] and book.calls == []
    assert [s for _, _, s, _ in _ledger(result)] == ["CONTAMINATED_PRE_CUTOFF"] * 2
    assert _ids(plan_lines(result)) == [KR_BT_QUANT_PLAN_IDS[d]
                                        for d in ("2026-06-29", "2026-06-30")]
    assert "swing backtest: 2 standard cells" in capfd.readouterr().err
    resumed = run_bt(tmp_path, [KR], "2026-06-29", "2026-06-30", llm=True, run_id="c" * 32)
    assert resumed.stats["cells_run"] == 0 and len(ledger_lines(resumed)) == 2
    assert "swing backtest:" not in capfd.readouterr().err


def test_counterfactual_plans_never_block(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, roles_with({C.ROLE_PM: {"structured": PM_PASS}}))
    result = run_bt(tmp_path, [KR], "2026-09-17", "2026-09-21", llm=True)
    standard = _by_variant(result, "standard")
    days = ["2026-09-17", "2026-09-18", "2026-09-21"]
    assert _ids(standard) == [KR_BT_PM_PASS_PLAN_IDS[d] for d in days]
    for record in standard:
        assert record["plan"]["action"] == "NO_TRADE"
        assert record["plan"]["reason_codes"] == ["PM_REGIME"]
        assert record["plan"]["decided_by"] == "PM"
        assert record["eval_source"] == "COUNTERFACTUAL" and record["claims_key"] is True
    assert _ids(_by_variant(result, "quant_only")) == [KR_BT_QUANT_PLAN_IDS["2026-09-17"]]
    assert _ledger(result) == [
        (d, "quant_only", "ALREADY_IN_SWING", KR_BT_QUANT_PLAN_IDS["2026-09-17"])
        for d in ("2026-09-18", "2026-09-21")]
    first = _outcome(result, KR_BT_PM_PASS_PLAN_IDS["2026-09-17"])
    second = _outcome(result, KR_BT_PM_PASS_PLAN_IDS["2026-09-18"])
    assert (first["exit_class"], first["planned_r"]) == ("TARGET", 3.1339)
    assert (second["exit_class"], second["planned_r"]) == ("TARGET", 3.0909)


def test_llm_error_breaker_stops_after_three_cells_and_resume_continues(
    tmp_path, monkeypatch, capfd
):
    install_fake_llm(monkeypatch, roles_with({C.ROLE_SETUP: {"structured": "raise"}}))
    capfd.readouterr()
    with pytest.raises(BacktestHalted, match="LLM_ERROR circuit open after 3 cells"):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-17", llm=True)
    err = capfd.readouterr().err
    assert "[swing error] backtest: LLM_ERROR circuit open after 3 cells\n" in err
    run_dir = next((tmp_path / "results" / "swing" / "backtest").iterdir())
    assert not (run_dir / "summary.json").exists()
    records = [r for r in SwingStore(run_dir / "store.jsonl").iter_records()
               if r["type"] == "plan"]
    days = ["2026-09-14", "2026-09-15", "2026-09-16"]
    assert [(r["plan"]["trade_date"], r["key"]["variant"]) for r in records] == [
        (d, v) for d in days for v in ("quant_only", "standard")]
    standard = [r for r in records if r["key"]["variant"] == "standard"]
    assert _ids(standard) == [KR_BT_SETUP_LLM_ERROR_PLAN_IDS[d] for d in days]
    for record in standard:
        assert record["plan"]["action"] == "REVIEW"
        assert record["plan"]["reason_codes"] == ["SETUP_ANALYST_MISS"]
        assert record["plan"]["decided_by"] == "SETUP_ANALYST"
        assert record["plan"]["degraded"] is True
        assert record["llm"]["misses"] == [{"role": "swing_setup_analyst",
                                            "miss_code": "LLM_ERROR"}]

    resumed = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-17", llm=True, run_id="c" * 32)
    assert resumed.run_dir == run_dir
    assert resumed.stats["cells_complete_before"] == 6 and resumed.stats["cells_run"] == 2
    fresh = [r for r in plan_lines(resumed) if r["run_id"] == "c" * 32]
    assert [(r["plan"]["trade_date"], r["key"]["variant"]) for r in fresh] == [
        ("2026-09-17", "quant_only"), ("2026-09-17", "standard")]
    assert fresh[0]["plan"]["plan_id"] == KR_BT_QUANT_PLAN_IDS["2026-09-17"]
    assert fresh[1]["plan"]["plan_id"] == KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-17"]
    assert resumed.stats["llm"] == {"requests": 1, "misses": 1}
    # final review F3: the outage's REVIEW cells are no selection -- each leaves the paired
    # block, so the four quant shadows beside them are neither taken nor declined
    summary = json.loads(resumed.summary_path.read_text(encoding="utf-8"))
    paired = summary["paired"]
    assert (paired["cells"], paired["llm_took"]["n"], paired["llm_declined"]["n"]) == (0, 0, 0)
    assert summary["variants"]["quant_only"]["evaluated"]["n"] == 4
    assert summary["variants"]["standard"]["review_by_reason"] == {"SETUP_ANALYST_MISS": 4}


def test_a_pm_no_tool_call_review_is_not_an_llm_error(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, roles_with({C.ROLE_PM: {"structured": "fail"}}))
    result = run_bt(tmp_path, [KR], "2026-09-17", "2026-09-18", llm=True)
    standard = _by_variant(result, "standard")
    assert _ids(standard) == [KR_BT_PM_MISS_PLAN_IDS[d] for d in ("2026-09-17", "2026-09-18")]
    for record in standard:
        assert record["plan"]["action"] == "REVIEW"
        assert record["plan"]["reason_codes"] == ["PM_MISS"]
        assert record["plan"]["decided_by"] == "PM"
        assert record["llm"]["misses"] == [{"role": "swing_portfolio_manager",
                                            "miss_code": "NO_TOOL_CALL", "detail": {
                                                "schema_calls": 0, "stop_reason": None,
                                                "output_tokens": 5,
                                                "reask": {"kind": "no_call"}}}]
    assert _ledger(result) == [
        ("2026-09-18", "quant_only", "ALREADY_IN_SWING", KR_BT_QUANT_PLAN_IDS["2026-09-17"])]


def _result(*, action: str, misses: list[dict], replayed: bool = False) -> SwingRunResult:
    return SwingRunResult(
        mode=C.MODE_ENTRY, ticker=KR, trade_date="2026-09-17", signal_date="2026-09-17",
        outcome=action, payload={"action": action, "reason_codes": []},
        report_path=Path("/r"), state_log_path=None, replayed=replayed,
        stats={"llm": {"requests": 1, "misses": misses}},
    )


def test_the_breaker_counts_consecutive_llm_errors_only(tmp_path, monkeypatch):
    error = [{"role": C.ROLE_SETUP, "miss_code": "LLM_ERROR"}]
    assert backtest.llm_error_cell(_result(action="REVIEW", misses=error)) is True
    assert backtest.llm_error_cell(_result(action="REVIEW", misses=[
        {"role": C.ROLE_PM, "miss_code": "NO_TOOL_CALL"}])) is False
    assert backtest.llm_error_cell(_result(action="NO_TRADE", misses=error)) is False
    assert backtest.llm_error_cell(_result(action="REVIEW", misses=error, replayed=True)) is False
    no_llm = dataclasses.replace(_result(action="REVIEW", misses=error), stats={})
    assert backtest.llm_error_cell(no_llm) is False

    install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_SETUP: {"structured": ["raise", "raise", SETUP_B1]}}))
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-17", llm=True)
    assert _ids(_by_variant(result, "standard")) == [
        KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-14"], KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-15"],
        KR_BT_STANDARD_PLAN_IDS["2026-09-16"], KR_BT_STANDARD_PLAN_IDS["2026-09-17"]]


def test_a_decided_standard_cell_resets_the_breaker(tmp_path, monkeypatch, capfd):
    """Final review M6: spec §6.6 -- a standard cell with any other result resets the count to
    0. [raise, raise, SETUP_B1, raise] (the last repeating) over five dates is four LLM_ERROR
    cells but never three in a row, so the run completes; a cumulative counter stops it at
    2026-09-17."""
    install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_SETUP: {"structured": ["raise", "raise", SETUP_B1, "raise"]}}))
    capfd.readouterr()
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", llm=True)
    assert "circuit open" not in capfd.readouterr().err
    standard = _by_variant(result, "standard")
    assert [(r["plan"]["trade_date"], r["plan"]["action"], r["plan"]["reason_codes"])
            for r in standard] == [
        ("2026-09-14", "REVIEW", ["SETUP_ANALYST_MISS"]),
        ("2026-09-15", "REVIEW", ["SETUP_ANALYST_MISS"]),
        ("2026-09-16", "NO_TRADE", ["ENTRY_DISABLED", "HISTORICAL"]),
        ("2026-09-17", "REVIEW", ["SETUP_ANALYST_MISS"]),
        ("2026-09-18", "REVIEW", ["SETUP_ANALYST_MISS"]),
    ]
    assert _ids(standard)[:4] == [
        KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-14"], KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-15"],
        KR_BT_STANDARD_PLAN_IDS["2026-09-16"], KR_BT_SETUP_LLM_ERROR_PLAN_IDS["2026-09-17"]]
    errors = [r for r in standard if r["llm"]["misses"] == [
        {"role": "swing_setup_analyst", "miss_code": "LLM_ERROR"}]]
    assert len(errors) == 4
    assert result.cells["standard"]["plans"] == 5
    assert (result.run_dir / "summary.json").is_file()


def test_a_client_that_cannot_be_built_fails_before_any_cell(tmp_path, monkeypatch, capfd):
    install_fake_llm(monkeypatch, ENTER_ROLES)

    def no_client(*args, **kwargs):
        raise RuntimeError("no ADC")

    monkeypatch.setattr("tradingagents.graph.trading_graph.create_llm_client", no_client)
    capfd.readouterr()
    with pytest.raises(RuntimeError, match="no ADC"):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-15", llm=True)
    assert "[swing error] backtest: - - RuntimeError\n" in capfd.readouterr().err
    run_dir = next((tmp_path / "results" / "swing" / "backtest").iterdir())
    assert not (run_dir / "store.jsonl").exists()
    assert (run_dir / "cells.jsonl").read_text(encoding="utf-8") == ""
