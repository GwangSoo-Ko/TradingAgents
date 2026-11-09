"""P3-03: the entry-plan lookup over one store parse (spec §2.3, rulings R-05, R-06).

The manage runner (P3-12) finds the stored ENTER of a position with ``StoreView.entry_plan`` on
its one parse of the operational store, and ``run_manage`` reuses that view (F7). The rule is
HEAD's (the first plan record whose emitted plan is the entry plan, any variant) plus one guard:
a record whose ``plan`` is not an object is skipped, never a crash.
"""

from __future__ import annotations

import json

from tests.swing._eval_samples import count_store_parses
from tests.swing._llm_states import (
    GOLDEN_NOW,
    KR_CRITIC_REJECT_PLAN_ID,
    KR_ENTER_PLAN_ID,
    KR_PM_MISS_PLAN_ID,
    KR_SETUP_NONE_PLAN_ID,
    KR_SHADOW_PLAN_ID,
)
from tradingagents.swing import contract as C
from tradingagents.swing.store import StoreKey, SwingStore, plan_record

RUN_A = "a" * 32
RUN_B = "b" * 32
RUN_M = "c" * 32
MISSING_PLAN_ID = "sw1-" + "0" * 16
FIVE_PLAN_IDS = (KR_SHADOW_PLAN_ID, KR_SETUP_NONE_PLAN_ID, KR_PM_MISS_PLAN_ID,
                 KR_CRITIC_REJECT_PLAN_ID, KR_ENTER_PLAN_ID)


def _record(plan_id: str, *, run_id: str, mode: str = C.MODE_ENTRY,
            variant: str = C.VARIANT_STANDARD, signal_date: str = "2026-09-17",
            position_id: str | None = None) -> dict:
    """A claiming plan record whose emitted plan carries only the fields the lookup reads."""
    key = StoreKey("005930.KS", signal_date, mode, variant, position_id)
    payload = {"plan_id": plan_id, "mode": mode, "ticker": "005930.KS",
               "action": C.ACTION_ENTER, "signal_date": "2026-09-17",
               "trade_date": "2026-09-17"}
    return plan_record(key=key, payload=payload, claims_key=True, run_id=run_id,
                       created_at=GOLDEN_NOW, report_path="r")


def test_entry_plan_is_the_first_entry_record(tmp_path):
    """A manage record that carries the id is never the entry plan; the first entry record is,
    whatever its variant (the runner refuses another variant itself, ruling R-06)."""
    store = SwingStore(tmp_path / "s.jsonl")
    records = (
        _record(KR_ENTER_PLAN_ID, run_id=RUN_M, mode=C.MODE_MANAGE, signal_date="2026-09-22",
                position_id="swp-0002"),
        _record(KR_ENTER_PLAN_ID, run_id=RUN_A, variant=C.VARIANT_QUANT_ONLY),
        _record(KR_ENTER_PLAN_ID, run_id=RUN_B),
    )
    assert [store.append_plan(record) for record in records] == [True, True, True]
    assert store.entry_plan(KR_ENTER_PLAN_ID)["run_id"] == RUN_A
    assert store.view().entry_plan(KR_ENTER_PLAN_ID)["run_id"] == RUN_A
    assert store.entry_plan(MISSING_PLAN_ID) is None
    assert store.view().entry_plan(MISSING_PLAN_ID) is None


def test_entry_plan_skips_malformed_records(tmp_path):
    """A hand-edited record whose ``plan`` is a list or null is skipped; HEAD raised
    ``AttributeError`` on the list, which inside the runner's lookup would be rc 1, not rc 3."""
    path = tmp_path / "s.jsonl"
    lines = ['{"type":"plan","plan":["x"]}', '{"type":"plan","plan":null}',
             json.dumps(_record(KR_ENTER_PLAN_ID, run_id=RUN_A), ensure_ascii=False)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store = SwingStore(path)
    assert store.entry_plan(KR_ENTER_PLAN_ID)["run_id"] == RUN_A
    assert store.view().entry_plan(KR_ENTER_PLAN_ID)["run_id"] == RUN_A


def test_entry_plan_reads_a_given_view_without_parsing(tmp_path, monkeypatch):
    """With ``view=`` the lookup parses nothing more (F7: one parse per store file per run)."""
    store = SwingStore(tmp_path / "s.jsonl")
    for day, plan_id in enumerate(FIVE_PLAN_IDS, start=11):
        assert store.append_plan(_record(plan_id, run_id=RUN_A, signal_date=f"2026-09-{day}"))
    parsed = count_store_parses(monkeypatch)
    view = store.view()
    assert parsed.records == 5
    found = store.entry_plan(KR_ENTER_PLAN_ID, view=view)
    assert found["key"]["signal_date"] == "2026-09-15"
    assert parsed.records == 5
    assert store.entry_plan(KR_ENTER_PLAN_ID) == found  # no view: one more read of the file
    assert parsed.records == 10


def test_entry_plan_of_a_missing_file_creates_nothing(tmp_path):
    """A missing store is an empty view: no plan, and neither the file nor a lock is created."""
    path = tmp_path / "s.jsonl"
    assert SwingStore(path).entry_plan(KR_ENTER_PLAN_ID) is None
    assert SwingStore(path).view().entry_plan(KR_ENTER_PLAN_ID) is None
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []
