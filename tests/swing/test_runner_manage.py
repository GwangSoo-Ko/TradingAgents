"""``manage`` through ``runner.main`` over a seeded ENTER (spec §2.8, §5.7; rulings R-02, R-05,
R-08): the coverage the P0 manage skeleton tests had (the three contract lines, the raw-JSON sha
and the market-typed stop, flags before the date, a failed report or store write) on the P3
manage workflow."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.swing._fakes import offline_fetchers
from tests.swing._llm_states import (
    KR_ENTER_PLAN_ID,
    KR_MANAGE_DEV_HOLD_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
)
from tests.swing._manage_runs import MANAGE_LLM_STATS, ops_store, seed_kr_entry
from tests.swing._manage_samples import KR_POSITION_SHA_N3, fresh_kr_quote, manage_book_json
from tests.swing._runner_helpers import fixed_clock, payload_of, run, swing_environ
from tradingagents.swing import contract as C, graph as swing_graph, runner
from tradingagents.swing.quant import builder

MANAGE = ["manage", "005930.KS", "swp-0002", "20260922"]
N3_CLOCK = "2026-09-22T23:00:00+09:00"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    # the P1 nights with the night's own Naver basic (ruling R-65: an older quote is unverified)
    monkeypatch.setattr(builder, "default_fetchers",
                        lambda: offline_fetchers(kr_quote=fresh_kr_quote()))


def _stats(err: str) -> dict:
    [line] = [row for row in err.splitlines() if row.startswith(C.STATS_PREFIX)]
    return json.loads(line[len(C.STATS_PREFIX):])


def _lines(path: Path) -> list[str]:
    return [row for row in path.read_text(encoding="utf-8").split("\n") if row.strip()]


def test_manage_holds_through_the_runner(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    rc, lines, err = run(capfd, MANAGE, swing_environ(tmp_path, book=manage_book_json()),
                         fixed_clock(N3_CLOCK))
    assert rc == 0, err
    assert [line.split(": ", 1)[0] + ": " for line in lines] == [
        C.DECISION_PREFIX, C.MANAGE_PREFIX, C.REPORT_PREFIX]
    assert lines[0] == "SWING_DECISION: HOLD"
    p = payload_of(lines)
    assert (p["plan_id"], p["reason_codes"], p["decided_by"]) == (
        KR_MANAGE_HOLD_PLAN_ID, ["NO_CHANGE"], "MANAGE_RULES")
    assert p["position_snapshot_sha"] == KR_POSITION_SHA_N3  # the raw book JSON, not pydantic
    assert p["previous_stop_price"] == 70800 and isinstance(p["previous_stop_price"], int)
    assert (p["entry_plan_id"], p["stale_after"]) == (KR_ENTER_PLAN_ID,
                                                      "2026-09-23T09:00:00+09:00")
    record = json.loads(_lines(ops_store(tmp_path).path)[-1])
    assert record["key"]["position_id"] == "swp-0002" and record["key"]["mode"] == "manage"
    assert record["claims_key"] is True and record["plan"] == p
    stats = _stats(err)
    assert (stats["mode"], stats["outcome"], stats["replayed"]) == ("manage", "HOLD", False)
    assert stats["llm"] == MANAGE_LLM_STATS and stats["sources"] == p["sources"]


def test_manage_flags_may_come_before_the_date(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    argv = ["manage", "005930.KS", "swp-0002", "--dev", "20260922"]
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path, book=manage_book_json()),
                         fixed_clock(N3_CLOCK))
    assert rc == 0, err
    p = payload_of(lines)
    assert (p["trade_date"], p["reason_codes"], p["shadow_action"]) == (
        "2026-09-22", ["DEV_MODE"], "HOLD")
    assert p["plan_id"] == KR_MANAGE_DEV_HOLD_PLAN_ID


@pytest.mark.parametrize("target,name", [(swing_graph, "write_swing_report_tree"),
                                         (runner.store.SwingStore, "append_plan")])
def test_a_manage_report_or_store_failure_is_rc1_with_empty_stdout(tmp_path, capfd, monkeypatch,
                                                                   target, name):
    seed_kr_entry(monkeypatch, tmp_path)
    seeded = _lines(ops_store(tmp_path).path)

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(target, name, disk_full)
    rc, lines, err = run(capfd, MANAGE, swing_environ(tmp_path, book=manage_book_json()),
                         fixed_clock(N3_CLOCK))
    assert (rc, lines) == (1, []), err
    assert "OSError" in err and "No space left on device" in err
    assert _lines(ops_store(tmp_path).path) == seeded  # a failed report stores nothing
