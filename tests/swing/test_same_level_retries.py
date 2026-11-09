"""P4B1-04: the same-level retry history in the track_record section (design §5.5, ruling R8).

The rows come from ``store.prior_entry_plans`` over the store view the track record reads; the
block is rendered by ``brief.same_level_retries`` and appended to the track-record text.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from datetime import datetime

from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing.test_brief import _kr
from tests.swing.test_entry_run import _entry, _graph
from tradingagents.swing.quant import brief
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.store import StoreKey, outcome_record, plan_record, prior_entry_plans

KR = "005930.KS"
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
SETTLE_RUN = "00112233445566778899aabbccddeeff"
SETTLED_BY = datetime(2026, 9, 16, 21, 30, tzinfo=KST)
BO = {"bracket_id": "B1", "setup": "BREAKOUT",
      "entry": {"kind": "BUY_STOP_LIMIT", "trigger_price": 72400, "limit_price": 73000}}
PB_LIMIT = {"bracket_id": "B2", "setup": "PULLBACK",
            "entry": {"kind": "LIMIT", "trigger_price": None, "limit_price": 70500}}
_PLAN_NUMBERS = itertools.count(1)


def _plan(day, action, decided_by, codes, *, shadow=False, eval_source=None, bracket=BO,
          claims=True, ticker=KR, variant="standard") -> dict:
    """A plan record of an earlier entry run; plan ids ``sw1-{n:016x}`` in creation order."""
    plan_id = f"sw1-{next(_PLAN_NUMBERS):016x}"
    payload = {
        "plan_id": plan_id, "mode": "entry", "ticker": ticker, "signal_date": day,
        "action": action, "decided_by": decided_by, "reason_codes": list(codes),
        "degraded": False,
        "shadow": {"pm_decision": "ENTER"} if shadow else None,
    }
    return plan_record(
        key=StoreKey(ticker, day, "entry", variant), payload=payload, claims_key=claims,
        run_id=RUN_ID, created_at=datetime.fromisoformat(f"{day}T23:00:00+09:00"),
        report_path=f"/reports/{plan_id}", bracket_for_eval=bracket, eval_source=eval_source)


def _outcome(record, *, recorded=SETTLED_BY, **result) -> dict:
    return outcome_record(plan_id=record["plan"]["plan_id"], result=result,
                          settle_run_id=SETTLE_RUN, as_of=recorded, created_at=recorded)


AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=KST)


def test_prior_entry_plans_selection():
    a = _plan("2026-09-15", "ENTER", "PM", [], eval_source="ENTER")
    b = _plan("2026-09-16", "NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"], shadow=True,
              eval_source="SHADOW", bracket=PB_LIMIT)
    c = _plan("2026-08-20", "NO_TRADE", "PM", ["PM_REGIME"], eval_source="COUNTERFACTUAL")
    j = _plan("2026-09-10", "ENTER", "PM", [], eval_source="ENTER")
    v = _plan("2026-08-21", "ENTER", "PM", [], eval_source="ENTER")
    left_out = [
        _plan("2026-08-19", "NO_TRADE", "PM", ["PM_REGIME"], eval_source="COUNTERFACTUAL"),
        _plan("2026-09-14", "REVIEW", "TRADER", ["TRADER_MISS"], claims=False),
        _plan("2026-09-11", "NO_TRADE", "PRE_GATE", ["NO_SETUP"], bracket=None),
        _plan("2026-09-15", "ENTER", "PM", [], eval_source="ENTER", ticker="000660.KS"),
        _plan("2026-09-15", "NO_TRADE", "QUANT_ONLY", ["QUANT_ONLY"], shadow=True,
              eval_source="SHADOW", variant="quant_only"),
        _plan("2026-09-17", "ENTER", "PM", [], eval_source="ENTER"),
        _plan("2026-09-14", "ENTER", "PM", [], eval_source="ENTER",
              bracket={"bracket_id": "B1", "setup": "BREAKOUT"}),          # unreadable: no entry
    ]
    records = [a, b, c, j, v, *left_out,
               _outcome(a, status="SETTLED", exit_class="TARGET", planned_r=1.2, sessions_held=2,
                        exit_date="2026-09-16"),
               _outcome(b, status="SETTLED", exit_class="STOP", planned_r=-1.0, sessions_held=1,
                        exit_date="2026-09-18"),
               _outcome(c, status="SETTLED", exit_class="TARGET", planned_r=2.0, sessions_held=3,
                        exit_date="2026-08-25"),
               _outcome(j, status="VOID", recorded=datetime(2026, 10, 5, 21, 30, tzinfo=KST)),
               _outcome(v, status="VOID")]
    rows = prior_entry_plans(records, ticker=KR, variant="standard", signal_date="2026-09-17",
                             as_of=AS_OF)
    assert [r["signal_date"] for r in rows] == ["2026-09-16", "2026-09-15", "2026-09-10",
                                                "2026-08-21", "2026-08-20"]
    assert rows[0]["outcome"] == {"status": "PENDING"}
    assert (rows[0]["entry_kind"], rows[0]["level"], rows[0]["shadow"]) == ("LIMIT", 70500, True)
    assert rows[1]["outcome"] == {"status": "SETTLED", "exit_class": "TARGET", "r": "+1.20R",
                                  "sessions_held": 2}
    assert rows[2]["outcome"] == {"status": "PENDING"}   # voided after tonight: not known yet
    assert rows[3]["outcome"] == {"status": "VOID"}
    assert rows[4]["outcome"] is None and rows[4]["eval_source"] == "COUNTERFACTUAL"
    assert rows[4]["decided_by"] == "PM" and rows[4]["reason_codes"] == ["PM_REGIME"]
    json.dumps(rows, allow_nan=False)


ROW = {"action": "NO_TRADE", "shadow": False, "decided_by": "PM", "reason_codes": ["PM_REGIME"],
       "eval_source": "COUNTERFACTUAL", "bracket_id": "B1", "setup": "BREAKOUT",
       "entry_kind": "BUY_STOP_LIMIT", "outcome": None}


def test_same_level_retries_filter_and_render():
    rows = [
        {**ROW, "signal_date": "2026-09-16", "action": "NO_TRADE", "shadow": True,
         "decided_by": "VALIDATOR", "reason_codes": ["ENTRY_DISABLED"], "eval_source": "SHADOW",
         "level": 72400, "outcome": {"status": "SETTLED", "exit_class": "TARGET", "r": "+1.20R",
                                     "sessions_held": 3}},
        {**ROW, "signal_date": "2026-09-15", "bracket_id": "B2", "level": 72950},
        {**ROW, "signal_date": "2026-09-14", "action": "ENTER", "reason_codes": [],
         "eval_source": "ENTER", "level": 71850, "outcome": {"status": "PENDING"}},
        {**ROW, "signal_date": "2026-09-11", "level": 73000},              # 600 > 0.25 x 2,200
        {**ROW, "signal_date": "2026-09-10", "setup": "PULLBACK", "level": 72400},
        {**ROW, "signal_date": "2026-09-09", "entry_kind": "LIMIT", "level": 72400},
    ]
    text = brief.same_level_retries(_kr(), rows)
    assert text == (
        "SAME-LEVEL RETRIES (code-computed: this ticker and variant, the same setup kind with an "
        "entry level within 0.25 ATR of tonight's, signal sessions in the last 20 weekdays; only "
        "plans with a scored bracket are listed -- entered, shadow, or a NO_TRADE scored as a "
        "counterfactual -- so gate refusals, degraded refusals and REVIEWs are not; outcomes "
        "only of plans that were taken, never counterfactuals; each row names its own entry "
        "level, tonight's are in the setup's parentheses):\n"
        "- S1 BREAKOUT (tonight: E1 trigger 72,400): 2026-09-16 SHADOW (VALIDATOR: "
        "ENTRY_DISABLED) B1 at trigger 72,400 TARGET +1.20R in 3 sessions; 2026-09-15 NO_TRADE "
        "(PM: PM_REGIME) B2 at trigger 72,950; 2026-09-14 ENTER (PM) B1 at trigger 71,850 "
        "pending")
    assert brief.same_level_retries(_kr(), []).endswith(
        "- S1 BREAKOUT (tonight: E1 trigger 72,400): none")
    assert brief.same_level_retries(dataclasses.replace(_kr(), setups=()), rows) is None
    out = brief.render_brief(_kr(), prior_plans=rows)["track_record"]
    assert out == "SWING TRACK RECORD (test)\n" + text


def test_same_level_retries_survive_degenerate_rows():
    q = _kr()
    pb = dataclasses.replace(q, setups=(dict(q.setups[0], kind="PULLBACK", entries=[
        {"label": "E1", "kind": "BUY_STOP_LIMIT", "trigger": 72200, "limit": 72800},
        {"label": "E2", "kind": "LIMIT", "trigger": None, "limit": 70500}]),))
    rows = [{**ROW, "signal_date": "2026-09-16", "setup": "PULLBACK", "entry_kind": "LIMIT",
             "level": 70600},
            {**ROW, "signal_date": "2026-09-15", "setup": "PULLBACK", "level": None}]
    assert brief.same_level_retries(pb, rows).splitlines()[1] == (
        "- S1 PULLBACK (tonight: E1 trigger 72,200; E2 limit 70,500): "
        "2026-09-16 NO_TRADE (PM: PM_REGIME) B1 at limit 70,600")
    nan_atr = dataclasses.replace(pb, levels={**pb.levels, "atr14": float("nan")})
    assert brief.same_level_retries(nan_atr, rows).splitlines()[1].endswith("): none")
    assert "SAME-LEVEL RETRIES" in brief.render_brief(nan_atr, prior_plans=rows)["track_record"]


def test_run_entry_reads_prior_plans_from_the_ops_store(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path)                      # tests/swing/test_entry_run.py helpers
    graph.ops_store.append_plan(_plan("2026-09-16", "NO_TRADE", "VALIDATOR",
                                      ["ENTRY_DISABLED"], shadow=True, eval_source="SHADOW"))
    r = _entry(graph)
    brief_md = (r.report_path.parent / "1_quant" / "brief.md").read_text(encoding="utf-8")
    assert "2026-09-16 SHADOW (VALIDATOR: ENTRY_DISABLED) B1 at trigger 72,400 pending" in brief_md


def test_retry_rows_name_their_own_entry_level():
    """P4B1-13a: each row carries its own entry level; the setup line's levels are tonight's."""
    q = _kr()
    rows = [{**ROW, "signal_date": "2026-09-07", "action": "NO_TRADE", "shadow": True,
             "decided_by": "VALIDATOR", "reason_codes": ["ENTRY_DISABLED", "HISTORICAL"],
             "eval_source": "SHADOW", "level": 72100,
             "outcome": {"status": "SETTLED", "exit_class": "INVALIDATION_EXIT", "r": "-0.46R",
                         "sessions_held": 2}}]
    lines = brief.same_level_retries(q, rows).splitlines()
    assert lines[0].endswith(
        "outcomes only of plans that were taken, never counterfactuals; each row names its own "
        "entry level, tonight's are in the setup's parentheses):")
    assert lines[1].startswith("- S1 BREAKOUT (tonight: E1 trigger 72,400): ")
    assert lines[1].endswith(
        ": 2026-09-07 SHADOW (VALIDATOR: ENTRY_DISABLED, HISTORICAL) B1 at trigger 72,100 "
        "INVALIDATION_EXIT -0.46R in 2 sessions")
    pb = dataclasses.replace(q, setups=(dict(q.setups[0], kind="PULLBACK", entries=[
        {"label": "E1", "kind": "BUY_STOP_LIMIT", "trigger": 72200, "limit": 72800},
        {"label": "E2", "kind": "LIMIT", "trigger": None, "limit": 70500}]),))
    limit_row = {**ROW, "signal_date": "2026-09-16", "setup": "PULLBACK", "entry_kind": "LIMIT",
                 "level": 70600}
    assert brief.same_level_retries(pb, [limit_row]).splitlines()[1] == (
        "- S1 PULLBACK (tonight: E1 trigger 72,200; E2 limit 70,500): "
        "2026-09-16 NO_TRADE (PM: PM_REGIME) B1 at limit 70,600")
    for level in (None, "72100", float("nan"), True, 1e300, 10**400, float("inf")):
        assert brief._retry_item({**limit_row, "level": level}, q.market) == (
            "2026-09-16 NO_TRADE (PM: PM_REGIME) B1 at limit n/a")
    # a level too large for a float or for the KR tick decimal matches nothing, never a raise
    for level in (1e300, 10**400):
        assert brief.same_level_retries(pb, [{**limit_row, "level": level}]).endswith("): none")
