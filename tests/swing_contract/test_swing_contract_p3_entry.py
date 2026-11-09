"""Swing P3 subprocess contract, executable KR ENTRY proofs 1 (spec §3.10, §5.6 step 7, §5.8,
§9; rulings R-44, R-45, R-48; LE proofs P3-P6, P8): the capability gates, the declared-kind
menu, the NEXT_OPEN time exit and the book requirement -- from the real ``swing_main.py`` in
library mode with the fixed clock and the scripted model. ``_run`` and ``_plan`` are shared with
``test_swing_contract_p3_live.py`` (proofs 2). Each docstring names the production change it
catches."""

from __future__ import annotations

import json

from tests.alphapulse_contract import contract_reader
from tests.swing._book_samples import book_json
from tests.swing._fake_llm import ENTER_ROLES
from tests.swing._llm_states import (
    KR_CAPABILITIES_OFF_PLAN_ID,
    KR_EXECUTION_UNSUPPORTED_PLAN_ID,
    KR_LIMIT_ONLY_PLAN_ID,
    KR_NEXT_OPEN_ENTER_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    KR_SUB_LEDGER_PLAN_ID,
    KR_SUB_LEDGER_SHADOW_PLAN_ID,
)
from tests.swing_contract.harness_swing import (
    DART_KEY,
    FIXED_NOW,
    KR_ENTRY,
    SwingProc,
    assert_home_and_roots_untouched,
    run_swing,
    store_lines,
)
from tradingagents.swing import contract as C


def _run(tmp_path, name: str, *, live: str = C.LIVE_ENTRY, book: str | None = None,
         clock: str = FIXED_NOW, argv: list[str] = KR_ENTRY) -> SwingProc:
    spec = {"swing_data": {"dart_b_status": "013"}, "swing_llm": {"roles": ENTER_ROLES},
            "fixed_clock": clock}
    return run_swing(tmp_path, argv, run_dir=tmp_path / name, now=None, live=live,
                     book=book if book is not None else book_json(),
                     extra={"DART_API_KEY": DART_KEY}, swing_spec=spec)


def _plan(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 3 and proc.captures["bootstrap_mode"] == "library"
    assert proc.captures["network"]["blocked"] == [] == proc.captures["network"]["unrouted"]
    assert contract_reader.read_stdout(proc.stdout) == (None, None)
    assert contract_reader.read_trade_plan(proc.stdout) is None
    assert_home_and_roots_untouched(proc)  # I8 on the executable path
    return proc.payload


def _record(proc: SwingProc) -> dict:
    return json.loads(store_lines(proc.run_dir)[-1])


def test_live_entry_capability_gates_block_at_the_pregate(tmp_path):
    """Break: drop or invert the executable branch of the Pre-Gate's sleeve/capability rules --
    a book that cannot enforce the sub-ledger or the intraday stop would get an ENTER."""
    cases = (("sub", {"sleeve": {"sub_ledger_enforced": False}}, ["SUB_LEDGER_REQUIRED"],
              KR_SUB_LEDGER_PLAN_ID),
             ("intraday", {"capabilities": {"intraday_stop": False}}, ["EXECUTION_UNSUPPORTED"],
              KR_EXECUTION_UNSUPPORTED_PLAN_ID),
             ("both", {"sleeve": {"sub_ledger_enforced": False},
                       "capabilities": {"intraday_stop": False}},
              ["SUB_LEDGER_REQUIRED", "EXECUTION_UNSUPPORTED"], KR_CAPABILITIES_OFF_PLAN_ID))
    for name, edit, codes, plan_id in cases:
        proc = _run(tmp_path, name, book=book_json(**edit))
        p = _plan(proc)
        assert (p["action"], p["decided_by"], p["reason_codes"], p["degraded"]) == (
            "NO_TRADE", "PRE_GATE", codes, False), name
        assert (p["plan_id"], p["shadow"]) == (plan_id, None), name
        assert proc.captures["llm_calls"] == [], name
        record = _record(proc)
        assert (record["claims_key"], record["bracket_for_eval"]) == (True, None), name
    shadow = _plan(_run(tmp_path, "sub-off", live=C.LIVE_OFF,
                        book=book_json(sleeve={"sub_ledger_enforced": False})))
    assert (shadow["reason_codes"], shadow["warnings"], shadow["plan_id"]) == (
        ["ENTRY_DISABLED"], ["CAPABILITY_NOT_DECLARED"], KR_SUB_LEDGER_SHADOW_PLAN_ID)


def test_live_entry_menu_follows_the_declared_entry_kinds(tmp_path):
    """Break: build the executable menu from every entry kind instead of the book's -- a
    LIMIT-only book would get a BUY_STOP_LIMIT ENTER it cannot place."""
    limit_only = book_json(capabilities={"entry_kinds": ["LIMIT"]})
    p = _plan(_run(tmp_path, "limit", book=limit_only))
    assert (p["decided_by"], p["reason_codes"], p["plan_id"]) == (
        "PRE_GATE", ["NO_VALID_BRACKET"], KR_LIMIT_ONLY_PLAN_ID)
    shadow = _plan(_run(tmp_path, "limit-off", live=C.LIVE_OFF, book=limit_only))
    assert shadow["plan_id"] == KR_SHADOW_PLAN_ID
    assert shadow["shadow"]["entry"]["kind"] == "BUY_STOP_LIMIT"


def test_live_entry_exit_at_close_false_is_next_open(tmp_path):
    """Break: stop passing the book's exit_at_close into the bracket -- a book that cannot
    trade the closing auction would get a CLOSING_AUCTION time exit."""
    proc = _run(tmp_path, "next-open", book=book_json(capabilities={"exit_at_close": False}))
    p = _plan(proc)
    assert (p["action"], p["plan_id"]) == ("ENTER", KR_NEXT_OPEN_ENTER_PLAN_ID)
    assert p["exit_rules"]["time_exit_execution"] == "NEXT_OPEN"
    assert _record(proc)["bracket_for_eval"]["exit_rules"]["time_exit_execution"] == "NEXT_OPEN"


def test_live_entry_requires_a_book(tmp_path):
    """Break: relax the realtime book requirement -- an executable run would size without a
    sleeve (gates.pregate skips the sleeve rules without a book)."""
    proc = _run(tmp_path, "no-book", book="")
    assert (proc.rc, proc.stdout) == (3, "")
    assert proc.input_error_codes() == ["BOOK_MISSING"]
    assert not (tmp_path / "no-book" / "results").exists() or not any(
        p.is_file() for p in (tmp_path / "no-book" / "results").rglob("*"))
