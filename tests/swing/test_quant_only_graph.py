"""P1-18: SwingTradingGraph.run_entry end to end with fakes (spec §2.8 step 9, §6.2)."""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.swing._book_samples import book_json
from tests.swing._eval_samples import (
    KR_SHADOW_BRACKET,
    KR_TARGET_GOLDEN,
    count_store_parses,
    shadow_record,
)
from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import FetchLog, kr_breakout_fetchers
from tradingagents.dataflows.swing_dart import DartList
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingRunResult, SwingTradingGraph
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.schemas import SwingEntryPlan
from tradingagents.swing.store import SwingStore, outcome_record, store_path_for

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_1 = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
RUN_2 = "0123456789abcdef0123456789abcdef"
QUANT_ONLY = C.RunFlags("off", quant_only=True)
GOLDEN_SHADOW = {
    "pm_decision": None,
    "bracket_id": "B1",
    "setup": "BREAKOUT",
    "entry": {
        "kind": "BUY_STOP_LIMIT",
        "trigger_price": 72400,
        "limit_price": 73000,
        "cancel_if_open_above": 73000,
        "cancel_if_open_at_or_below": 70800,
        "valid_sessions": 1,
        "arm_rule": "AFTER_OFFICIAL_OPEN",
    },
    "stop": {
        "price": 70800,
        "basis": "ATR_1_0",
        "atr_multiple": 1.0,
        "execution": "MARKET_ON_TOUCH_REGULAR",
    },
    "target": {"price": 80300, "basis": "HORIZON_CAP"},
    "exit_rules": {
        "time_stop_sessions": 5,
        "time_exit_execution": "CLOSING_AUCTION",
        "exit_before": None,
        "exit_before_reason": None,
        "invalidation_close_below": 71700,
        "min_hold_sessions": 2,
    },
    "sizing": {
        "tier": "standard",
        "risk_bps_of_sleeve": 50,
        "max_position_bps_of_sleeve": 2000,
        "max_adv_participation_bps": 100,
        "risk_per_share": 2419,
        "cost_bps_roundtrip": 30,
    },
    "rr_net": 2.92,
}
MARKET_REF = {
    "last_close": 71200,
    "atr14": 2200.0,
    "adv20_shares": 580000,
    "adv20_value": 41296000000.0,
    "tick_size": 100.0,
    "day1_upper": 92500,
    "day1_lower": 49900,
    "after_market_price": 71400,
    "price_basis": "NOMINAL",
}


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _book(as_of: str = "2026-09-17T22:58:00+09:00"):
    return parse_book(book_json(as_of=as_of), required=True, now=None)


def _graph(
    tmp_path: Path,
    *,
    flags: C.RunFlags = QUANT_ONLY,
    clock: Clock | None = None,
    log: FetchLog | None = None,
    **overrides,
) -> SwingTradingGraph:
    env = {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")}
    cfg = build_swing_config(env, flags)
    root = Path(cfg["swing_root"])
    return SwingTradingGraph(
        cfg,
        store=SwingStore(store_path_for(root, flags)),
        ops_store=SwingStore(root / "store" / "swing_store.jsonl"),
        clock=clock or Clock(GOLDEN_NOW),
        fetchers=kr_breakout_fetchers(log, **overrides),
    )


_EXAMPLE = object()


def _entry(
    graph: SwingTradingGraph,
    *,
    trade_date: str = "2026-09-17",
    as_of: datetime = GOLDEN_NOW,
    flags: C.RunFlags = QUANT_ONLY,
    run_id: str = RUN_1,
    book=_EXAMPLE,
) -> SwingRunResult:
    return graph.run_entry(
        "005930.KS",
        trade_date,
        as_of=as_of,
        book=_book() if book is _EXAMPLE else book,
        flags=flags,
        run_id=run_id,
    )


def test_run_entry_kr_shadow_golden(tmp_path):
    graph = _graph(tmp_path)
    r = _entry(graph)
    p = r.payload
    assert (r.outcome, r.replayed, r.signal_date, r.trade_date) == (
        "NO_TRADE",
        False,
        "2026-09-17",
        "2026-09-17",
    )
    assert p["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"] and p["decided_by"] == "QUANT_ONLY"
    assert p["degraded"] is False and p["warnings"] == [] and p["shadow"] == GOLDEN_SHADOW
    assert (p["setup"], p["setup_score"], p["bracket_id"], p["rr_net"]) == (
        "BREAKOUT",
        80,
        "B1",
        2.92,
    )
    assert p["trade_date"] == "2026-09-17" and p["signal_date"] == "2026-09-17"
    assert (
        p["stale_after"] == "2026-09-21T23:59:59+09:00"
        and p["generated_at"] == "2026-09-17T23:00:00+09:00"
    )
    assert p["sources"] == dict.fromkeys(C.SOURCE_KEYS, "OK") and p["market_ref"] == MARKET_REF
    assert (
        p["long_term_holding"] is False
        and p["rules_hash"] == "0dca08ac3a8a"
        and p["run_id"] == RUN_1
    )
    SwingEntryPlan.model_validate(p)
    records = list(graph.store.iter_records())
    assert (
        len(records) == 1
        and records[0]["claims_key"] is True
        and records[0]["eval_source"] == "SHADOW"
    )
    expected = copy.deepcopy(GOLDEN_SHADOW)
    del expected["pm_decision"]
    assert records[0]["bracket_for_eval"] == expected
    assert records[0]["key"] == {
        "ticker": "005930.KS",
        "signal_date": "2026-09-17",
        "mode": "entry",
        "variant": "quant_only",
        "position_id": None,
    }
    assert records[0]["brief_digest"]["signal_bar"] == {
        "o": 71200.0,
        "h": 72300.0,
        "l": 70100.0,
        "c": 71200.0,
        "v": 580000,
    }
    assert r.report_path.name == "complete_report.md" and r.report_path.exists()
    assert (r.report_path.parent / "5_decision" / "plan.md").exists()
    assert r.state_log_path is not None and r.state_log_path.exists()
    assert r.stats == {
        "sources": p["sources"],
        "llm": {"requests": 0, "misses": []},
        "signal_date": "2026-09-17",
        "source_detail": {},
    }
    assert graph.store.path.name == "swing_store.jsonl"


def test_run_entry_pregate_no_trade(tmp_path):
    rate_limited = DartList(
        status="UNAVAILABLE", filings=(), detail="RATE_LIMITED", pages_fetched=1
    )
    graph = _graph(tmp_path, dart_disclosures=lambda t, a: rate_limited)
    first = _entry(graph)
    p = first.payload
    assert p["reason_codes"] == ["DISCLOSURES_UNVERIFIED"] and p["decided_by"] == "PRE_GATE"
    assert p["degraded"] is True and p["shadow"] is None and p["sources"]["dart"] == "UNAVAILABLE"
    assert first.stats["source_detail"] == {"dart": "RATE_LIMITED"}  # P1-26, §3.1
    assert "source_detail" not in p and "RATE_LIMITED" not in json.dumps(p)
    assert [r["claims_key"] for r in graph.store.iter_records()] == [False]
    second = _entry(graph, run_id=RUN_2)
    assert second.replayed is False and second.payload["run_id"] == RUN_2
    assert len(list(graph.store.iter_records())) == 2


def test_replay_same_trade_date_returns_stored_plan(tmp_path, capfd):
    log = FetchLog()
    graph = _graph(tmp_path, log=log)
    first = _entry(graph)
    log.calls.clear()
    second = _entry(graph, run_id=RUN_2)
    assert (
        second.replayed is True
        and second.payload == first.payload
        and second.payload["run_id"] == RUN_1
    )
    assert second.report_path == first.report_path
    assert second.stats["source_detail"] == {}  # a replay fetched nothing (P1-26)
    assert log.names() == ["bars"]
    replay = [ln for ln in capfd.readouterr().err.splitlines() if ln.startswith("SWING_REPLAY: ")]
    assert json.loads(replay[-1][len("SWING_REPLAY: ") :]) == {
        "plan_id": first.payload["plan_id"],
        "same_trade_date": True,
        "key": {
            "ticker": "005930.KS",
            "signal_date": "2026-09-17",
            "mode": "entry",
            "variant": "quant_only",
            "position_id": None,
        },
    }
    assert len(list(graph.store.iter_records())) == 1


def test_already_decided_for_another_trade_date(tmp_path):
    clock = Clock(GOLDEN_NOW)
    graph = _graph(tmp_path, clock=clock)
    first = _entry(graph)
    clock.now = datetime(2026, 9, 18, 0, 30, tzinfo=KST)
    second = _entry(
        graph,
        trade_date="2026-09-18",
        as_of=clock.now,
        run_id=RUN_2,
        book=_book("2026-09-18T00:20:00+09:00"),
    )
    p = second.payload
    assert second.replayed is True and second.outcome == "NO_TRADE"
    assert (
        p["reason_codes"] == ["ALREADY_DECIDED"]
        and p["decided_by"] == "RUNNER"
        and p["degraded"] is False
    )
    assert p["trade_date"] == "2026-09-18" and p["signal_date"] == "2026-09-17"
    assert p["sources"] == dict.fromkeys(C.SOURCE_KEYS, "NOT_USED") and p["shadow"] is None
    assert second.stats["source_detail"] == {}
    SwingEntryPlan.model_validate(p)
    text = second.report_path.read_text(encoding="utf-8")
    assert f"original plan_id: {first.payload['plan_id']}" in text
    records = list(graph.store.iter_records())
    assert [r["claims_key"] for r in records] == [True, False]
    assert records[1]["bracket_for_eval"] is None and records[1]["plan"]["plan_id"] == p["plan_id"]


def test_append_race_replays_the_winner(tmp_path, monkeypatch):
    graph = _graph(tmp_path)
    real_append = graph.store.append_plan

    def racing_append(record, **kwargs):
        rival = copy.deepcopy(record)
        rival["run_id"] = rival["plan"]["run_id"] = "f" * 32
        assert real_append(rival) is True
        return real_append(record, **kwargs)

    monkeypatch.setattr(graph.store, "append_plan", racing_append)
    r = _entry(graph)
    assert r.replayed is True and r.payload["run_id"] == "f" * 32
    assert [rec["run_id"] for rec in graph.store.iter_records()] == ["f" * 32]
    assert r.state_log_path is None


def _seed_other_tickers(store: SwingStore, numbers: range, *, outcomes: int) -> None:
    """Claiming quant-only shadows of other tickers (signal 2026-09-10), the first ``outcomes``
    of them settled: a store the run must read but never replays from."""
    for i in numbers:
        record = shadow_record(ticker=f"{i:06d}.KS", signal_date="2026-09-10",
                               trade_date="2026-09-10", plan_id=f"sw1-{i:016x}",
                               bracket=KR_SHADOW_BRACKET, digest=None)
        assert store.append_plan(record) is True
    for i in list(numbers)[:outcomes]:
        store.append_outcome(f"sw1-{i:016x}", outcome_record(
            plan_id=f"sw1-{i:016x}", result=KR_TARGET_GOLDEN, settle_run_id=RUN_2,
            as_of=GOLDEN_NOW, created_at=GOLDEN_NOW))


@pytest.mark.parametrize(
    ("flags", "reason_codes"),
    [(QUANT_ONLY, ["QUANT_ONLY", "ENTRY_DISABLED"]), (C.RunFlags("off"), ["ENTRY_DISABLED"])],
    ids=["quant_only", "standard"],
)
def test_run_entry_parses_each_store_line_once(tmp_path, monkeypatch, flags, reason_codes):
    """F7: the replay peek, the track record and the claim re-check under the lock share one
    read of each store file -- on the standard (LLM) variant too (final review M15). Break: a
    second store read on either path parses the 60 lines twice."""
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path / "ops", flags=flags)
    _seed_other_tickers(graph.ops_store, range(1, 51), outcomes=10)
    assert graph.store.path == graph.ops_store.path
    parsed = count_store_parses(monkeypatch)
    r = _entry(graph, flags=flags)
    assert r.replayed is False and r.payload["reason_codes"] == reason_codes
    assert r.stats["llm"]["requests"] == (0 if flags.quant_only else 8)
    assert parsed.records == 60
    assert len(list(graph.store.iter_records())) == 61
    if not flags.quant_only:
        return

    dev = C.RunFlags("off", quant_only=True, dev=True)
    graph = _graph(tmp_path / "dev", flags=dev)
    _seed_other_tickers(graph.ops_store, range(1, 51), outcomes=10)
    _seed_other_tickers(graph.store, range(51, 56), outcomes=0)
    assert graph.store.path.name == "nonrealtime.jsonl"
    parsed.records = 0
    r = _entry(graph, flags=dev, book=None)
    assert r.replayed is False and r.payload["reason_codes"][-1] == "DEV_MODE"
    assert parsed.records == 65  # 5 (nonrealtime) + 60 (operational, for the track record)


def test_dev_and_historical_write_nonrealtime(tmp_path):
    dev = C.RunFlags("off", quant_only=True, dev=True)
    r = _entry(_graph(tmp_path / "dev", flags=dev), flags=dev, book=None)
    assert r.payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "DEV_MODE"]
    root = tmp_path / "dev" / "results" / "swing" / "store"
    assert (root / "nonrealtime.jsonl").exists() and not (root / "swing_store.jsonl").exists()
    hist = C.RunFlags("off", quant_only=True, historical=True)
    graph = _graph(tmp_path / "hist", flags=hist)
    r = graph.run_entry(
        "005930.KS",
        "2026-09-17",
        as_of=historical_as_of(GOLDEN_NOW.date()),
        book=None,
        flags=hist,
        run_id=RUN_1,
    )
    assert r.payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "HISTORICAL"]
    assert (
        r.payload["warnings"] == ["KR_STATUS_NOT_PIT"]
        and r.payload["sources"]["kr_quote"] == "NOT_PIT"
    )
    root = tmp_path / "hist" / "results" / "swing" / "store"
    assert (root / "nonrealtime.jsonl").exists() and not (root / "swing_store.jsonl").exists()


def test_trace_streams_node_lines(tmp_path, capfd):
    graph = _graph(tmp_path)
    graph.trace = 1
    r = _entry(graph)
    err = capfd.readouterr().err
    assert r.payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    for node in (C.N_QUANT, C.N_PREGATE, C.N_QUANT_PICK, C.N_VALIDATOR):
        assert f"[swing 23:00:00] {node} " in err


def test_track_record_reaches_the_brief(tmp_path):
    graph = _graph(tmp_path)
    _entry(graph)
    state_log = json.loads(
        next((tmp_path / "results" / "swing" / "state_logs").rglob("*.json")).read_text(
            encoding="utf-8"
        )
    )
    assert state_log["swing_brief"]["track_record"].startswith("SWING TRACK RECORD (code-computed")
