"""P1-16: claims, variants, outcomes, pending, two-process flock, track record (§6.2–§6.4)."""

from __future__ import annotations

import json
import multiprocessing
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.swing._eval_samples import count_store_parses
from tradingagents.swing.store import (
    StoreInvariantError,
    StoreKey,
    StoreView,
    SwingStore,
    outcome_record,
    plan_record,
)

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"


def _pid(n: int) -> str:
    return f"sw1-{n:016x}"


def _bracket(bracket_id: str = "B1", setup: str = "BREAKOUT") -> dict:
    return {"bracket_id": bracket_id, "setup": setup}


def _plan(
    n: int, *, trade_date: str = "2026-09-17", shadow: bool = True, degraded: bool = False
) -> dict:
    """A minimal emitted-plan stand-in: the store reads only these fields."""
    return {
        "plan_id": _pid(n),
        "mode": "entry",
        "action": "NO_TRADE",
        "trade_date": trade_date,
        "degraded": degraded,
        "reason_codes": ["ENTRY_DISABLED"] if shadow else ["NO_SETUP"],
        "shadow": _bracket() if shadow else None,
    }


def _record(
    n: int,
    *,
    ticker: str = "005930.KS",
    signal: str = "2026-09-17",
    variant: str = "standard",
    eval_source: str | None = "SHADOW",
    claims: bool = True,
    setup: str = "BREAKOUT",
    bracket: bool = True,
    degraded: bool = False,
) -> dict:
    key = StoreKey(ticker, signal, "entry", variant)
    return plan_record(
        key=key,
        payload=_plan(n, degraded=degraded),
        claims_key=claims,
        run_id=RUN_ID,
        created_at=NOW,
        report_path=Path("/r/complete_report.md"),
        bracket_for_eval=_bracket(setup=setup) if bracket else None,
        eval_source=eval_source,
    )


def _result(
    exit_class: str, planned_r: float, sessions: int, exit_date: str, *, ambiguous: bool = False
) -> dict:
    return {
        "status": "SETTLED",
        "exit_class": exit_class,
        "planned_r": planned_r,
        "sessions_held": sessions,
        "exit_date": exit_date,
        "ambiguous": ambiguous,
    }


def _outcome(n: int, result: dict) -> dict:
    return outcome_record(
        plan_id=_pid(n), result=result, settle_run_id=RUN_ID, as_of=NOW, created_at=NOW
    )


def test_outcome_record_shape():
    rec = _outcome(1, {"status": "SETTLED"})
    assert rec == {
        "type": "outcome",
        "v": 1,
        "plan_id": _pid(1),
        "settle_run_id": RUN_ID,
        "as_of": "2026-09-17T23:00:00+09:00",
        "created_at": "2026-09-17T23:00:00+09:00",
        "result": {"status": "SETTLED"},
    }


def test_variants_do_not_replay_each_other(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    assert store.append_plan(_record(1, variant="quant_only")) is True
    assert store.claimed(StoreKey("005930.KS", "2026-09-17", "entry", "standard")) is None
    assert store.append_plan(_record(2, variant="standard")) is True
    assert store.claimed(StoreKey("005930.KS", "2026-09-17", "entry", "quant_only"))["plan"][
        "plan_id"
    ] == _pid(1)
    assert store.claimed(StoreKey("005930.KS", "2026-09-17", "entry", "standard"))["plan"][
        "plan_id"
    ] == _pid(2)


def test_degraded_shadow_claims_and_has_one_target(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    assert store.append_plan(_record(1, degraded=True)) is True
    assert store.append_plan(_record(2, degraded=True)) is False
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [_pid(1)]


def test_outcomes_are_append_only(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    store.append_plan(_record(1))
    store.append_plan(_record(2, ticker="000660.KS"))
    store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.1, 4, "2026-09-23")))
    with pytest.raises(StoreInvariantError):
        store.append_outcome(_pid(1), _outcome(1, _result("STOP", -1.0, 2, "2026-09-21")))
    with pytest.raises(StoreInvariantError):
        store.append_outcome(_pid(2), _outcome(1, _result("STOP", -1.0, 2, "2026-09-21")))
    assert store.outcomes()[_pid(1)]["result"]["exit_class"] == "TARGET"
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [_pid(2)]
    assert sum(1 for r in store.iter_records() if r["type"] == "outcome") == 1


def test_pending_needs_claim_and_bracket(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    store.append_plan(_record(1, claims=False, bracket=False, eval_source=None))
    store.append_plan(_record(2, ticker="000660.KS", bracket=False, eval_source=None))
    store.append_plan(_record(3, ticker="035420.KS"))
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [_pid(3)]


def test_entry_plan_lookup(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    store.append_plan(_record(7))
    assert store.entry_plan(_pid(7))["key"]["ticker"] == "005930.KS"
    assert store.entry_plan(_pid(8)) is None
    assert [r["plan"]["plan_id"] for r in store.plan_records()] == [_pid(7)]


def _claim_worker(path: str, barrier, results) -> None:
    barrier.wait()
    results.put(SwingStore(Path(path)).append_plan(_record(1)))


def test_two_processes_flock(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    path = str(tmp_path / "s.jsonl")
    procs = [ctx.Process(target=_claim_worker, args=(path, barrier, results)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    assert sorted(results.get(timeout=10) for _ in procs) == [False, True]
    assert sum(1 for r in SwingStore(Path(path)).iter_records() if r.get("claims_key")) == 1


def test_torn_line_between_records(tmp_path):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    store.append_plan(_record(1))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"type": "pl\n')
    store.append_plan(_record(2, ticker="000660.KS"))
    store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16")))
    assert [r["plan"]["plan_id"] for r in store.plan_records()] == [_pid(1), _pid(2)]
    assert list(store.outcomes()) == [_pid(1)]
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [_pid(2)]
    assert store.entry_plan(_pid(2)) is not None
    assert "n=1 settled" in store.track_record(as_of=NOW, ticker="005930.KS")


def test_outcome_after_torn_tail(tmp_path):
    """A torn last line (writer killed mid-line) must not swallow the next outcome."""
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    store.append_plan(_record(1))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"type":"outcome","v":1,"mo')  # no newline: the tail is torn
    store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16")))
    assert list(store.outcomes()) == [_pid(1)]
    assert store.pending_for_settlement() == []
    with pytest.raises(StoreInvariantError):
        store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16")))


EMPTY_TRACK_RECORD = "\n".join(
    [
        "SWING TRACK RECORD (code-computed from simulated plan outcomes settled by 2026-09-17; "
        "small samples are noise):",
        "- BREAKOUT: n=0 settled",
        "- PULLBACK: n=0 settled",
        "- This ticker, last 3: none",
        "QUANT-ONLY BASELINE (same rules, no LLM review; not decisions of this desk):",
        "- BREAKOUT: n=0 settled",
        "- PULLBACK: n=0 settled",
    ]
)


def test_track_record_scope_and_format(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    assert store.track_record(as_of=NOW, ticker="005930.KS") == EMPTY_TRACK_RECORD
    store.append_plan(_record(1, signal="2026-09-10", eval_source="ENTER"))
    store.append_plan(_record(2, signal="2026-09-03", eval_source="SHADOW", degraded=True))
    store.append_plan(_record(3, signal="2026-09-04", eval_source="COUNTERFACTUAL"))
    store.append_plan(_record(4, signal="2026-09-10", variant="quant_only"))
    store.append_plan(_record(5, signal="2026-09-15", eval_source="ENTER"))
    store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.10, 4, "2026-09-16")))
    store.append_outcome(_pid(2), _outcome(2, _result("STOP", -1.00, 2, "2026-09-07")))
    store.append_outcome(_pid(3), _outcome(3, _result("TARGET", 2.00, 3, "2026-09-09")))
    store.append_outcome(_pid(4), _outcome(4, _result("NO_FILL", 0.0, 0, "2026-09-11")))
    store.append_outcome(_pid(5), _outcome(5, _result("TARGET", 2.50, 3, "2026-09-21")))
    assert store.track_record(as_of=NOW, ticker="005930.KS") == "\n".join(
        [
            "SWING TRACK RECORD (code-computed from simulated plan outcomes settled by "
            "2026-09-17; small samples are noise):",
            "- BREAKOUT: n=2 settled (2 filled, 1 executed) — win 50%, expectancy +1.05R per "
            "filled plan, +1.05R per plan, time-stop 0%, ambiguous 0",
            "- PULLBACK: n=0 settled",
            "- This ticker, last 3: 2026-09-10 BREAKOUT B1 TARGET +3.10R in 4 sessions; "
            "2026-09-03 BREAKOUT B1 STOP -1.00R in 2 sessions",
            "QUANT-ONLY BASELINE (same rules, no LLM review; not decisions of this desk):",
            "- BREAKOUT: n=1 settled (0 filled) — win n/a, expectancy n/a per filled plan, "
            "+0.00R per plan, time-stop n/a, ambiguous 0",
            "- PULLBACK: n=0 settled",
        ]
    )
    assert "This ticker, last 3: none" in store.track_record(as_of=NOW, ticker="000660.KS")


def test_track_record_rates_and_ambiguity(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    rows = [
        ("TIME_STOP", 0.4, False),
        ("STOP", -1.0, True),
        ("TARGET", 2.5, False),
        ("CANCEL_GAP_UP", 0.0, False),
    ]
    for n, (cls, r, amb) in enumerate(rows, 1):
        store.append_plan(_record(n, ticker=f"00{n}000.KS", setup="PULLBACK"))
        store.append_outcome(_pid(n), _outcome(n, _result(cls, r, 3, "2026-09-16", ambiguous=amb)))
    line = store.track_record(as_of=NOW, ticker="X").splitlines()[2]
    assert line == (
        "- PULLBACK: n=4 settled (3 filled, 0 executed) — win 67%, expectancy +0.63R per "
        "filled plan, +0.48R per plan, time-stop 33%, ambiguous 1"
    )


def test_unsettled_and_void_outcomes_are_not_counted(tmp_path):
    store = SwingStore(tmp_path / "s.jsonl")
    store.append_plan(_record(1))
    store.append_outcome(
        _pid(1),
        _outcome(
            1,
            {
                "status": "VOID",
                "exit_class": "VOID_CORP_ACTION",
                "exit_date": None,
                "planned_r": None,
            },
        ),
    )
    assert store.track_record(as_of=NOW, ticker="005930.KS") == EMPTY_TRACK_RECORD
    assert store.pending_for_settlement() == []


# --- F7: one parse per run (StoreView) ----------------------------------------------------------

KEY = StoreKey("005930.KS", "2026-09-17", "entry", "standard")  # the key every _record(n) claims


def _rival(n: int, run_id: str) -> dict:
    record = _record(n)
    record["run_id"] = run_id
    return record


def _line(record: dict) -> str:
    """One record exactly as the store writes it, without the newline."""
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_view_matches_the_full_reads(tmp_path):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    assert store.view() == StoreView(path, [], 0, None)  # a missing file is an empty view
    store.append_plan(_record(1))
    store.append_plan(_record(2, ticker="000660.KS"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"type": "pl\n')  # a torn line between records
    store.append_plan(_record(3, ticker="035420.KS", eval_source="ENTER"))
    store.append_outcome(_pid(1), _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16")))
    v = store.view()
    assert len(v.records) == 4 and v.offset == path.stat().st_size
    assert v.ident == (path.stat().st_dev, path.stat().st_ino)
    assert v.plan_records() == store.plan_records()
    assert v.outcomes() == store.outcomes()
    unclaimed = StoreKey("005930.KS", "2026-09-17", "entry", "quant_only")
    assert store.claimed(KEY) is not None
    assert v.claimed(KEY) == store.claimed(KEY)
    assert v.claimed(unclaimed) is None and store.claimed(unclaimed) is None
    assert store.claimed(KEY, view=v) is v.claimed(KEY)
    assert v.pending_for_settlement() == store.pending_for_settlement()
    assert [r["plan"]["plan_id"] for r in v.pending_for_settlement()] == [_pid(2), _pid(3)]
    assert store.pending_for_settlement(view=v) == v.pending_for_settlement()
    assert store.track_record(as_of=NOW, ticker="005930.KS", view=v) == store.track_record(
        as_of=NOW, ticker="005930.KS"
    )


def test_view_append_rechecks_only_the_tail(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    for n in range(1, 21):
        assert store.append_plan(_record(n, ticker=f"{n:06d}.KS")) is True
    v = store.view()
    assert len(v.records) == 20
    assert SwingStore(path).append_plan(_rival(21, "b" * 32)) is True  # another writer claims KEY
    parsed = count_store_parses(monkeypatch)
    assert store.append_plan(_rival(22, "c" * 32), view=v) is False
    assert parsed.records == 1  # only the other writer's line was parsed under the lock
    assert v.claimed(KEY)["run_id"] == "b" * 32
    assert len(v.records) == 21 and v.offset == path.stat().st_size


def test_view_append_keeps_the_view_current(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    v = store.view()
    parsed = count_store_parses(monkeypatch)
    first = _record(1)
    outcome = _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16"))
    assert store.append_plan(first, view=v) is True
    store.append_outcome(_pid(1), outcome, view=v)
    assert v.records[-2:] == [first, outcome]
    assert v.offset == path.stat().st_size
    assert v.ident == (path.stat().st_dev, path.stat().st_ino)
    assert store.append_plan(_record(2, ticker="000660.KS"), view=v) is True
    assert parsed.records == 0  # the view already held every line: nothing was parsed
    assert store.append_plan(_rival(3, "d" * 32), view=v) is False  # KEY is claimed by first
    with pytest.raises(StoreInvariantError):
        store.append_outcome(_pid(1), outcome, view=v)
    assert parsed.records == 0
    assert store.view() == v


def test_view_reloads_after_replacement(tmp_path):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    for n in range(1, 4):
        store.append_plan(_record(n, ticker=f"{n:06d}.KS"))
    v = store.view()
    shorter = SwingStore(tmp_path / "shorter.jsonl")
    holder = _rival(9, "e" * 32)
    shorter.append_plan(holder)
    os.replace(shorter.path, path)
    assert path.stat().st_size < v.offset
    assert store.append_plan(_rival(10, "f" * 32), view=v) is False
    assert v.records == [holder] and v.claimed(KEY)["run_id"] == "e" * 32
    # A longer replacement: its new inode and its changed last bytes both catch it.
    longer = SwingStore(tmp_path / "longer.jsonl")
    for n in range(11, 16):
        longer.append_plan(_record(n, ticker=f"{n:06d}.KS"))
    os.replace(longer.path, path)
    assert path.stat().st_size > v.offset
    assert store.append_plan(_record(16), view=v) is True  # the new file has no claim for KEY
    assert [r["plan"]["plan_id"] for r in v.records] == [_pid(n) for n in range(11, 17)]
    assert store.view() == v


def test_view_reloads_after_a_same_tail_replacement(tmp_path):
    """Final review M9: a replacement with the same size and the same last 4 KiB before the
    view's offset, whose earlier claim line changed, is caught only by its new
    ``(st_dev, st_ino)``. Break: drop the inode re-check -- the stale view still holds KEY's
    claim, so a new claim the file allows is refused (and the converse writes a second claim)."""
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    store.append_plan(_record(1))  # the first line claims KEY
    for n in range(2, 40):
        store.append_plan(_record(n, ticker=f"{n:06d}.KS"))
    v = store.view()
    assert v.claimed(KEY) is not None and v.offset > 2 * 4096
    data = path.read_bytes()
    first_end = data.index(b"\n") + 1
    assert data[:first_end].count(b'"005930.KS"') == 1
    moved = data[:first_end].replace(b'"005930.KS"', b'"005935.KS"') + data[first_end:]
    assert len(moved) == len(data) and moved[-4096:] == data[-4096:]
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(moved)
    os.replace(copy, path)
    assert path.stat().st_size == v.offset and path.stat().st_ino != v.ident[1]
    assert store.append_plan(_rival(40, "f" * 32), view=v) is True  # the file has no KEY claim
    assert v.claimed(KEY)["run_id"] == "f" * 32
    assert store.view() == v


def test_unencodable_model_text_is_stored_exactly(tmp_path):
    """Final review M1: a lone surrogate in the PM thesis cannot be written as UTF-8. The store
    line carries it as its JSON escape, so the append never raises and a re-read returns the
    same string. Break: write the raw line -- UnicodeEncodeError, nothing claimed, rc 1."""
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    record = _record(1)
    record["pm_thesis"] = "ok \ud800 bad \u2028 한국어"
    v = store.view()
    assert store.append_plan(record, view=v) is True
    raw = path.read_bytes()
    assert b"\\ud800" in raw and "한국어".encode() in raw  # non-ASCII text stays as is
    raw.decode("utf-8")  # strict: valid UTF-8
    [stored] = list(SwingStore(path).iter_records())
    assert stored["pm_thesis"] == record["pm_thesis"] and v.records == [stored]
    store.append_outcome(_pid(1), _outcome(1, {"status": "SETTLED", "note": "\udcff"}), view=v)
    assert SwingStore(path).outcomes()[_pid(1)]["result"]["note"] == "\udcff"


def test_view_reloads_after_an_in_place_rewrite(tmp_path):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    for n in range(1, 3):
        store.append_plan(_record(n, ticker=f"{n:06d}.KS"))
    v = store.view()
    backup = SwingStore(tmp_path / "backup.jsonl")
    holder = _rival(5, "e" * 32)
    backup.append_plan(holder)  # the backup's first line claims KEY
    for n in range(6, 12):
        backup.append_plan(_record(n, ticker=f"{n:06d}.KS"))
    inode = path.stat().st_ino
    path.write_bytes(backup.path.read_bytes())  # restored in place (cp): same inode, longer
    assert path.stat().st_ino == inode and path.stat().st_size > v.offset
    assert store.append_plan(_rival(20, "c" * 32), view=v) is False
    assert v.claimed(KEY) == holder
    assert v.records == list(backup.iter_records())
    assert store.view() == v


def test_view_append_sees_a_record_without_its_newline(tmp_path):
    """A complete last line whose newline never reached the disk: P1's text-mode read parses it,
    so the refresh under the flock parses it too — no second claim, no second outcome."""
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    first = _record(1)
    path.write_text(_line(first), encoding="utf-8")
    v = store.view()
    assert v.records == [] and v.offset == 0  # outside the lock it may be a half-written line
    assert store.claimed(KEY) == first
    assert store.append_plan(_rival(2, "c" * 32), view=v) is False
    assert v.claimed(KEY) == first and v.offset == path.stat().st_size
    outcome = _outcome(1, _result("TARGET", 3.1, 4, "2026-09-16"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n" + _line(outcome))  # its outcome, again without the newline
    with pytest.raises(StoreInvariantError):
        store.append_outcome(_pid(1), outcome, view=v)
    assert store.append_plan(_record(3, ticker="000660.KS"), view=v) is True
    assert v.records == list(store.iter_records()) and len(v.records) == 3
    assert store.view() == v


def test_view_splits_on_newline_only(tmp_path):
    path = tmp_path / "s.jsonl"
    store = SwingStore(path)
    thesis = "line still the same line"
    assert store.append_plan({**_record(1), "pm_thesis": thesis}) is True
    text = path.read_text(encoding="utf-8")
    assert " " in text and len(text.splitlines()) == 2  # splitlines() would cut the record
    [only] = store.view().records
    assert only["pm_thesis"] == thesis
