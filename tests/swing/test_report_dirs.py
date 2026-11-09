"""The report-directory strategy for backtest cells and the manage replay guard (spec §6.1,
§6.6; rulings R-25, R-47; K23).

A backtest runs many cells within one wall-clock second, so the realtime naming (a KST stamp
that moves one second per collision, at most 60 tries) would fail at the 61st fast cell.
``SwingTradingGraph(report_dirs=...)`` takes a strategy ``(ticker, trade_date, variant) ->
directory``; ``reporting.backtest_report_dir`` names a cell's directory by its trade date and
variant and gives the orphan of an interrupted cell the next free ``-2`` … ``-1000`` suffix.
Without a strategy every path is the realtime one, byte for byte. ``_replay`` refuses a manage
replay without the book or the entry record before it writes anything. Break: drop the
strategy from one of the two entry writes, or let a manage replay run without its inputs.
"""

from __future__ import annotations

import functools
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from tests.swing._fakes import KR_TICKER, offline_fetchers
from tests.swing._manage_runs import manage_graph, ops_store, run_kr_manage, seed_kr_entry
from tests.swing._manage_samples import KR_POSITION_ID, N3, night_as_of
from tests.swing_contract.harness_swing import REPORT_LINE_RE
from tradingagents.swing import contract as C, reporting
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant.sessions import KST, historical_as_of
from tradingagents.swing.reporting import report_dir_for
from tradingagents.swing.store import StoreKey, SwingStore

QUANT_HISTORICAL = C.RunFlags(C.LIVE_OFF, quant_only=True, historical=True)
CLOCK = datetime(2026, 9, 28, 9, 0, tzinfo=KST)
STEM = "005930.KS_2026-09-17_quant_only"


def test_backtest_report_dir_names_and_orphans(tmp_path, monkeypatch):
    run_dir = tmp_path / "bt"
    first = reporting.backtest_report_dir(run_dir, "005930.KS", "2026-09-17", "quant_only")
    assert first == run_dir / "reports" / STEM and first.is_dir()
    second = reporting.backtest_report_dir(run_dir, "005930.KS", "2026-09-17", "quant_only")
    assert second == run_dir / "reports" / f"{STEM}-2" and second.is_dir()
    monkeypatch.setattr(reporting, "BACKTEST_REPORT_MAX_SUFFIX", 2)
    with pytest.raises(RuntimeError, match=STEM):
        reporting.backtest_report_dir(run_dir, "005930.KS", "2026-09-17", "quant_only")
    assert reporting.backtest_report_dir(run_dir, "BRK.B", "2026-09-17", "standard") == (
        run_dir / "reports" / "BRK.B_2026-09-17_standard")
    with pytest.raises(ValueError):
        reporting.backtest_report_dir(tmp_path / "bt2", "../x", "2026-09-17", "quant_only")
    assert not (tmp_path / "bt2").exists()


def test_seventy_cells_need_no_clock(tmp_path):
    run_dir = tmp_path / "bt"
    days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(70)]
    made = {reporting.backtest_report_dir(run_dir, "005930.KS", day, "quant_only") for day in days}
    assert len(made) == 70 and all(p.is_dir() for p in made)
    fixed = datetime(2026, 9, 17, 23, 0, tzinfo=KST)  # pin: the realtime naming stops at 60
    for _ in range(60):
        report_dir_for(tmp_path / "rt", "005930.KS", C.MODE_ENTRY, fixed)
    with pytest.raises(RuntimeError):
        report_dir_for(tmp_path / "rt", "005930.KS", C.MODE_ENTRY, fixed)


def _graph(tmp_path: Path, *, run_dir: Path | None = None) -> tuple[SwingTradingGraph, Path]:
    cfg = build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "results"),
                              C.ENV_CACHE_DIR: str(tmp_path / "cache")}, QUANT_HISTORICAL)
    swing_root = Path(cfg["swing_root"])
    store = SwingStore((run_dir or swing_root / "store") / "store.jsonl")
    strategy = ({} if run_dir is None
                else {"report_dirs": functools.partial(reporting.backtest_report_dir, run_dir)})
    graph = SwingTradingGraph(cfg, store=store, ops_store=store, clock=lambda: CLOCK,
                              fetchers=offline_fetchers(), **strategy)
    return graph, swing_root


def _cell(graph: SwingTradingGraph, day: date):
    return graph.run_entry(KR_TICKER, day.isoformat(), as_of=historical_as_of(day), book=None,
                           flags=QUANT_HISTORICAL, run_id="b" * 32)


def test_graph_writes_into_the_strategy_dirs(tmp_path):
    run_dir = tmp_path / "results" / "swing" / "backtest" / "bt-0123456789abcdef"
    graph, swing_root = _graph(tmp_path, run_dir=run_dir)
    first = _cell(graph, date(2026, 9, 18))
    assert (first.replayed, first.signal_date) == (False, "2026-09-18")
    assert first.report_path == (
        run_dir / "reports" / "005930.KS_2026-09-18_quant_only" / "complete_report.md")
    second = _cell(graph, date(2026, 9, 19))  # a Saturday: the same signal session
    assert second.replayed is True
    assert (second.payload["action"], second.payload["reason_codes"]) == (
        C.ACTION_NO_TRADE, [C.ALREADY_DECIDED])
    assert second.report_path == (
        run_dir / "reports" / "005930.KS_2026-09-19_quant_only" / "complete_report.md")
    assert second.report_path.is_file()
    assert not (swing_root / "reports").exists()


def test_default_report_paths_are_unchanged(tmp_path):
    graph, swing_root = _graph(tmp_path)
    result = _cell(graph, date(2026, 9, 18))
    assert result.report_path == (
        swing_root / "reports" / "005930.KS_20260928_090000_entry" / "complete_report.md")
    match = REPORT_LINE_RE.match(f"{C.REPORT_PREFIX}{result.report_path}")
    assert match and (match["t"], match["stamp"], match["mode"]) == (
        "005930.KS", "20260928_090000", "entry")


def test_a_manage_replay_without_book_or_entry_record_is_refused(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    held = run_kr_manage(tmp_path)
    assert (held.payload["action"], held.replayed) == (C.ACTION_HOLD, False)
    graph = manage_graph(tmp_path, clock_iso=night_as_of(N3).isoformat())
    view = graph.store.view()
    key = StoreKey(KR_TICKER, held.signal_date, C.MODE_MANAGE, C.VARIANT_STANDARD,
                   KR_POSITION_ID)
    claimed = view.claimed(key)
    assert claimed is not None
    store_file = ops_store(tmp_path).path
    before = store_file.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="a manage replay needs the book and the entry record"):
        graph._replay(claimed, key, trade_date="2026-09-23", book=None, run_id="e" * 32,
                      view=view, entry_record=None)
    assert store_file.read_text(encoding="utf-8") == before
