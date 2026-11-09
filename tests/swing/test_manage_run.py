"""``SwingTradingGraph.run_manage`` over a real seeded ENTER (spec §2.2, §6.2; rulings R-05,
R-29, R-33 … R-37, R-40, Review Focus 1-3, 5)."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests.swing._fake_llm import ENTER_ROLES, PM_ENTER, install_fake_llm
from tests.swing._fakes import FetchLog, dart_list_payload
from tests.swing._llm_states import (
    BOOK,
    GOLDEN_NOW,
    KR_ENTER_PLAN_ID,
    KR_MANAGE_ALREADY_DECIDED_E0_PLAN_ID,
    KR_MANAGE_ALREADY_DECIDED_PLAN_ID,
    KR_MANAGE_DEGRADED_ADVANCED_HOLD_PLAN_ID,
    KR_MANAGE_DEGRADED_HOLD_PLAN_ID,
    KR_MANAGE_DEV_HOLD_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
    KR_MANAGE_NEXT_NIGHT_LANDMINE_EXIT_PLAN_ID,
    US_MANAGE_HOLD_PLAN_ID,
)
from tests.swing._manage_runs import (
    MANAGE_LLM_STATS,
    SEED_RUN_ID,
    manage_graph,
    ops_store,
    run_kr_manage,
    run_us_manage,
    seed_kr_entry,
    seed_us_enter,
)
from tests.swing._manage_samples import (
    ADVANCE_FILINGS,
    KR_POSITION_SHA_N3,
    N3,
    kr_manage_fetchers,
    manage_book_json,
)
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.swing import contract as C, validator
from tradingagents.swing.store import SwingStore


def _landmine(t, a) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(
        [("20260921", "유상증자결정", "")]))), detail="", pages_fetched=1)


def _store_lines(path: Path) -> list[str]:
    return [row for row in path.read_text(encoding="utf-8").split("\n") if row.strip()]


def test_run_manage_holds_on_the_n3_night(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    result = run_kr_manage(tmp_path)
    p = result.payload
    assert (p["plan_id"], p["action"], result.replayed) == (KR_MANAGE_HOLD_PLAN_ID, "HOLD", False)
    assert result.stats == {"sources": p["sources"], "llm": MANAGE_LLM_STATS,
                            "signal_date": N3, "source_detail": {}}
    record = json.loads(_store_lines(ops_store(tmp_path).path)[-1])
    assert record["key"] == {"ticker": "005930.KS", "signal_date": N3, "mode": "manage",
                             "variant": "standard", "position_id": "swp-0002"}
    assert (record["claims_key"], record["bracket_for_eval"], record["eval_source"],
            record["pm_thesis"], record["llm"]) == (True, None, None, "",
                                                    {"requests": 0, "misses": []})
    assert record["brief_digest"]["signal_bar"]["c"] == 77200.0
    assert record["plan"] == p and p["position_snapshot_sha"] == KR_POSITION_SHA_N3
    assert result.state_log_path is not None and result.state_log_path.is_file()
    assert result.report_path.parent.name == "005930.KS_20260922_230000_manage"
    assert book.calls == [] and book.constructions == []


def test_a_same_night_rerun_replays(tmp_path, monkeypatch, capfd):
    seed_kr_entry(monkeypatch, tmp_path)
    first = run_kr_manage(tmp_path)
    capfd.readouterr()
    again = run_kr_manage(tmp_path, run_id="b" * 32)
    assert again.replayed is True and again.payload == first.payload
    assert again.stats["llm"] == {"requests": 0, "misses": []}
    assert len(_store_lines(ops_store(tmp_path).path)) == 2
    replay = json.loads(capfd.readouterr().err.split("SWING_REPLAY: ", 1)[1].splitlines()[0])
    assert replay == {"key": {"mode": "manage", "position_id": "swp-0002", "signal_date": N3,
                              "ticker": "005930.KS", "variant": "standard"},
                      "plan_id": KR_MANAGE_HOLD_PLAN_ID, "same_trade_date": True}


def test_another_trade_date_is_already_decided(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    run_kr_manage(tmp_path)
    late = run_kr_manage(tmp_path, "2026-09-23", clock_iso="2026-09-23T00:30:00+09:00",
                         book_json=manage_book_json("2026-09-23",
                                                    as_of="2026-09-23T00:20:00+09:00",
                                                    sessions_held=3), run_id="c" * 32)
    p = late.payload
    assert (p["plan_id"], p["action"], p["decided_by"], p["reason_codes"]) == (
        KR_MANAGE_ALREADY_DECIDED_PLAN_ID, "REVIEW", "RUNNER", ["ALREADY_DECIDED"])
    assert p["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
    assert (p["trade_date"], p["signal_date"], p["degraded"]) == ("2026-09-23", N3, False)
    record = json.loads(_store_lines(ops_store(tmp_path).path)[-1])
    assert record["claims_key"] is False and record["plan"] == p
    assert f"**Note**: original plan_id: {KR_MANAGE_HOLD_PLAN_ID}" in late.report_path.read_text(
        encoding="utf-8")


def test_a_late_landmine_waits_for_the_next_night(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    run_kr_manage(tmp_path)
    fetchers = kr_manage_fetchers(dart_disclosures=_landmine)
    same = run_kr_manage(tmp_path, fetchers=fetchers, run_id="d" * 32)
    assert (same.replayed, same.payload["plan_id"]) == (True, KR_MANAGE_HOLD_PLAN_ID)
    nxt = run_kr_manage(tmp_path, "2026-09-23", fetchers=fetchers, run_id="e" * 32)
    assert (nxt.replayed, nxt.payload["action"], nxt.payload["reason_codes"]) == (
        False, "EXIT", ["LANDMINE"])
    assert nxt.payload["plan_id"] == KR_MANAGE_NEXT_NIGHT_LANDMINE_EXIT_PLAN_ID


def test_manage_never_computes_the_volume_profile(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)

    def forbidden(frame):
        raise AssertionError("MANAGE computed the volume profile")

    monkeypatch.setattr("tradingagents.swing.quant.indicators.volume_profile", forbidden)
    first = run_kr_manage(tmp_path)
    assert (first.payload["plan_id"], first.payload["action"]) == (KR_MANAGE_HOLD_PLAN_ID, "HOLD")
    nxt = run_kr_manage(tmp_path, "2026-09-23", fetchers=kr_manage_fetchers(
        dart_disclosures=_landmine), run_id="e" * 32)
    assert (nxt.payload["action"], nxt.payload["reason_codes"]) == ("EXIT", ["LANDMINE"])
    assert nxt.payload["plan_id"] == KR_MANAGE_NEXT_NIGHT_LANDMINE_EXIT_PLAN_ID


def test_dev_reads_the_operational_store_only(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    ops = ops_store(tmp_path).path
    Path(f"{ops}.lock").unlink()
    before = ops.read_bytes()
    dev = C.RunFlags(C.LIVE_OFF, dev=True)
    result = run_kr_manage(tmp_path, flags=dev)
    p = result.payload
    assert (p["plan_id"], p["reason_codes"], p["shadow_action"]) == (
        KR_MANAGE_DEV_HOLD_PLAN_ID, ["DEV_MODE"], "HOLD")
    assert ops.read_bytes() == before and not Path(f"{ops}.lock").exists()
    nonrealtime = SwingStore(ops.parent / "nonrealtime.jsonl")
    assert [r["claims_key"] for r in nonrealtime.iter_records()] == [False]
    stale = run_kr_manage(tmp_path, "2026-09-28", flags=dev, fetchers=kr_manage_fetchers(
        basic={"localTradedAt": "2026-09-28T20:00:00+09:00"}), book_json=manage_book_json(
        "2026-09-28", current_stop=80600), run_id="f" * 32)
    assert (stale.payload["decided_by"], stale.payload["reason_codes"]) == (
        "MANAGE_RULES", ["DATA_STALE", "SESSIONS_MISMATCH"])


@pytest.mark.parametrize("live", [C.LIVE_OFF, C.LIVE_ENTRY, C.LIVE_FULL])
def test_the_live_level_never_changes_a_manage_plan(tmp_path, monkeypatch, live):
    seed_kr_entry(monkeypatch, tmp_path)
    assert run_kr_manage(tmp_path, flags=C.RunFlags(live)).payload["plan_id"] == (
        KR_MANAGE_HOLD_PLAN_ID)


def test_a_degraded_hold_claims_nothing_and_reruns(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    fetchers = kr_manage_fetchers(drop_basic=("tradeStopType",))
    first = run_kr_manage(tmp_path, fetchers=fetchers)
    assert first.payload["plan_id"] == KR_MANAGE_DEGRADED_HOLD_PLAN_ID
    assert json.loads(_store_lines(ops_store(tmp_path).path)[-1])["claims_key"] is False
    again = run_kr_manage(tmp_path, run_id="b" * 32)
    assert (again.replayed, again.payload["plan_id"]) == (False, KR_MANAGE_HOLD_PLAN_ID)


def _results_files(root: Path) -> list[tuple[str, str]]:
    """(path, sha256) of every file under ``root/results``: an append to an existing file
    (the seeded store) changes the snapshot too (final review M14)."""
    return sorted((p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
                  for p in (root / "results").rglob("*") if p.is_file())


def test_a_forced_exit_that_cannot_be_built_writes_nothing(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    before = _results_files(tmp_path)

    def broken(*args, **kwargs):
        raise ValueError("cannot build")

    monkeypatch.setattr(validator, "build_manage_plan", broken)
    with pytest.raises(validator.ForcedExitError):
        run_kr_manage(tmp_path, book_json=manage_book_json(N3, current_stop=77200))
    assert _results_files(tmp_path) == before


def test_a_race_loser_replays_the_winner_with_its_own_stats(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    graph = manage_graph(tmp_path, clock_iso="2026-09-22T23:00:00+09:00")
    real_append = graph.store.append_plan

    def racing_append(record, **kwargs):
        rival = copy.deepcopy(record)
        rival["run_id"] = rival["plan"]["run_id"] = "f" * 32
        assert real_append(rival) is True
        return real_append(record, **kwargs)

    monkeypatch.setattr(graph.store, "append_plan", racing_append)
    result = run_kr_manage(tmp_path, graph=graph)
    assert result.replayed is True and result.payload["run_id"] == "f" * 32
    assert result.stats["llm"] == MANAGE_LLM_STATS


def test_the_us_path_runs_without_kr_rules(tmp_path):
    seed_us_enter(tmp_path)
    result = run_us_manage(tmp_path)
    p = result.payload
    assert (p["plan_id"], p["action"], p["warnings"]) == (US_MANAGE_HOLD_PLAN_ID, "HOLD", [])
    # no US identity in manage (R-24): the report title is the ticker alone
    assert result.report_path.read_text(encoding="utf-8").splitlines()[0] == (
        "# Swing Trading Report: ACME — manage 2026-09-16")


def test_trace_names_the_manage_nodes(tmp_path, monkeypatch, capfd):
    seed_kr_entry(monkeypatch, tmp_path)
    capfd.readouterr()
    log = FetchLog(calls=[])
    graph = manage_graph(tmp_path, clock_iso="2026-09-22T23:00:00+09:00",
                         fetchers=kr_manage_fetchers(log))
    graph.trace = 1
    run_kr_manage(tmp_path, graph=graph)
    lines = [ln for ln in capfd.readouterr().err.splitlines() if ln.startswith("[swing ")]
    assert lines == ["[swing 23:00:00] Swing Quant signal 2026-09-22 menu -",
                     "[swing 23:00:00] Swing Manage Pre-Check verified=True forced=- codes=-",
                     "[swing 23:00:00] Swing Manage Validator HOLD NO_CHANGE"]
    assert log.names()[0] == "bars"  # the signal-date peek, before the workflow
    assert KR_ENTER_PLAN_ID in json.dumps(json.loads(_store_lines(ops_store(tmp_path).path)[0]))


def test_the_entry_thesis_reaches_no_manage_artifact(tmp_path, monkeypatch):
    """R-62 sentinel: the stored ENTER's pm_thesis never reaches a manage artifact."""
    record = seed_kr_entry(monkeypatch, tmp_path)
    thesis = record["pm_thesis"]
    assert thesis == "Breakout over the base; the ATR stop protects a failed break."
    result = run_kr_manage(tmp_path)
    texts = [p.read_text(encoding="utf-8") for p in result.report_path.parent.rglob("*.md")]
    texts += [result.state_log_path.read_text(encoding="utf-8"),
              _store_lines(ops_store(tmp_path).path)[-1], json.dumps(result.payload)]
    assert all(thesis not in text for text in texts)
    assert all(PM_ENTER["decisive_evidence"] not in text for text in texts)


def test_a_same_night_rerun_with_a_changed_book_replays_the_stored_sha(tmp_path, monkeypatch):
    """Ruling R-37: the same trade date replays the stored payload even when the book changed
    (here the stop was raised); its old position_snapshot_sha is A3's compare-and-set to refuse,
    and INTEGRATION tells alpha-pulse to retry with the same DATE."""
    seed_kr_entry(monkeypatch, tmp_path)
    first = run_kr_manage(tmp_path)
    again = run_kr_manage(tmp_path, book_json=manage_book_json(current_stop=72000),
                          run_id="b" * 32)
    assert again.replayed is True and again.payload == first.payload
    assert (again.payload["position_snapshot_sha"], again.payload["previous_stop_price"]) == (
        KR_POSITION_SHA_N3, 70800)


def test_already_decided_carries_e0_and_writes_swing_replay(tmp_path, monkeypatch, capfd):
    """Ruling R-37 (spec §2.8 step 9.1): another trade date answers ALREADY_DECIDED with the E0
    of the current book and the stored ENTER (not null), and names the claim on stderr."""
    seed_kr_entry(monkeypatch, tmp_path)
    run_kr_manage(tmp_path, book_json=manage_book_json(exit_before="2026-09-28"))
    capfd.readouterr()
    late = run_kr_manage(tmp_path, "2026-09-23", clock_iso="2026-09-23T00:30:00+09:00",
                         book_json=manage_book_json("2026-09-23",
                                                    as_of="2026-09-23T00:20:00+09:00",
                                                    sessions_held=3, exit_before="2026-09-28"),
                         run_id="c" * 32)
    p = late.payload
    assert (p["reason_codes"], p["exit_before"], p["plan_id"]) == (
        ["ALREADY_DECIDED"], "2026-09-28", KR_MANAGE_ALREADY_DECIDED_E0_PLAN_ID)
    replay = json.loads(capfd.readouterr().err.split("SWING_REPLAY: ", 1)[1].splitlines()[0])
    assert replay["same_trade_date"] is False and replay["key"]["mode"] == "manage"


def test_a_degraded_hold_that_advanced_exit_before_claims_nothing(tmp_path, monkeypatch):
    """Ruling R-41: a degraded HOLD that advances exit_before is emitted (alpha-pulse applies an
    earlier date within stale_after) but claims nothing, so the next run recomputes."""
    seed_kr_entry(monkeypatch, tmp_path)

    def advance(ticker, as_of) -> DartList:
        return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(
            list(ADVANCE_FILINGS)))), detail="", pages_fetched=1)

    result = run_kr_manage(tmp_path, fetchers=kr_manage_fetchers(
        drop_basic=("tradeStopType",), dart_filings=advance))
    p = result.payload
    assert (p["action"], p["exit_before"], p["warnings"], p["degraded"]) == (
        "HOLD", "2026-09-29", ["KR_STATUS_UNVERIFIED"], True)
    assert p["plan_id"] == KR_MANAGE_DEGRADED_ADVANCED_HOLD_PLAN_ID
    assert json.loads(_store_lines(ops_store(tmp_path).path)[-1])["claims_key"] is False


def test_the_counter_cap_follows_the_mode(tmp_path, monkeypatch):
    """Ruling R-33 (BX (c)5): one graph instance resets its counter per fresh run -- entry 16
    with 8 requests, manage 6 with none, a quant-only entry 16 again."""
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = manage_graph(tmp_path, flags=C.RunFlags(C.LIVE_ENTRY),
                         clock_iso="2026-09-22T23:00:00+09:00")
    entry = graph.run_entry("005930.KS", "2026-09-17", as_of=GOLDEN_NOW, book=BOOK,
                            flags=C.RunFlags(C.LIVE_ENTRY), run_id=SEED_RUN_ID)
    assert (entry.payload["plan_id"], graph.counter.cap, graph.counter.requests) == (
        KR_ENTER_PLAN_ID, 16, 8)
    manage = run_kr_manage(tmp_path, graph=graph)
    assert (manage.payload["plan_id"], graph.counter.cap, graph.counter.requests) == (
        KR_MANAGE_HOLD_PLAN_ID, 6, 0)
    quant = graph.run_entry("005930.KS", "2026-09-17", as_of=GOLDEN_NOW, book=BOOK,
                            flags=C.RunFlags(C.LIVE_ENTRY, quant_only=True), run_id="a" * 32)
    assert (quant.replayed, graph.counter.cap, graph.counter.requests) == (False, 16, 0)


def test_manage_records_are_never_settlement_targets(tmp_path, monkeypatch):
    """Ruling R-35 (spec §6.2-§6.3): manage records carry no bracket_for_eval, so after a
    claimed HOLD and a claimed EXIT only the ENTER is pending for settle."""
    seed_kr_entry(monkeypatch, tmp_path)
    run_kr_manage(tmp_path)
    run_kr_manage(tmp_path, "2026-09-23", book_json=manage_book_json("2026-09-23",
                                                                     current_stop=80000),
                  run_id="b" * 32)
    records = list(ops_store(tmp_path).iter_records())
    assert [(r["key"]["mode"], r["plan"]["action"], r["claims_key"]) for r in records] == [
        ("entry", "ENTER", True), ("manage", "HOLD", True), ("manage", "EXIT", True)]
    assert [r["plan"]["plan_id"] for r in ops_store(tmp_path).pending_for_settlement()] == [
        KR_ENTER_PLAN_ID]
