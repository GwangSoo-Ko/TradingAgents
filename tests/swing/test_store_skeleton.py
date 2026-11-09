"""Swing store skeleton: paths, append/read, torn lines, claim rule, invariant, timeout record (§6.2)."""

from __future__ import annotations

import ast
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tradingagents.swing import contract as C, store
from tradingagents.swing.store import StoreInvariantError, StoreKey, SwingStore

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
KEY = StoreKey("005930.KS", "2026-09-17", C.MODE_ENTRY, C.VARIANT_STANDARD)
STORE_PY = Path(store.__file__)


def _payload(action=C.ACTION_REVIEW, *, mode=C.MODE_ENTRY, degraded=True, shadow=None,
             reason_codes=(C.PIPELINE_NOT_READY,)) -> dict:
    return {"mode": mode, "action": action, "degraded": degraded, "shadow": shadow,
            "reason_codes": list(reason_codes), "plan_id": "sw1-0123456789abcdef"}


def _record(*, key=KEY, claims_key=False, bracket_for_eval=None, run_id=RUN_ID, payload=None):
    return store.plan_record(key=key, payload=payload or _payload(), claims_key=claims_key,
                             run_id=run_id, created_at=GOLDEN_NOW,
                             report_path="/r/swing/reports/x/complete_report.md",
                             bracket_for_eval=bracket_for_eval)


def test_store_path_for_variants(tmp_path):
    root = tmp_path / "swing"
    operational = root / "store" / "swing_store.jsonl"
    nonrealtime = root / "store" / "nonrealtime.jsonl"
    assert store.store_path_for(root, C.RunFlags(C.LIVE_OFF)) == operational
    assert store.store_path_for(root, C.RunFlags(C.LIVE_OFF, quant_only=True)) == operational
    assert store.store_path_for(root, C.RunFlags(C.LIVE_OFF, dev=True)) == nonrealtime
    assert store.store_path_for(root, C.RunFlags(C.LIVE_OFF, historical=True)) == nonrealtime
    assert store.store_path_for(root, C.RunFlags(C.LIVE_OFF, dev=True, quant_only=True)) == nonrealtime
    assert store.operational_store_path(root) == operational


def test_store_key_round_trip_and_validation():
    manage = StoreKey("247540.KQ", "2026-09-17", C.MODE_MANAGE, C.VARIANT_STANDARD, "swp-0001")
    for key in (KEY, manage):
        assert StoreKey.from_json(key.to_json()) == key
    assert KEY.to_json() == {"ticker": "005930.KS", "signal_date": "2026-09-17", "mode": "entry",
                             "variant": "standard", "position_id": None}
    for bad in ({"mode": "settle"}, {"variant": "dev"}, {"signal_date": "20260917"},
                {"position_id": "swp-0001"}):
        with pytest.raises(ValueError):
            StoreKey(**{**KEY.__dict__, **bad})
    with pytest.raises(ValueError):
        StoreKey("247540.KQ", "2026-09-17", C.MODE_MANAGE, C.VARIANT_STANDARD)


def test_append_and_iter_round_trip(tmp_path):
    s = SwingStore(tmp_path / "store" / "swing_store.jsonl")
    first, second = _record(run_id="a" * 32), _record(run_id="b" * 32)
    assert s.append_plan(first) is True
    assert s.append_plan(second) is True
    assert list(s.iter_records()) == [first, second]
    raw = s.path.read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 2
    assert (tmp_path / "store" / "swing_store.jsonl.lock").exists()


def test_iter_records_of_a_missing_file_is_empty(tmp_path):
    assert list(SwingStore(tmp_path / "none.jsonl").iter_records()) == []


def test_torn_and_blank_lines_are_skipped(tmp_path):
    path = tmp_path / "swing_store.jsonl"
    good = json.dumps(_record(run_id="a" * 32))
    other = json.dumps(_record(run_id="b" * 32))
    torn_utf8 = '{"pm_thesis": "삼성'.encode()[:-1]          # cut inside a multi-byte char
    path.write_bytes(b"\n".join([good.encode(), b"", b'{"type": "pl', torn_utf8, b"[1]",
                                 b"NaN", other.encode()]) + b"\n")
    assert [r["run_id"] for r in SwingStore(path).iter_records()] == ["a" * 32, "b" * 32]


def test_append_after_a_torn_tail_starts_a_new_line(tmp_path):
    path = tmp_path / "swing_store.jsonl"
    path.write_text(json.dumps(_record(run_id="a" * 32)) + '\n{"type": "pl', encoding="utf-8")
    s = SwingStore(path)
    assert s.append_plan(_record(run_id="b" * 32)) is True
    assert [r["run_id"] for r in s.iter_records()] == ["a" * 32, "b" * 32]


def test_append_plan_refuses_bracket_without_claim(tmp_path):
    s = SwingStore(tmp_path / "swing_store.jsonl")
    s.append_plan(_record())
    before = s.path.read_bytes()
    with pytest.raises(StoreInvariantError):
        s.append_plan(_record(bracket_for_eval={"bracket_id": "B1"}, claims_key=False))
    with pytest.raises(StoreInvariantError):
        s.append_plan({**_record(), "type": "outcome"})
    assert s.path.read_bytes() == before


def test_claim_lookup_and_refusal(tmp_path):
    s = SwingStore(tmp_path / "swing_store.jsonl")
    first = _record(claims_key=True, run_id="a" * 32)
    assert s.append_plan(first) is True
    assert s.append_plan(_record(claims_key=True, run_id="b" * 32)) is False
    assert s.claimed(KEY) == first
    assert s.append_plan(_record(claims_key=False, run_id="c" * 32)) is True
    assert [r["run_id"] for r in s.iter_records()] == ["a" * 32, "c" * 32]
    other = StoreKey("005930.KS", "2026-09-17", C.MODE_ENTRY, C.VARIANT_QUANT_ONLY)
    assert s.claimed(other) is None


@pytest.mark.parametrize("payload,expected", [
    (_payload(C.ACTION_ENTER, degraded=False, reason_codes=()), True),
    (_payload(C.ACTION_ENTER, degraded=True, reason_codes=()), True),
    (_payload(C.ACTION_NO_TRADE, degraded=True, shadow={"bracket_id": "B1"},
              reason_codes=(C.ENTRY_DISABLED,)), True),
    (_payload(C.ACTION_NO_TRADE, degraded=False, reason_codes=(C.NO_SETUP,)), True),
    (_payload(C.ACTION_NO_TRADE, degraded=True, reason_codes=(C.DATA_STALE,)), False),
    (_payload(C.ACTION_REVIEW, degraded=True), False),
    (_payload(C.ACTION_NO_TRADE, degraded=False, reason_codes=(C.ALREADY_DECIDED,)), False),
    (_payload(C.ACTION_EXIT, mode=C.MODE_MANAGE, degraded=False,
              reason_codes=(C.STOP_BREACHED,)), True),
    (_payload(C.ACTION_TIGHTEN_STOP, mode=C.MODE_MANAGE, degraded=False,
              reason_codes=(C.REVIEW_PROTECT_GAIN,)), True),
    (_payload(C.ACTION_TAKE_PARTIAL, mode=C.MODE_MANAGE, degraded=False,
              reason_codes=(C.REVIEW_STALLING_BELOW_RESISTANCE,)), True),
    (_payload(C.ACTION_HOLD, mode=C.MODE_MANAGE, degraded=False, reason_codes=(C.NO_CHANGE,)), True),
    (_payload(C.ACTION_HOLD, mode=C.MODE_MANAGE, degraded=True, reason_codes=(C.NO_CHANGE,)), False),
    (_payload(C.ACTION_REVIEW, mode=C.MODE_MANAGE, degraded=True), False),
    (_payload(C.ACTION_REVIEW, mode=C.MODE_MANAGE, degraded=False,
              reason_codes=(C.ALREADY_DECIDED,)), False),
])
def test_claims_key_rule_table(payload, expected):
    assert store.claims_key_for(payload) is expected


def test_plan_record_shape():
    record = _record()
    assert record["type"] == "plan" and record["v"] == 1
    assert record["key"] == KEY.to_json()
    assert record["created_at"] == "2026-09-17T23:00:00+09:00"
    assert record["llm"] == {"requests": 0, "misses": []}
    assert record["bracket_for_eval"] is None and record["eval_source"] is None
    assert record["pm_memo"] is None and record["recommendations"] is None
    assert record["kr_bars"] is None  # P4B-2 (P-12): the KR-bars summary, None when absent
    audit = {"path": "NAVER_VERIFIED", "detail": "", "corrections": {"OFF_TICK": 1},
             "corrected": 1, "recent": [], "unverified": [], "events": [], "base_price": 71200}
    with_audit = store.plan_record(key=KEY, payload=_payload(), claims_key=False, run_id=RUN_ID,
                                   created_at=GOLDEN_NOW, report_path="/x", kr_bars=audit)
    assert with_audit["kr_bars"] == audit and with_audit["v"] == 1
    json.dumps(with_audit, allow_nan=False)  # the store line refuses NaN (store._record_line)
    with pytest.raises(ValueError):
        store.plan_record(key=KEY, payload=_payload(), claims_key=True, run_id=RUN_ID,
                          created_at=GOLDEN_NOW, report_path="/x", eval_source="PM")


def test_timeout_record_single_unlocked_append(tmp_path, monkeypatch):
    path = tmp_path / "swing_store.jsonl"
    path.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    before = path.read_bytes()
    record = store.timeout_record(run_id=RUN_ID, mode=C.MODE_ENTRY, ticker="005930.KS",
                                  at=GOLDEN_NOW)
    calls = []
    real_write = os.write

    def spy(fd, data):
        calls.append(data)
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", spy)
    store.append_timeout_record(path, record)
    monkeypatch.undo()
    assert len(calls) == 1
    added = path.read_bytes()[len(before):]
    assert added == calls[0] and added.startswith(b"\n") and added.endswith(b"\n")
    assert len(added) <= store.TIMEOUT_RECORD_MAX_BYTES
    assert json.loads(added) == {"type": "timeout", "v": 1, "run_id": RUN_ID, "mode": "entry",
                                 "ticker": "005930.KS", "at": "2026-09-17T23:00:00+09:00"}
    assert [r["type"] for r in SwingStore(path).iter_records()] == ["plan", "timeout"]


def test_timeout_record_never_creates_the_store(tmp_path):
    missing = tmp_path / "store" / "swing_store.jsonl"
    store.append_timeout_record(missing, {"type": "timeout"})
    assert not missing.exists() and not missing.parent.exists()


def test_timeout_record_ignores_a_held_lock(tmp_path):
    import fcntl

    path = tmp_path / "swing_store.jsonl"
    path.write_text("", encoding="utf-8")
    with open(str(path) + ".lock", "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        worker = threading.Thread(target=store.append_timeout_record,
                                  args=(path, {"type": "timeout", "v": 1}))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    assert path.read_bytes() == b'\n{"type":"timeout","v":1}\n'


def test_oversized_timeout_record_is_dropped(tmp_path):
    path = tmp_path / "swing_store.jsonl"
    path.write_text("", encoding="utf-8")
    store.append_timeout_record(path, {"type": "timeout", "pad": "x" * 5000})
    assert path.read_bytes() == b""


def test_fcntl_is_imported_lazily():
    tree = ast.parse(STORE_PY.read_text(encoding="utf-8"))
    top_level = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {a.name for n in top_level for a in n.names} | {
        n.module for n in top_level if isinstance(n, ast.ImportFrom)}
    assert "fcntl" not in names
