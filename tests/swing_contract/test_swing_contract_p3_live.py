"""Swing P3 subprocess contract, executable KR ENTRY proofs 2 (spec §5.6, §5.9 A3/A11, §6.2,
§7.5, §9; rulings R-45 … R-48; LE proofs P1, P2, P7, P9-P12): TOO_LATE, the replay and the kill
switch, the switch-on night, the long-term overlap, LIVE full and the golden shape, over the
helpers of ``test_swing_contract_p3_entry.py``. Each docstring names the production change it
catches."""

from __future__ import annotations

import json

from tests.swing._book_samples import book_json
from tests.swing._llm_states import (
    KR_EARLY_ENTER_PLAN_ID,
    KR_ENTER_PLAN_ID,
    KR_LONG_TERM_ENTER_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    KR_TOO_LATE_PLAN_ID,
)
from tests.swing_contract.harness_swing import FIXTURES, shape_mismatches, store_lines
from tests.swing_contract.test_swing_contract_p3_entry import _plan, _run
from tradingagents.swing import contract as C, schemas


def test_kr_too_late_contract(tmp_path):
    """Break: drop TOO_LATE or judge it by the wall clock -- an ENTER printed at 08:50 KST for a
    09:00 open could not be armed in time."""
    late = _plan(_run(tmp_path, "late", clock="2026-09-18T08:50:00+09:00",
                      argv=["entry", "005930.KS", "20260918"],
                      book=book_json(as_of="2026-09-18T08:40:00+09:00")))
    assert (late["action"], late["decided_by"], late["reason_codes"]) == (
        "NO_TRADE", "VALIDATOR", ["TOO_LATE"])
    assert (late["plan_id"], late["signal_date"], late["shadow"]["pm_decision"]) == (
        KR_TOO_LATE_PLAN_ID, "2026-09-17", "ENTER")
    early = _plan(_run(tmp_path, "early", clock="2026-09-18T08:40:00+09:00",
                       argv=["entry", "005930.KS", "20260918"],
                       book=book_json(as_of="2026-09-18T08:30:00+09:00")))
    assert (early["action"], early["plan_id"]) == ("ENTER", KR_EARLY_ENTER_PLAN_ID)


def test_executable_enter_replays_and_survives_the_kill_switch(tmp_path):
    """Break: build the workflow before the replay check, or make the replay depend on the live
    level -- a re-run would call the model again, or LIVE=off would rewrite a claimed ENTER."""
    first = _run(tmp_path, "night")
    assert _plan(first)["plan_id"] == KR_ENTER_PLAN_ID
    again = _run(tmp_path, "night")
    assert again.stdout == first.stdout and "SWING_REPLAY: " in again.stderr
    assert again.captures["llm_calls"] == [] and again.captures["llm_constructions"] == []
    killed = _run(tmp_path, "night", live=C.LIVE_OFF)
    assert killed.stdout == first.stdout and killed.captures["llm_calls"] == []
    assert len(store_lines(tmp_path / "night")) == 1
    reports = sorted((tmp_path / "night" / "results" / "swing" / "reports").iterdir())
    assert len(reports) == 1


def test_a_live_off_shadow_replays_after_the_switch_on(tmp_path):
    """Break: let a LIVE=entry run override a claimed LIVE=off shadow -- the switch-on night
    would decide one signal session twice (A11)."""
    shadow = _run(tmp_path, "switch", live=C.LIVE_OFF)
    assert _plan(shadow)["plan_id"] == KR_SHADOW_PLAN_ID
    on = _run(tmp_path, "switch")
    assert on.stdout == shadow.stdout and on.captures["llm_calls"] == []


def test_long_term_overlap_is_a_reduced_enter(tmp_path):
    """Break: drop the long-term tier forcing on the executable path -- an overlapping name
    would be sized at the standard tier."""
    proc = _run(tmp_path, "overlap", book=book_json(long_term_tickers=["005930.KS"]))
    p = _plan(proc)
    assert (p["action"], p["plan_id"], p["long_term_holding"], p["warnings"], p["degraded"]) == (
        "ENTER", KR_LONG_TERM_ENTER_PLAN_ID, True, ["TIER_REDUCED_LONG_TERM"], False)
    assert (p["sizing"]["tier"], p["sizing"]["risk_bps_of_sleeve"]) == ("reduced", 25)
    pm = [c for c in proc.captures["llm_calls"] if c["role"] == C.ROLE_PM]
    assert any("A long-term position in this name exists in a separate sleeve run by another "
               "process." in m["content"] for m in pm[0]["messages"])


def test_live_full_equals_live_entry_and_has_the_golden_shape(tmp_path):
    """Break: let LIVE=full diverge from LIVE=entry on ENTRY before P4, or add/drop/retype an
    ENTER field -- alpha-pulse's fixture-built parser would reject the executable ENTER."""
    entry = _plan(_run(tmp_path, "entry"))
    full = _plan(_run(tmp_path, "full", live=C.LIVE_FULL))
    assert full["plan_id"] == entry["plan_id"] == KR_ENTER_PLAN_ID
    golden = json.loads((FIXTURES / "entry_enter_kr.json").read_text(encoding="utf-8"))
    assert shape_mismatches(entry, golden) == []
    assert schemas.SwingEntryPlan.model_validate(entry).model_dump(mode="json") == entry
    assert entry["code_version"] == C.CODE_VERSION
