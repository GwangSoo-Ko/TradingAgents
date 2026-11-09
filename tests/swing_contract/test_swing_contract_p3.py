"""Swing P3 subprocess contract, MANAGE (spec §2.8, §3.14, §5.7, §6.2; rulings R-10, R-11,
R-17, R-24, R-29, R-37, R-49, R-51, Review Focus 1-3, 5): the cross-process entry-to-manage
handoff and every manage outcome alpha-pulse parses, from the real ``swing_main.py``.

The real KR ENTER is claimed by one LIVE=entry library-mode run (``claim_kr_enter``); the manage
runs read it from the same run directory, in runpy mode with the env test clock (LIVE off), on
the fixture data. Expected values are the constants of ``tests/swing/_llm_states.py``. Each
docstring names the production change the test catches (mutation rule)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.alphapulse_contract import contract_reader
from tests.swing._fake_llm import ENTER_ROLES
from tests.swing._llm_states import (
    KR_MANAGE_ALREADY_DECIDED_PLAN_ID,
    KR_MANAGE_CORP_ACTION_EXIT_PLAN_ID,
    KR_MANAGE_DEGRADED_HOLD_PLAN_ID,
    KR_MANAGE_DEV_HOLD_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
    KR_MANAGE_LANDMINE_EXIT_PLAN_ID,
    KR_MANAGE_STALE_PLAN_ID,
    KR_MANAGE_STOP_EXIT_PLAN_ID,
    KR_SHADOW_PLAN_ID,
)
from tests.swing._manage_samples import kr_position, manage_book_json
from tests.swing_contract.harness_swing import (
    DART_KEY,
    DECISION_LINE_RE,
    FIXED_NOW,
    FIXTURES,
    KR_ENTRY,
    MANAGE_LINE_RE,
    REPORT_LINE_RE,
    SwingProc,
    assert_home_and_roots_untouched,
    claim_kr_enter,
    manage_spec,
    run_swing,
    seed_store,
    shape_mismatches,
    store_file,
    store_lines,
)

N3 = "2026-09-22"
MANAGE = ["manage", "005930.KS", "swp-0002", "20260922"]


def _golden(stem: str) -> dict:
    return json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))


def _seeded(tmp_path: Path, name: str, seed: list[str]) -> Path:
    run_dir = tmp_path / name
    seed_store(run_dir, seed)
    return run_dir


def _manage(tmp_path: Path, run_dir: Path, *, argv: list[str] = MANAGE,
            now: str = f"{N3}T23:00:00+09:00", book: str | None = None,
            swing_data: dict | None = None, swing_llm: bool = False) -> SwingProc:
    spec = manage_spec(now[:10], **(swing_data or {}))  # the night's own Naver basic (R-65)
    if swing_llm:
        spec["swing_llm"] = {"roles": {}}
    return run_swing(tmp_path, argv, run_dir=run_dir, now=now, book=book or manage_book_json(),
                     extra={"DART_API_KEY": DART_KEY}, swing_spec=spec)


def _three(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 3 and DECISION_LINE_RE.match(proc.lines[0])
    assert MANAGE_LINE_RE.match(proc.lines[1]) and REPORT_LINE_RE.match(proc.lines[2])
    assert proc.captures["network"]["blocked"] == []
    assert proc.captures["network"]["unrouted"] == []
    assert_home_and_roots_untouched(proc)  # I8: a fetching manage run writes only its trees
    return proc.payload


def test_entry_to_manage_handoff_across_processes(tmp_path):
    """Break: look the entry plan up anywhere but the operational store, key the claim off the
    request instead of the stored ENTER, fetch news in manage, write a yfinance cache under
    HOME, or read DATE only as YYYYMMDD -- the second process answers rc 3 or rc 2, another
    plan id, a Naver news request or a HOME file."""
    run_dir = tmp_path / "handoff"
    claim_kr_enter(tmp_path, run_dir)
    proc = _manage(tmp_path, run_dir, argv=["manage", "005930.KS", "swp-0002", N3])
    payload = _three(proc)
    assert proc.lines[0] == "SWING_DECISION: HOLD" and proc.captures["bootstrap_mode"] == "runpy"
    assert payload["plan_id"] == KR_MANAGE_HOLD_PLAN_ID
    assert shape_mismatches(payload, _golden("manage_hold_kr")) == []
    rules = {c["rule"] for c in proc.captures["data_calls"] if c.get("lib") == "http"}
    assert "naver news" not in rules and {"naver basic", "dart list B", "dart list I"} <= rules
    assert contract_reader.read_stdout(proc.stdout) == (None, None)
    assert [json.loads(r)["key"]["mode"] for r in store_lines(run_dir)] == ["entry", "manage"]


def test_manage_builds_no_model(tmp_path):
    """Break: let a manage node take an LLM (the P4 reviewer branch built in P3) -- the factory
    fake records a construction or a call."""
    seed = store_lines(claim_kr_enter(tmp_path, tmp_path / "seed").run_dir)
    proc = _manage(tmp_path, _seeded(tmp_path, "lib", seed), swing_llm=True)
    assert _three(proc)["plan_id"] == KR_MANAGE_HOLD_PLAN_ID
    assert proc.captures["bootstrap_mode"] == "library"
    assert proc.captures["llm_calls"] == [] and proc.captures["llm_constructions"] == []


def test_forced_exit_and_dev_contracts(tmp_path):
    """Break: soften a breached stop into HOLD, emit the EXIT without NEXT_OPEN/100, or let
    --dev write the operational store -- the payload leaves the EXIT golden's shape, or the
    claimed ENTER's store changes."""
    seed = store_lines(claim_kr_enter(tmp_path, tmp_path / "seed").run_dir)
    exit_ = _three(_manage(tmp_path, _seeded(tmp_path, "exit", seed),
                          book=manage_book_json(current_stop=77200)))
    assert (exit_["plan_id"], exit_["execution"], exit_["sell_pct_of_remaining"]) == (
        KR_MANAGE_STOP_EXIT_PLAN_ID, "NEXT_OPEN", 100)
    assert shape_mismatches(exit_, _golden("manage_exit_forced_kr")) == []
    dev_dir = _seeded(tmp_path, "dev", seed)
    before = store_file(dev_dir).read_bytes()
    dev = _three(_manage(tmp_path, dev_dir, argv=[*MANAGE, "--dev"]))
    assert (dev["plan_id"], dev["shadow_action"]) == (KR_MANAGE_DEV_HOLD_PLAN_ID, "HOLD")
    assert shape_mismatches(dev, _golden("manage_review_dev_mode_kr")) == []
    assert store_file(dev_dir).read_bytes() == before
    assert [json.loads(r)["claims_key"] for r in store_lines(dev_dir, "nonrealtime.jsonl")] == [
        False]


def test_the_stale_night_and_a_late_landmine(tmp_path):
    """Break: run the forced rules before verification, or read the B list only at entry --
    the stale night EXITs on a stop it cannot verify, or a new 유상증자결정 / 주식분할결정
    filing never forces."""
    seed = store_lines(claim_kr_enter(tmp_path, tmp_path / "seed").run_dir)
    stale = _three(_manage(tmp_path, _seeded(tmp_path, "stale", seed),
                           argv=["manage", "005930.KS", "swp-0002", "20260928"],
                           now="2026-09-28T23:00:00+09:00",
                           book=manage_book_json("2026-09-28", current_stop=80600),
                           swing_data={"kr_basic": {"localTradedAt": "2026-09-28T20:00:00+09:00"}}))
    assert (stale["action"], stale["reason_codes"], stale["plan_id"]) == (
        "REVIEW", ["DATA_STALE", "SESSIONS_MISMATCH"], KR_MANAGE_STALE_PLAN_ID)
    landmine = _three(_manage(tmp_path, _seeded(tmp_path, "landmine", seed),
                              swing_data={"dart_b_list": "list_B_landmine_005930.json"}))
    assert (landmine["reason_codes"], landmine["plan_id"]) == (["LANDMINE"],
                                                               KR_MANAGE_LANDMINE_EXIT_PLAN_ID)
    split = _three(_manage(tmp_path, _seeded(tmp_path, "split", seed),
                           swing_data={"dart_b_list": "list_B_corp_action_005930.json"}))
    assert (split["reason_codes"], split["plan_id"]) == (["CORP_ACTION"],
                                                         KR_MANAGE_CORP_ACTION_EXIT_PLAN_ID)


def test_replay_already_decided_and_a_degraded_rerun(tmp_path):
    """Break: claim a degraded HOLD, recompute a claimed night, or answer another trade date
    with a fresh decision -- alpha-pulse would act twice on one night."""
    seed = store_lines(claim_kr_enter(tmp_path, tmp_path / "seed").run_dir)
    run_dir = _seeded(tmp_path, "night", seed)
    first = _manage(tmp_path, run_dir)
    again = _manage(tmp_path, run_dir)
    assert again.lines[:2] == first.lines[:2] and "SWING_REPLAY: " in again.stderr
    late = _three(_manage(tmp_path, run_dir, argv=["manage", "005930.KS", "swp-0002", "20260923"],
                          now="2026-09-23T00:30:00+09:00",
                          book=manage_book_json("2026-09-23", as_of="2026-09-23T00:20:00+09:00",
                                                sessions_held=3)))
    assert (late["reason_codes"], late["plan_id"]) == (["ALREADY_DECIDED"],
                                                       KR_MANAGE_ALREADY_DECIDED_PLAN_ID)
    degraded_dir = _seeded(tmp_path, "degraded", seed)
    for _ in range(2):
        proc = _manage(tmp_path, degraded_dir, swing_data={"kr_basic": {"tradeStopType": None}})
        degraded = _three(proc)
        assert degraded["plan_id"] == KR_MANAGE_DEGRADED_HOLD_PLAN_ID
        assert shape_mismatches(degraded, _golden("manage_hold_degraded_kr")) == []
        assert "SWING_REPLAY" not in proc.stderr


def test_manage_without_its_entry_plan_is_rc3(tmp_path):
    """Break: let manage run (or write) before its entry plan is found -- alpha-pulse would see
    a decision for a position swing never opened."""
    proc = _manage(tmp_path, tmp_path / "empty")
    assert (proc.rc, proc.stdout) == (3, "")
    assert proc.input_error_codes() == ["ENTRY_PLAN_NOT_FOUND"]
    assert not (tmp_path / "empty" / "results").exists() or not any(
        p.is_file() for p in (tmp_path / "empty" / "results").rglob("*"))


def test_a_shadow_plan_cannot_ground_a_manage(tmp_path):
    """Break: accept any stored entry-mode plan as an entry plan -- a position tagged with a
    shadow's plan id would be managed as if swing had entered it."""
    run_dir = tmp_path / "shadow"
    shadow = run_swing(tmp_path, KR_ENTRY, run_dir=run_dir, now=None, live="off",
                       extra={"DART_API_KEY": DART_KEY},
                       swing_spec={"swing_data": {"dart_b_status": "013"},
                                   "swing_llm": {"roles": ENTER_ROLES}, "fixed_clock": FIXED_NOW})
    assert shadow.rc == 0 and shadow.payload["plan_id"] == KR_SHADOW_PLAN_ID
    book = manage_book_json(positions=[kr_position(entry_plan_id=KR_SHADOW_PLAN_ID)])
    proc = _manage(tmp_path, run_dir, book=book)
    assert (proc.rc, proc.stdout) == (3, "")
    assert proc.input_error_codes() == ["ENTRY_PLAN_NOT_EXECUTABLE"]
