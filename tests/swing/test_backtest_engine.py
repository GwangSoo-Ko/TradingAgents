"""The quant-only backtest engine (spec §6.6; rulings R-35 … R-44, R-56, R-64 … R-75).

Every run is in process on the in-memory fakes (``offline_fetchers``) through ``run_bt``; the
expected plan ids, outcomes and grids are the skeleton's "Backtest engine scenarios".
"""

from __future__ import annotations

import ast
import copy
import fcntl
import hashlib
import json
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from tests.alphapulse_contract import _deploy_helpers as dh
from tests.swing._backtest_samples import (
    BT_CLOCK,
    BT_RUN_ID,
    StubSources,
    bt_cfg,
    ledger_lines,
    outcome_lines,
    plan_lines,
    run_bt,
)
from tests.swing._eval_samples import KR_TARGET_GOLDEN
from tests.swing._fakes import bars_from, offline_fetchers
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS, US_BT_QUANT_PLAN_IDS
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tests.swing.test_isolation_p1 import data_import_offenders
from tradingagents.dataflows import config as config_module
from tradingagents.dataflows.config import get_config
from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.default_config import news_region_for_ticker
from tradingagents.swing import backtest, contract as C, rules
from tradingagents.swing.backtest import (
    BacktestLocked,
    BacktestRequest,
    CellRef,
    append_cell_line,
    backtest_id_for,
    build_grid,
    calendar_days,
    cell_record,
    identity,
    read_cells,
    run_dir_for,
)
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.store import SwingStore

REPO_ROOT = Path(__file__).resolve().parents[2]
SWING_DIR = REPO_ROOT / "tradingagents" / "swing"
KR = "005930.KS"
US = "ACME"
KR_REQ = BacktestRequest((KR,), date(2026, 9, 14), date(2026, 9, 18))
QUANT_CODES_KR = ["QUANT_ONLY", "ENTRY_DISABLED", "HISTORICAL"]
QUANT_CODES_US = ["QUANT_ONLY", "ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "HISTORICAL"]
CONSTANTS = {
    "BACKTEST_DART_MEMO_MAX_PAGES": 20,
    "BACKTEST_LLM_ERROR_BREAKER": 3,
    "BACKTEST_RANDOM_DRAWS_PER_PLAN": 3,
    "BACKTEST_RANDOM_SEED": 20261006,
    "BACKTEST_SMALL_SAMPLE_FILLS": 30,
    "HISTORICAL_NOTICE_MAX_PAGES": 10,
    "KR_BARS_CHART_STABLE_ROWS": 5,
    "KR_BARS_SCALED_RATIO_TOL": 0.0005,
    "KR_DAILY_LIST_MAX_PAGES": 8,
    "SAME_LEVEL_LOOKBACK_SESSIONS": 20,
    "SAME_LEVEL_TRIGGER_ATR": 0.25,
    "SETTLE_EXPIRY_GRACE_WEEKDAYS": 10,
    "SETTLE_KR_DAILY_BREAKER": 2,
}


def _ids(records: list[dict]) -> list[str]:
    return [r["plan"]["plan_id"] for r in records]


def _outcome(result, plan_id: str) -> dict:
    (out,) = [o for o in outcome_lines(result) if o["plan_id"] == plan_id]
    return out


def _drop(frame: pd.DataFrame, day: str) -> pd.DataFrame:
    return frame.drop(pd.Timestamp(day))


# --- identity, constants, vocabulary ------------------------------------------------------------


def test_backtest_id_hashes_the_identity(monkeypatch):
    assert identity(KR_REQ) == {
        "tickers": [KR], "start": "2026-09-14", "end": "2026-09-18", "llm": False,
        "rules_hash": "0dca08ac3a8a", "code_version": C.CODE_VERSION, "constants": CONSTANTS,
    }
    bid = backtest_id_for(KR_REQ)
    digest = hashlib.sha256(C.canonical_json(identity(KR_REQ)).encode("ascii")).hexdigest()
    assert bid == "bt-" + digest[:16]
    assert C.BACKTEST_ID_RE.fullmatch(bid)
    assert backtest_id_for(BacktestRequest((KR,), KR_REQ.start, KR_REQ.end, llm=True)) != bid
    assert backtest_id_for(BacktestRequest((KR, US), KR_REQ.start, KR_REQ.end)) != bid
    monkeypatch.setattr(rules, "BACKTEST_RANDOM_SEED", 1)
    assert identity(KR_REQ)["constants"]["BACKTEST_RANDOM_SEED"] == 1
    assert backtest_id_for(KR_REQ) != bid
    for bad in ((US, KR), (KR, KR), ()):
        with pytest.raises(ValueError):
            BacktestRequest(bad, KR_REQ.start, KR_REQ.end)
    with pytest.raises(ValueError):
        BacktestRequest([KR], KR_REQ.start, KR_REQ.end)
    with pytest.raises(ValueError):
        BacktestRequest((KR,), date(2026, 9, 18), date(2026, 9, 14))
    assert run_dir_for(Path("/r"), bid) == Path("/r") / "backtest" / bid
    with pytest.raises(ValueError):
        run_dir_for(Path("/r"), "bt-../x")


def test_backtest_constants_are_outside_swing_rules():
    assert rules.backtest_constants() == CONSTANTS
    assert list(rules.backtest_constants()) == sorted(CONSTANTS)
    keys = set(rules.rules_as_dict())
    assert not {name.lower() for name in CONSTANTS} & keys
    assert rules.rules_hash() == "0dca08ac3a8a"
    assert len(rules.rules_as_dict()) == 104


def test_backtest_vocabulary_lives_in_the_contract():
    assert C.MODE_BACKTEST == "backtest" and C.MODE_BACKTEST not in C.MODES
    assert C.BACKTEST_CELL_STATUSES == ("ALREADY_IN_SWING", "CONTAMINATED_PRE_CUTOFF",
                                        "CELL_TIMEOUT")
    assert C.BACKTEST_CELL_COUNTS == ("plans", "ALREADY_IN_SWING", "CONTAMINATED_PRE_CUTOFF",
                                      "CELL_TIMEOUT")
    assert C.LEDGER_RECORD_TYPES == ("cell",) and "cell" not in C.RECORD_TYPES
    assert {"backtest", "bt-", "plans", "cell", "CONTAMINATED_PRE_CUTOFF",
            "CELL_TIMEOUT"} <= C.all_vocabulary()
    assert len(C.REASON_CODES) == 94 and len(C.WARNING_CODES) == 29
    assert C.BACKTEST_ID_RE.fullmatch("bt-" + "0" * 16)
    assert not C.BACKTEST_ID_RE.fullmatch("bt-" + "0" * 15)
    assert not C.BACKTEST_ID_RE.fullmatch("bt-" + "0" * 16 + "\n")


# --- the grid -----------------------------------------------------------------------------------


def test_calendar_days_and_grids():
    assert calendar_days(date(2026, 9, 12), date(2026, 9, 14)) == [
        date(2026, 9, 12), date(2026, 9, 13), date(2026, 9, 14)]
    assert calendar_days(date(2026, 9, 12), date(2026, 9, 12)) == [date(2026, 9, 12)]
    assert calendar_days(date(2026, 9, 14), date(2026, 9, 12)) == []

    kr_gap = offline_fetchers(bars=bars_from({
        KR: _drop(kr_breakout_frame(with_future=True), "2026-09-16"),
        "^KS11": _drop(kr_index_frame(with_future=True), "2026-09-16"),
    }))
    assert build_grid([KR], date(2026, 9, 12), date(2026, 9, 18), kr_gap) == {
        KR: [date(2026, 9, 14), date(2026, 9, 15), date(2026, 9, 17), date(2026, 9, 18)]}
    us_gap = offline_fetchers(bars=bars_from({
        US: _drop(us_breakout_frame(partial_today=True), "2026-09-07"),
        "SPY": _drop(us_index_frame(partial_today=True), "2026-09-07"),
    }))
    assert build_grid([US], date(2026, 9, 3), date(2026, 9, 10), us_gap) == {
        US: [date(2026, 9, 3), date(2026, 9, 4), date(2026, 9, 7), date(2026, 9, 9),
             date(2026, 9, 10)]}
    assert build_grid([US], date(2026, 9, 12), date(2026, 9, 13), offline_fetchers()) == {US: []}
    week = [date(2026, 9, d) for d in (14, 15, 16, 17, 18)]
    assert build_grid([US, KR], week[0], week[-1], offline_fetchers()) == {KR: week, US: week}
    assert backtest.grid_dates({KR: week[:2], US: week[1:3]}) == week[:3]


# --- runs on the fakes --------------------------------------------------------------------------


def test_kr_week_runs_settles_and_skips(tmp_path):
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    plans = plan_lines(result)
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    assert _ids(plans) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    for record, day in zip(plans, days, strict=True):
        plan = record["plan"]
        assert record["key"]["variant"] == "quant_only" and record["key"]["mode"] == "entry"
        assert record["claims_key"] is True and record["eval_source"] == "SHADOW"
        assert (plan["trade_date"], plan["signal_date"]) == (day, day)
        assert plan["action"] == "NO_TRADE" and plan["decided_by"] == "QUANT_ONLY"
        assert plan["reason_codes"] == QUANT_CODES_KR
        assert plan["warnings"] == ["KR_STATUS_NOT_PIT"]
        assert plan["bracket_id"] == "B1" and record["run_id"] == BT_RUN_ID
    assert [{k: r[k] for k in ("date", "ticker", "variant", "status", "detail")}
            for r in ledger_lines(result)] == [
        {"date": "2026-09-18", "ticker": KR, "variant": "quant_only", "status": "ALREADY_IN_SWING",
         "detail": KR_BT_QUANT_PLAN_IDS["2026-09-17"]}]
    for day, exit_day in zip(days[:3], days[1:], strict=True):
        out = _outcome(result, KR_BT_QUANT_PLAN_IDS[day])
        assert out["result"]["exit_class"] == "NO_FILL"
        assert out["result"]["exit_date"] == exit_day
        assert out["result"]["planned_r"] == 0.0 and out["result"]["sessions_held"] == 0
        assert out["as_of"] == f"{exit_day}T21:30:00+09:00"
    target = _outcome(result, KR_BT_QUANT_PLAN_IDS["2026-09-17"])
    assert target["result"] == KR_TARGET_GOLDEN
    assert (target["result"]["fill_date"], target["result"]["fill_price"]) == ("2026-09-18", 72500)
    assert (target["result"]["exit_date"], target["result"]["exit_price"]) == ("2026-09-23", 80300)
    assert target["as_of"] == BT_CLOCK and target["settle_run_id"] == BT_RUN_ID
    assert [o["plan_id"] for o in outcome_lines(result)] == _ids(plans)
    assert result.cells == {"quant_only": {"plans": 4, "ALREADY_IN_SWING": 1,
                                           "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}}
    assert result.as_of.isoformat() == BT_CLOCK
    assert result.backtest_id == backtest_id_for(KR_REQ)
    assert result.summary_path == result.run_dir / "summary.json"
    assert result.stats == {
        "cells_run": 4,
        "cells_skipped": {"ALREADY_IN_SWING": 1, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0},
        "cells_complete_before": 0,
        "llm": {"requests": 0, "misses": 0},
        "requests": {},
    }


def test_kr_month_runs(tmp_path):
    result = run_bt(tmp_path, [KR], "2026-09-01", "2026-09-25")
    plans = plan_lines(result)
    days = [r["plan"]["trade_date"] for r in plans]
    assert days == ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-07",
                    "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11", "2026-09-14",
                    "2026-09-15", "2026-09-16", "2026-09-17", "2026-09-23", "2026-09-24",
                    "2026-09-25"]
    assert _ids(plans) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    assert [(r["date"], r["status"], r["detail"]) for r in ledger_lines(result)] == [
        (d, "ALREADY_IN_SWING", KR_BT_QUANT_PLAN_IDS["2026-09-17"])
        for d in ("2026-09-18", "2026-09-21", "2026-09-22")]
    assert _outcome(result, KR_BT_QUANT_PLAN_IDS["2026-09-17"])["as_of"] == (
        "2026-09-23T21:30:00+09:00")
    for record in plans[-3:]:
        assert record["plan"]["action"] == "NO_TRADE"
        assert record["plan"]["reason_codes"] == ["NO_SETUP"]
        assert record["plan"]["decided_by"] == "PRE_GATE"
        assert record["claims_key"] is True and record["bracket_for_eval"] is None
    outcomes = outcome_lines(result)
    assert len(outcomes) == 13
    assert sorted(o["result"]["exit_class"] for o in outcomes) == ["NO_FILL"] * 12 + ["TARGET"]
    assert result.cells["quant_only"]["plans"] == 16
    assert result.cells["quant_only"]["ALREADY_IN_SWING"] == 3


def test_us_week_runs(tmp_path):
    result = run_bt(tmp_path, [US], "2026-09-14", "2026-09-18")
    plans = plan_lines(result)
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17", "2026-09-18"]
    assert _ids(plans) == [US_BT_QUANT_PLAN_IDS[d] for d in days]
    assert [r["plan"]["signal_date"] for r in plans] == [
        "2026-09-11", "2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    for record in plans:
        assert record["plan"]["reason_codes"] == QUANT_CODES_US
        assert record["plan"]["warnings"] == []
    outcomes = outcome_lines(result)
    assert [o["plan_id"] for o in outcomes] == _ids(plans)[:4]
    assert [o["result"]["exit_class"] for o in outcomes] == ["NO_FILL"] * 4
    assert [o["as_of"] for o in outcomes] == [f"{d}T21:30:00+09:00" for d in days[1:]]
    assert ledger_lines(result) == []


def test_mixed_tickers_run_date_major(tmp_path):
    result = run_bt(tmp_path, [US, KR], "2026-09-14", "2026-09-17",
                    clock_iso="2026-09-17T23:00:00+09:00")
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    expected = []
    for day in days:
        expected += [(KR, KR_BT_QUANT_PLAN_IDS[day]), (US, US_BT_QUANT_PLAN_IDS[day])]
    plans = plan_lines(result)
    assert [(r["key"]["ticker"], r["plan"]["plan_id"]) for r in plans] == expected
    settled = {o["plan_id"] for o in outcome_lines(result)}
    assert settled == {pid for _, pid in expected[:6]}
    assert result.as_of.isoformat() == "2026-09-17T23:00:00+09:00"


def test_data_unavailable_and_insufficient_cells(tmp_path):
    d_run = run_bt(tmp_path / "d", [KR], "2026-08-06", "2026-08-14")
    plans = plan_lines(d_run)
    days = ["2026-08-06", "2026-08-07", "2026-08-10", "2026-08-11", "2026-08-12",
            "2026-08-13", "2026-08-14"]
    assert _ids(plans) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    for record in plans[:2]:
        assert record["plan"]["reason_codes"] == ["DATA_UNAVAILABLE"]
        assert record["plan"]["degraded"] is True and record["claims_key"] is False
    for record in plans[2:]:
        assert record["plan"]["reason_codes"] == QUANT_CODES_KR
    assert [o["plan_id"] for o in outcome_lines(d_run)] == _ids(plans)[2:]
    assert {o["result"]["exit_class"] for o in outcome_lines(d_run)} == {"NO_FILL"}
    assert outcome_lines(d_run)[-1]["as_of"] == BT_CLOCK

    e_run = run_bt(tmp_path / "e", [KR], "2026-06-29", "2026-07-10")
    plans = plan_lines(e_run)
    days = ["2026-06-29", "2026-06-30", "2026-07-01", "2026-07-02", "2026-07-03",
            "2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09", "2026-07-10"]
    assert _ids(plans) == [KR_BT_QUANT_PLAN_IDS[d] for d in days]
    for record in plans:
        assert record["plan"]["reason_codes"] == ["DATA_INSUFFICIENT"]
        assert record["claims_key"] is True and record["bracket_for_eval"] is None
    assert outcome_lines(e_run) == []


# --- resume, files, lock, arm -------------------------------------------------------------------


def _strip_plan(record: dict) -> dict:
    out = {k: v for k, v in record.items() if k not in ("run_id", "created_at", "report_path")}
    out["plan"] = {k: v for k, v in record["plan"].items() if k != "run_id"}
    return out


def _strip_outcome(record: dict) -> dict:
    return {k: v for k, v in record.items() if k != "settle_run_id"}


def test_an_interrupted_run_resumes_to_the_same_store(tmp_path, capfd, monkeypatch):
    a_run = run_bt(tmp_path / "a", [KR], "2026-09-14", "2026-09-18")
    original = SwingTradingGraph.run_entry

    def boom(self, ticker, trade_date, **kwargs):
        if trade_date == "2026-09-16":
            raise RuntimeError("boom")
        return original(self, ticker, trade_date, **kwargs)

    monkeypatch.setattr(SwingTradingGraph, "run_entry", boom)
    capfd.readouterr()
    with pytest.raises(RuntimeError, match="boom"):
        run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18")
    err = capfd.readouterr().err
    assert "[swing error] backtest: 005930.KS 2026-09-16 RuntimeError\n" in err
    b_cfg = bt_cfg(tmp_path / "b")
    b_dir = run_dir_for(Path(b_cfg["swing_root"]), backtest_id_for(KR_REQ))
    assert read_cells(b_dir / backtest.CELLS_FILENAME) == []
    monkeypatch.setattr(SwingTradingGraph, "run_entry", original)

    b_run = run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18", run_id="c" * 32)
    assert b_run.run_dir == b_dir and b_run.stats["cells_complete_before"] == 2
    assert b_run.stats["cells_run"] == 2
    assert [_strip_plan(r) for r in plan_lines(b_run)] == [
        _strip_plan(r) for r in plan_lines(a_run)]
    assert [_strip_outcome(r) for r in outcome_lines(b_run)] == [
        _strip_outcome(r) for r in outcome_lines(a_run)]
    assert _ids(plan_lines(b_run)) == _ids(plan_lines(a_run))
    assert [r["run_id"] for r in plan_lines(b_run)] == [BT_RUN_ID] * 2 + ["c" * 32] * 2
    assert b_run.cells == a_run.cells

    sizes = (len(plan_lines(b_run)), len(outcome_lines(b_run)), len(ledger_lines(b_run)))
    c_sources = StubSources(offline_fetchers())
    c_run = run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18", run_id="d" * 32,
                   sources=c_sources)
    assert (len(plan_lines(c_run)), len(outcome_lines(c_run)), len(ledger_lines(c_run))) == sizes
    assert c_run.stats["cells_run"] == 0 and c_run.stats["cells_complete_before"] == 5
    assert c_run.stats["cells_skipped"]["ALREADY_IN_SWING"] == 0
    # a completed run only settles: no DART prefetch for a ticker with no cell left (cov-6)
    assert (c_sources.prefetched, c_sources.retries) == ([], 5)


def test_a_grid_that_gained_an_earlier_date_stops_the_run(tmp_path, capfd):
    """Ruling R-44: a later invocation whose grid gained a date (an index session the bars
    lacked on the first run) before what the run directory already holds would decide that
    cell against outcomes from its future; it stops before any work."""
    gap = offline_fetchers(bars=bars_from({
        KR: _drop(kr_breakout_frame(with_future=True), "2026-09-16"),
        "^KS11": _drop(kr_index_frame(with_future=True), "2026-09-16"),
    }))
    first = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", fetchers=gap)
    assert "2026-09-16" not in {r["plan"]["trade_date"] for r in plan_lines(first)}
    files = [first.run_dir / "store.jsonl", first.run_dir / "cells.jsonl"]
    before = [path.read_bytes() for path in files]
    sources = StubSources(offline_fetchers())
    capfd.readouterr()
    with pytest.raises(backtest.BacktestStopped, match="after 2026-09-16"):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", run_id="c" * 32, sources=sources)
    assert capfd.readouterr().err == (
        f"[swing error] backtest: run {backtest_id_for(KR_REQ)} already holds results after "
        "2026-09-16 (the grid changed); delete it to start afresh\n")
    assert [path.read_bytes() for path in files] == before
    assert (sources.prefetched, sources.retries) == ([], 0)
    records = [{"type": "outcome", "as_of": BT_CLOCK}, {"type": "outcome", "as_of": "x"}]
    assert backtest.run_horizon(records, []) == datetime.fromisoformat(BT_CLOCK)
    assert backtest.run_horizon([], []) is None


def test_an_interrupted_run_that_gained_an_earlier_date_stops(tmp_path, capfd, monkeypatch):
    """Final review F6: the guard compares the EARLIEST undecided cell with the horizon. Run 1
    lacks 2026-09-16 and stops in the 09-17 cell, after the 09-17 settle wrote an outcome as of
    09-17 21:30; run 2 sees the back-filled bar, so 09-16 sits before later undone dates
    (09-17 … 09-22) that are themselves at or after the horizon."""
    gap = offline_fetchers(bars=bars_from({
        KR: _drop(kr_breakout_frame(with_future=True), "2026-09-16"),
        "^KS11": _drop(kr_index_frame(with_future=True), "2026-09-16"),
    }))
    original = SwingTradingGraph.run_entry

    def boom(self, ticker, trade_date, **kwargs):
        if trade_date == "2026-09-17":
            raise RuntimeError("boom")
        return original(self, ticker, trade_date, **kwargs)

    monkeypatch.setattr(SwingTradingGraph, "run_entry", boom)
    with pytest.raises(RuntimeError, match="boom"):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-22", fetchers=gap)
    monkeypatch.setattr(SwingTradingGraph, "run_entry", original)
    request = BacktestRequest((KR,), date(2026, 9, 14), date(2026, 9, 22))
    run_dir = run_dir_for(Path(bt_cfg(tmp_path)["swing_root"]), backtest_id_for(request))
    records = list(SwingStore(run_dir / "store.jsonl").iter_records())
    assert [r["plan"]["trade_date"] for r in records if r["type"] == "plan"] == [
        "2026-09-14", "2026-09-15"]
    horizon = backtest.run_horizon(records, read_cells(run_dir / "cells.jsonl"))
    assert horizon == datetime(2026, 9, 17, 21, 30, tzinfo=KST)  # the 09-17 settle's outcome
    files = [run_dir / "store.jsonl", run_dir / "cells.jsonl", run_dir / "manifest.json"]
    before = [path.read_bytes() for path in files]
    sources = StubSources(offline_fetchers())
    capfd.readouterr()
    with pytest.raises(backtest.BacktestStopped, match="after 2026-09-16"):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-22", run_id="c" * 32, sources=sources)
    assert capfd.readouterr().err == (
        f"[swing error] backtest: run {backtest_id_for(request)} already holds results after "
        "2026-09-16 (the grid changed); delete it to start afresh\n")
    assert [path.read_bytes() for path in files] == before
    assert (sources.prefetched, sources.retries) == ([], 0)
    assert not (run_dir / "summary.json").exists()


def test_each_cell_runs_in_its_tickers_news_region(tmp_path, monkeypatch):
    """Ruling R-40: every cell runs inside a ``run_config`` holding its own ticker's
    ``news_region``, so a KR + US run never gives a US cell the KR region."""
    seen = []
    original = SwingTradingGraph.run_entry

    def spy(self, ticker, trade_date, **kwargs):
        seen.append((ticker, get_config().get("news_region")))
        return original(self, ticker, trade_date, **kwargs)

    monkeypatch.setattr(SwingTradingGraph, "run_entry", spy)
    run_bt(tmp_path, [US, KR], "2026-09-14", "2026-09-15",
           clock_iso="2026-09-17T23:00:00+09:00")
    regions = {KR: news_region_for_ticker(KR), US: news_region_for_ticker(US)}
    assert regions[KR] != regions[US]
    assert seen == [(KR, regions[KR]), (US, regions[US])] * 2


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def test_run_files_stay_in_the_run_directory(tmp_path):
    config_before = copy.deepcopy(config_module._config)
    before = _files(tmp_path)
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    bid = backtest_id_for(KR_REQ)
    run_dir = tmp_path / "results" / "swing" / "backtest" / bid
    assert result.run_dir == run_dir
    new = _files(tmp_path) - before
    assert new and all(p.is_relative_to(run_dir) for p in new)
    top = {p.name for p in run_dir.iterdir()}
    assert top == {"store.jsonl", "store.jsonl.lock", "cells.jsonl", "manifest.json", ".lock",
                   "reports", "state_logs", "summary.json", "summary.md",
                   "random_baseline.jsonl"}
    days = ["2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"]
    assert sorted(p.name for p in (run_dir / "reports").iterdir()) == [
        f"{KR}_{d}_quant_only" for d in days]
    for d in days:
        assert (run_dir / "reports" / f"{KR}_{d}_quant_only" / "complete_report.md").is_file()
    assert [p.name for p in (run_dir / "state_logs").iterdir()] == [KR]
    assert len(list((run_dir / "state_logs" / KR).iterdir())) == 4
    assert [Path(r["report_path"]).parent.name for r in plan_lines(result)] == [
        f"{KR}_{d}_quant_only" for d in days]
    manifest = (run_dir / "manifest.json").read_text(encoding="utf-8")
    assert json.loads(manifest) == {**identity(KR_REQ), "backtest_id": bid}
    assert manifest == json.dumps({**identity(KR_REQ), "backtest_id": bid}, sort_keys=True,
                                  indent=2, ensure_ascii=False) + "\n"
    assert config_module._run_config.get() is None
    assert config_module._config == config_before
    assert not (tmp_path / "results" / "swing" / "store").exists()
    assert not (tmp_path / "results" / "swing" / "reports").exists()


def test_a_held_run_lock_stops_a_second_process(tmp_path, capfd):
    bid = backtest_id_for(KR_REQ)
    run_dir = run_dir_for(Path(bt_cfg(tmp_path)["swing_root"]), bid)
    run_dir.mkdir(parents=True)
    with open(run_dir / ".lock", "a+", encoding="utf-8") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        capfd.readouterr()
        with pytest.raises(BacktestLocked):
            run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
        err = capfd.readouterr().err
    assert err == f"[swing error] backtest: run {bid} is in progress (lock held)\n"
    assert not (run_dir / "store.jsonl").exists()
    assert not (run_dir / "manifest.json").exists()
    assert issubclass(BacktestLocked, backtest.BacktestStopped)
    assert issubclass(backtest.BacktestHalted, backtest.BacktestStopped)
    assert issubclass(backtest.BacktestStopped, RuntimeError)


def test_arm_precedes_the_grid_every_settle_and_every_cell(tmp_path):
    calls: list = []
    sources = StubSources(offline_fetchers())
    run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", sources=sources,
           arm=lambda mode, cell: calls.append((mode, cell)))
    cell = [CellRef(date(2026, 9, d), KR, "quant_only") for d in (14, 15, 16, 17)]
    assert calls == [
        ("entry", None), ("entry", None),
        ("settle", None), ("entry", cell[0]),
        ("settle", None), ("entry", cell[1]),
        ("settle", None), ("entry", cell[2]),
        ("settle", None), ("entry", cell[3]),
        ("settle", None),  # 2026-09-18: every cell done or blocked
        ("settle", None), ("settle", None), ("settle", None),  # final settle, baseline, summary
    ]
    assert sources.prefetched == [(KR, date(2026, 9, 14), date(2026, 9, 18))]
    assert sources.retries == 5
    us_sources = StubSources(offline_fetchers())
    run_bt(tmp_path / "us", [US], "2026-09-14", "2026-09-15", sources=us_sources)
    assert us_sources.prefetched == [] and us_sources.retries == 2


def test_trace_writes_one_line_per_cell_and_skip(tmp_path, capfd):
    capfd.readouterr()
    run_bt(tmp_path, [KR], "2026-09-17", "2026-09-18", trace=1)
    lines = [ln for ln in capfd.readouterr().err.splitlines() if " backtest " in ln]
    assert lines == [
        "[swing 09:00:00] backtest 2026-09-17 005930.KS quant_only NO_TRADE "
        "QUANT_ONLY,ENTRY_DISABLED,HISTORICAL",
        "[swing 09:00:00] backtest 2026-09-18 005930.KS quant_only ALREADY_IN_SWING "
        f"{KR_BT_QUANT_PLAN_IDS['2026-09-17']}",
    ]


# --- the ledger ---------------------------------------------------------------------------------


def test_ledger_lines_are_single_appends_and_torn_lines_are_skipped(tmp_path):
    at = datetime(2026, 9, 28, 9, 0, tzinfo=KST)
    cell = CellRef(date(2026, 9, 18), KR, "quant_only")
    rec = cell_record(backtest_id="bt-" + "0" * 16, run_id=BT_RUN_ID, cell=cell,
                      status="ALREADY_IN_SWING", detail="sw1-2a31789857e05119", at=at)
    assert rec == {
        "type": "cell", "v": 1, "backtest_id": "bt-" + "0" * 16, "run_id": BT_RUN_ID,
        "date": "2026-09-18", "ticker": KR, "variant": "quant_only",
        "status": "ALREADY_IN_SWING", "detail": "sw1-2a31789857e05119",
        "at": "2026-09-28T09:00:00+09:00",
    }
    missing = tmp_path / "missing.jsonl"
    append_cell_line(missing, rec)
    assert not missing.exists()
    path = tmp_path / "cells.jsonl"
    path.write_text("", encoding="utf-8")
    append_cell_line(path, rec)
    assert path.read_text(encoding="utf-8") == "\n" + C.canonical_json(rec) + "\n"
    append_cell_line(path, {**rec, "detail": "x" * backtest.CELL_LINE_MAX_BYTES})
    assert path.read_text(encoding="utf-8") == "\n" + C.canonical_json(rec) + "\n"
    second = {**rec, "date": "2026-09-21"}
    path.write_text(
        "\n".join([C.canonical_json(rec), '{"type": "cell", "da', "", "[1]", "NaN",
                   '{"type": "plan"}', C.canonical_json(second)]) + '\n{"type":"ce',
        encoding="utf-8")
    assert read_cells(path) == [rec, second]
    assert read_cells(tmp_path / "absent.jsonl") == []
    with pytest.raises(ValueError):
        cell_record(backtest_id="bt-" + "0" * 16, run_id=BT_RUN_ID, cell=cell, status="BOGUS",
                    detail="", at=at)


def test_cell_counts_let_a_plan_win_over_a_late_ledger_line():
    """Ruling R-65: a cell with a plan record and a ledger line (a timeout that fired after
    the cell stored its plan) counts once, as a plan."""
    plan = {"type": "plan", "key": {"mode": "entry", "ticker": KR, "variant": "quant_only"},
            "plan": {"trade_date": "2026-09-17"}}
    late = cell_record(backtest_id="bt-" + "0" * 16, run_id=BT_RUN_ID,
                       cell=CellRef(date(2026, 9, 17), KR, "quant_only"), status="CELL_TIMEOUT",
                       detail="exceeded 1200s", at=datetime(2026, 9, 28, 9, 0, tzinfo=KST))
    other = {**late, "date": "2026-09-18"}
    assert backtest.cell_counts([plan], [late, other]) == {"quant_only": {
        "plans": 1, "ALREADY_IN_SWING": 0, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 1}}


def _foreign_lines(bid: str) -> list[dict]:
    """Well-formed cell lines that are not this run's (a copied or hand-edited ledger)."""
    at = datetime(2026, 9, 28, 9, 0, tzinfo=KST)

    def line(day: str, *, ticker: str = KR, variant: str = "quant_only",
             status: str = "ALREADY_IN_SWING", backtest_id: str = bid) -> dict:
        record = cell_record(backtest_id=backtest_id, run_id=BT_RUN_ID,
                             cell=CellRef(date.fromisoformat(day), ticker, variant),
                             status="CELL_TIMEOUT", detail="exceeded 1200s", at=at)
        return {**record, "status": status}

    return [
        line("2026-09-16", backtest_id="bt-" + "0" * 16),  # another run's line
        line("2026-09-17", status="BOGUS"),  # an unknown status
        line("2026-09-17", ticker="MSFT", status="CELL_TIMEOUT"),  # a ticker the run lacks
        line("2026-09-17", variant="standard"),  # a variant a quant-only run never runs
        line("2026-09-18", variant="zzz"),  # an unknown variant
        line("2026-09-30", status="CELL_TIMEOUT"),  # a date after --end
    ]


def test_the_ledger_counts_only_this_runs_lines(tmp_path, capfd, monkeypatch):
    """Final review M4: a well-formed ledger line of another run, ticker, variant, date or an
    unknown status is named once per invocation on stderr and never counted -- it used to mark
    a cell complete (so it never ran), add a variant block or crash the stdout model."""
    clean = run_bt(tmp_path / "clean", [KR], "2026-09-14", "2026-09-18")
    original = SwingTradingGraph.run_entry

    def boom(self, ticker, trade_date, **kwargs):
        if trade_date == "2026-09-16":
            raise RuntimeError("boom")
        return original(self, ticker, trade_date, **kwargs)

    monkeypatch.setattr(SwingTradingGraph, "run_entry", boom)
    with pytest.raises(RuntimeError, match="boom"):
        run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18")
    monkeypatch.setattr(SwingTradingGraph, "run_entry", original)
    bid = backtest_id_for(KR_REQ)
    run_dir = run_dir_for(Path(bt_cfg(tmp_path / "b")["swing_root"]), bid)
    ledger = run_dir / backtest.CELLS_FILENAME
    foreign_records = _foreign_lines(bid)
    for record in foreign_records:
        append_cell_line(ledger, record)
    numbers = [n for n, text in enumerate(ledger.read_text(encoding="utf-8").split("\n"), 1)
               if text]
    assert numbers == [2, 4, 6, 8, 10, 12]
    assert backtest.run_ledger(ledger, KR_REQ, bid) == ([], numbers)
    assert backtest.read_cells(ledger) == foreign_records  # well-formed: only the run filter
    named = (f"[swing error] backtest: cells.jsonl: 6 lines not of run {bid} ignored (lines 2, "
             "4, 6, 8, 10, 12)\n")
    capfd.readouterr()
    resumed = run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18", run_id="c" * 32)
    assert capfd.readouterr().err == named  # once, though the ledger is read three times
    assert resumed.stats["cells_run"] == 2  # 09-16 and 09-17 ran: no foreign line completed them
    assert _ids(plan_lines(resumed)) == _ids(plan_lines(clean))
    own = [r for r in ledger_lines(resumed) if r not in foreign_records]
    assert [(r["date"], r["status"]) for r in own] == [("2026-09-18", "ALREADY_IN_SWING")]
    assert resumed.cells == clean.cells
    summary = json.loads(resumed.summary_path.read_text(encoding="utf-8"))
    assert summary["cells"] == clean.cells and set(summary["variants"]) == {"quant_only"}
    capfd.readouterr()
    again = run_bt(tmp_path / "b", [KR], "2026-09-14", "2026-09-18", run_id="d" * 32)
    assert capfd.readouterr().err == named  # the run's own line 14 is counted, never named
    assert again.cells == clean.cells


def _manifest_cases(body: dict) -> dict[str, str]:
    return {
        "edited": json.dumps({**body, "tickers": ["TSLA"], "llm": True}, sort_keys=True,
                             indent=2) + "\n",
        "garbage": "{\n",
        "list": "[]\n",
        "no id": json.dumps({k: v for k, v in body.items() if k != "backtest_id"}) + "\n",
    }


def test_a_manifest_that_is_not_the_runs_stops_the_run(tmp_path, capfd):
    """Final review M5: an existing manifest must be the run's identity plus its id; an edited
    or unreadable one stops the run before any work (rc 1 in the runner), the way a changed
    grid does, instead of a summary that describes another run or a crash after every settle."""
    first = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    bid = first.backtest_id
    manifest = first.run_dir / "manifest.json"
    body = json.loads(manifest.read_text(encoding="utf-8"))
    assert body == {**identity(KR_REQ), "backtest_id": bid}
    names = ["store.jsonl", "cells.jsonl", "summary.json", "summary.md", "random_baseline.jsonl"]
    before = {name: (first.run_dir / name).read_bytes() for name in names}
    expected = (f"[swing error] backtest: run {bid} has a manifest.json that is not its identity "
                "(edited or unreadable); delete it to start afresh\n")
    for case, text in _manifest_cases(body).items():
        manifest.write_text(text, encoding="utf-8")
        sources = StubSources(offline_fetchers())
        capfd.readouterr()
        with pytest.raises(backtest.BacktestStopped, match="manifest.json"):
            run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", run_id="c" * 32,
                   sources=sources)
        assert capfd.readouterr().err == expected, case
        assert (sources.prefetched, sources.retries) == ([], 0), case
        assert {name: (first.run_dir / name).read_bytes() for name in names} == before, case
        assert manifest.read_text(encoding="utf-8") == text, case
    # the same object in another layout is the run's manifest
    manifest.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
    again = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", run_id="d" * 32)
    assert again.cells == first.cells


def test_the_engine_summary_takes_its_identity_from_the_request(tmp_path):
    """Final review M5: the engine passes its request to ``summarize_swing``, so the summary's
    identity is the run's whatever the manifest says (a standalone call reads the manifest)."""
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    manifest = result.run_dir / "manifest.json"
    manifest.write_text(json.dumps({"tickers": ["TSLA"], "llm": True, "backtest_id": "bt-x",
                                    "start": "2020-01-01", "end": "2020-01-02"}),
                        encoding="utf-8")
    summary = backtest.summarize_swing(result.run_dir, as_of=result.as_of, request=KR_REQ)
    assert (summary["backtest_id"], summary["tickers"], summary["llm"]) == (
        result.backtest_id, [KR], False)
    assert (summary["start"], summary["end"]) == ("2026-09-14", "2026-09-18")
    standalone = backtest.summarize_swing(result.run_dir, as_of=result.as_of)
    assert (standalone["backtest_id"], standalone["tickers"]) == ("bt-x", ["TSLA"])
    on_a_store = backtest.summarize_swing(result.run_dir / "store.jsonl", request=KR_REQ)
    assert (on_a_store["source"], on_a_store["cells"]) == ("store", {})


def test_an_empty_grid_completes_with_zero_cells(tmp_path):
    result = run_bt(tmp_path, [US], "2026-09-12", "2026-09-13")
    assert result.cells == {} and plan_lines(result) == []
    assert (result.run_dir / "manifest.json").is_file()
    assert (result.run_dir / "cells.jsonl").read_text(encoding="utf-8") == ""
    assert result.stats["cells_run"] == 0 and result.as_of.isoformat() == BT_CLOCK


def test_a_benchmark_that_cannot_load_stops_the_run(tmp_path, capfd):
    fetchers = offline_fetchers(bars=bars_from({KR: kr_breakout_frame(with_future=True)}))
    capfd.readouterr()
    with pytest.raises(NoMarketDataError):
        run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18", fetchers=fetchers)
    assert "[swing error] backtest: 005930.KS - NoMarketDataError\n" in capfd.readouterr().err


# --- module shape -------------------------------------------------------------------------------


def test_runner_imports_the_backtest_module_eagerly():
    tree = ast.parse((SWING_DIR / "runner.py").read_text(encoding="utf-8"))
    eager = {alias.name for node in tree.body if isinstance(node, ast.Import)
             for alias in node.names}
    assert "tradingagents.swing.backtest" in eager
    path = SWING_DIR / "backtest.py"
    targets = set()
    for imp in dh.scan_imports(path, "backtest.py"):
        targets |= {imp["module"], *(f"{imp['module']}.{n}" for n in imp["names"])}
    assert not any(t == "tradingagents.backtest" or t.startswith("tradingagents.backtest.")
                   for t in targets)
    assert not any(t.startswith("tradingagents.graph.trading_graph") for t in targets)
    assert data_import_offenders(path, "backtest.py") == []
