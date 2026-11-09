"""``summarize_swing``, the metric block, the PIT labels and the summary files (spec §6.6;
rulings R-50, R-53, R-54, R-65, R-76).

The records are built with ``store.plan_record`` / ``store.outcome_record`` over minimal payload
stand-ins (the summary reads only the fields set here) and written to a temporary store file; the
expected numbers are the skeleton's "Summary block numbers" (T1 … T4, T6); T1 gained a filled
scratch and a conservative total that is not 0 in the final review (M8), hand-computed again.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from tests.swing._backtest_samples import BT_CLOCK, run_bt
from tradingagents.agents.rating import parse_rating
from tradingagents.swing import backtest, contract as C
from tradingagents.swing.backtest import BacktestRequest, backtest_id_for, write_manifest
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.reporting import TIER_WORDS_LINE
from tradingagents.swing.store import StoreKey, outcome_record, plan_record

KR = "005930.KS"
US = "ACME"
NOW = datetime(2026, 9, 28, 9, 0, tzinfo=KST)
RUN_ID = "5e" * 16
EMPTY_BLOCK_RATIOS = ("fill_rate", "win_rate", "avg_win_r", "avg_loss_r", "ev_per_fill_r",
                      "ev_per_plan_r", "profit_factor", "avg_sessions_held", "avg_alpha",
                      "ambiguous_share", "ev_per_fill_r_conservative",
                      "ev_per_plan_r_conservative", "conservative_delta_per_fill_r",
                      "conservative_delta_per_plan_r")
BLOCK_KEYS = [
    "n", "pending", "voided", "n_settled", "n_filled", "fill_rate", "unfilled", "wins", "losses",
    "scratches", "win_rate", "avg_win_r", "avg_loss_r", "ev_per_fill_r", "ev_per_plan_r",
    "profit_factor", "mae_r", "mfe_r", "exit_shares", "avg_sessions_held", "avg_alpha",
    "alpha_n", "sleeve_pnl_bps", "sleeve_pnl_bps_standard_tier", "tier_effect_bps",
    "position_cap_binding", "ambiguous", "ambiguous_share", "ev_per_fill_r_conservative",
    "ev_per_plan_r_conservative", "conservative_delta_per_fill_r",
    "conservative_delta_per_plan_r", "small_sample",
]
SUMMARY_KEYS = {
    "summary_version", "source", "backtest_id", "start", "end", "llm", "tickers", "code_version",
    "rules_version", "rules_hash", "constants", "as_of", "run_ids", "first_signal_date",
    "last_signal_date", "cells", "duplicates", "pit_labels", "pit_counts", "variants", "paired",
    "random_baseline",
}
VARIANT_KEYS = {
    "decisions", "no_trade_by_decided_by", "no_trade_by_reason", "review_by_reason", "funnel",
    "passed", "evaluated", "by_setup", "by_tier", "counterfactual",
    "rejections_without_counterfactual", "recommendations",
}
PIT_ALWAYS = ["SPLIT_BACK_ADJUSTED", "SURVIVORSHIP", "MANAGE_NOT_SIMULATED",
              "SLEEVE_CAPS_NOT_SIMULATED"]
PIT_KR = ["KR_QUOTE_TIME_FIELDS_UNUSED", "DART_DATE_GRANULAR", "FLOW_D_ROW_UNMODELLED",
          "KOSCOM_BATCH_STAMPS", "KRX_RULES_CURRENT"]


# --- record stand-ins ---------------------------------------------------------------------------


def _pid(n: int) -> str:
    return f"sw1-{n:016x}"


def _bracket(*, setup: str = "BREAKOUT", tier: str = "standard", risk_bps: int = 50,
             max_position_bps: int = 2000, risk_per_share: int = 2419,
             limit_price: int = 73000) -> dict:
    return {
        "bracket_id": "B1", "setup": setup, "entry": {"limit_price": limit_price},
        "sizing": {"tier": tier, "risk_bps_of_sleeve": risk_bps,
                   "max_position_bps_of_sleeve": max_position_bps,
                   "risk_per_share": risk_per_share},
    }


STD = _bracket()
RED = _bracket(tier="reduced", risk_bps=25)


def _record(n: int, *, ticker: str = KR, variant: str = "quant_only",
            trade_date: str = "2026-09-17", action: str = "NO_TRADE",
            decided_by: str = "QUANT_ONLY", reason_codes: tuple[str, ...] = (),
            shadow: bool = False, degraded: bool = False, warnings: tuple[str, ...] = (),
            sources: dict | None = None, eval_source: str | None = None,
            bracket: dict | None = None, claims: bool = True, requests: int = 0,
            run_id: str = RUN_ID, misses: list[dict] | None = None,
            recommendations: dict | None = None) -> dict:
    payload = {
        "plan_id": _pid(n), "mode": "entry", "trade_date": trade_date,
        "signal_date": trade_date, "action": action, "decided_by": decided_by,
        "reason_codes": list(reason_codes), "warnings": list(warnings), "degraded": degraded,
        "shadow": {"pm_decision": None, "bracket_id": "B1"} if shadow else None,
        "sources": sources or {},
    }
    return plan_record(
        key=StoreKey(ticker, trade_date, "entry", variant), payload=payload, claims_key=claims,
        run_id=run_id, created_at=NOW, report_path=Path("/r/complete_report.md"),
        bracket_for_eval=bracket, eval_source=eval_source,
        llm={"requests": requests, "misses": list(misses or ())},
        recommendations=recommendations,
    )


def _shadow(n: int, bracket: dict, *, variant: str = "quant_only", ticker: str = KR,
            trade_date: str | None = None, **kwargs: Any) -> dict:
    day = trade_date or f"2026-08-{n:02d}"
    decided_by = "QUANT_ONLY" if variant == "quant_only" else "VALIDATOR"
    return _record(n, ticker=ticker, variant=variant, trade_date=day, decided_by=decided_by,
                   reason_codes=("QUANT_ONLY", "ENTRY_DISABLED", "HISTORICAL"), shadow=True,
                   eval_source="SHADOW", bracket=bracket, **kwargs)


def _res(exit_class: str, r: float, mae: float | None, mfe: float | None, k: int,
         alpha: float | None, *, ambiguous: bool = False, cons: float | None = None) -> dict:
    return {"status": "SETTLED", "exit_class": exit_class, "planned_r": r, "mae_r": mae,
            "mfe_r": mfe, "sessions_held": k, "alpha": alpha, "ambiguous": ambiguous,
            "conservative_r": r if cons is None else cons, "exit_date": "2026-09-25"}


NO_FILL = {"status": "SETTLED", "exit_class": "NO_FILL", "planned_r": 0.0, "mae_r": None,
           "mfe_r": None, "sessions_held": 0, "alpha": None, "ambiguous": False,
           "conservative_r": 0.0, "exit_date": "2026-09-18"}
VOID = {"status": "VOID", "exit_class": "VOID_CORP_ACTION", "planned_r": None, "mae_r": None,
        "mfe_r": None, "sessions_held": None, "alpha": None, "ambiguous": None,
        "conservative_r": None, "exit_date": None}


def _outcome(n: int, result: dict) -> dict:
    return outcome_record(plan_id=_pid(n), result=result, settle_run_id=RUN_ID, as_of=NOW,
                          created_at=NOW)


def _write(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(C.canonical_json(r) + "\n" for r in records), encoding="utf-8")
    return path


def _run_dir(tmp_path: Path, tickers: tuple[str, ...], records: list[dict], *,
             llm: bool = False) -> Path:
    request = BacktestRequest(tickers, date(2026, 6, 29), date(2026, 9, 18), llm)
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    write_manifest(run_dir, request, backtest_id_for(request))
    _write(run_dir / "store.jsonl", records)
    return run_dir


# --- T1: the metric block -----------------------------------------------------------------------

# Final review M8: the ambiguous fill's conservative R (-1.1) makes the conservative total -0.1,
# so the per-plan mean (/ 7 settled) differs from the per-fill one (/ 6 filled), and row 9 is a
# filled scratch (R == 0: neither a win nor a loss). Hand-computed: R filled 3, -1, 0.5, 2, -1.5,
# 0 (sum 3); settled adds the NO_FILL 0; MAE sorted -1.5, -1, -1, -0.6, -0.4, -0.2 (type 7 at
# 2.5 -> -0.8, at 0.5 -> -1.25); MFE sorted 0.2, 0.5, 0.8, 1.2, 2, 3 (2.5 -> 1.0, 4.5 -> 2.5);
# held 4+2+5+1+3+5 = 20; alpha sum 0.03; conservative fill sum 3-1+0.5-1.1-1.5+0 = -0.1.
T1_EXPECTED = {
    "n": 9, "pending": 1, "voided": 1, "n_settled": 7, "n_filled": 6, "fill_rate": 0.8571,
    "unfilled": {"NO_FILL": 1, "CANCEL_GAP_UP": 0, "CANCEL_GAP_DOWN": 0},
    "wins": 3, "losses": 2, "scratches": 1, "win_rate": 0.5, "avg_win_r": 1.8333,
    "avg_loss_r": -1.25, "ev_per_fill_r": 0.5, "ev_per_plan_r": 0.4286, "profit_factor": 2.2,
    "mae_r": {"p50": -0.8, "p90": -1.25}, "mfe_r": {"p50": 1.0, "p90": 2.5},
    "exit_shares": {"TARGET": 0.3333, "STOP": 0.1667, "GAP_STOP": 0.1667, "TIME_STOP": 0.3333,
                    "EXIT_BEFORE_EVENT": 0.0, "INVALIDATION_EXIT": 0.0},
    "avg_sessions_held": 3.3333, "avg_alpha": 0.005, "alpha_n": 6,
    "sleeve_pnl_bps": 175.0, "sleeve_pnl_bps_standard_tier": 150.0, "tier_effect_bps": 25.0,
    "position_cap_binding": 0, "ambiguous": 1, "ambiguous_share": 0.1667,
    "ev_per_fill_r_conservative": -0.0167, "ev_per_plan_r_conservative": -0.0143,
    "conservative_delta_per_fill_r": -0.5167, "conservative_delta_per_plan_r": -0.4429,
    "small_sample": True,
}


def _t1() -> list[tuple[dict, dict | None]]:
    return [
        (_shadow(1, STD), _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05)),
        (_shadow(2, STD), _res("STOP", -1.0, -1.0, 0.5, 2, -0.03)),
        (_shadow(3, RED), _res("TIME_STOP", 0.5, -0.4, 1.2, 5, 0.01)),
        (_shadow(4, STD), _res("TARGET", 2.0, -1.0, 2.0, 1, 0.04, ambiguous=True, cons=-1.1)),
        (_shadow(5, STD), NO_FILL),
        (_shadow(6, RED), _res("GAP_STOP", -1.5, -1.5, 0.2, 3, -0.06)),
        (_shadow(7, STD), None),
        (_shadow(8, STD), VOID),
        (_shadow(9, STD), _res("TIME_STOP", 0.0, -0.6, 0.8, 5, 0.02)),  # a filled scratch
    ]


def _store_of(tmp_path: Path, rows: list[tuple[dict, dict | None]]) -> Path:
    records = [rec for rec, _ in rows]
    records += [_outcome(int(rec["plan"]["plan_id"][4:], 16), res)
                for rec, res in rows if res is not None]
    return _write(tmp_path / "store" / "swing_store.jsonl", records)


def test_summary_block_numbers(tmp_path):
    rows = _t1()
    block = backtest.metric_block(rows)
    assert list(block) == BLOCK_KEYS
    assert block == T1_EXPECTED
    summary = backtest.summarize_swing(_store_of(tmp_path, rows))
    quant = summary["variants"]["quant_only"]
    assert quant["evaluated"] == T1_EXPECTED
    assert quant["by_setup"]["BREAKOUT"] == T1_EXPECTED
    assert quant["by_setup"]["PULLBACK"]["n"] == 0
    standard, reduced = quant["by_tier"]["standard"], quant["by_tier"]["reduced"]
    assert (standard["n_settled"], standard["ev_per_plan_r"]) == (5, 0.8)
    assert (reduced["n_settled"], reduced["ev_per_plan_r"]) == (2, -0.5)
    assert quant["counterfactual"] == {} and quant["rejections_without_counterfactual"] == 0
    assert quant["recommendations"] == {}
    assert quant["decisions"]["shadow"] == 9 and quant["passed"] == 9


def test_sleeve_pnl_position_cap():
    capped = _bracket(risk_per_share=200, limit_price=10000)
    block = backtest.metric_block([(_shadow(1, capped), _res("TARGET", 2.0, -0.1, 2.0, 3, 0.02))])
    assert block["sleeve_pnl_bps"] == 80.0
    assert block["position_cap_binding"] == 1
    assert block["sleeve_pnl_bps_standard_tier"] == 80.0
    assert block["tier_effect_bps"] == 0.0


# --- T3: decisions and the funnel ---------------------------------------------------------------


def _t3() -> list[dict]:
    std = {"variant": "standard"}
    return [
        _record(1, trade_date="2026-09-01", decided_by="PRE_GATE", reason_codes=("NO_SETUP",),
                **std),
        _record(2, trade_date="2026-09-02", decided_by="PRE_GATE",
                reason_codes=("REGIME_OFF", "NO_SETUP"), **std),
        _record(3, trade_date="2026-09-03", decided_by="PRE_GATE",
                reason_codes=("ALREADY_IN_SWING",), **std),
        _record(4, trade_date="2026-09-04", decided_by="RISK_GATE", reason_codes=("RG_RR",),
                degraded=True, **std),
        _record(5, trade_date="2026-09-07", decided_by="PM", reason_codes=("PM_REGIME",), **std),
        _record(6, trade_date="2026-09-08", decided_by="PM", reason_codes=("PM_WEAK_SETUP",),
                **std),
        _record(7, trade_date="2026-09-09", decided_by="VALIDATOR",
                reason_codes=("ENTRY_DISABLED", "HISTORICAL"), shadow=True, **std),
        _record(8, trade_date="2026-09-10", decided_by="VALIDATOR",
                reason_codes=("ENTRY_DISABLED", "HISTORICAL"), shadow=True, **std),
        _record(9, trade_date="2026-09-11", action="REVIEW", decided_by="TRADER",
                reason_codes=("TRADER_MISS",), degraded=True, requests=4, **std),
        _record(10, trade_date="2026-09-14", action="REVIEW", decided_by="RISK_CRITIC",
                reason_codes=("CRITIC_MISS",), degraded=True, requests=7, **std),
        _record(11, trade_date="2026-09-15", action="REVIEW", decided_by="PM",
                reason_codes=("PM_MISS",), degraded=True, requests=8, **std),
        _record(12, trade_date="2026-09-16", decided_by="RUNNER",
                reason_codes=("ALREADY_DECIDED",), claims=False, **std),
        _record(13, trade_date="2026-09-17", decided_by="VALIDATOR",
                reason_codes=("VALIDATION_FAILED",), degraded=True, requests=8, **std),
        _record(14, trade_date="2026-09-18", decided_by="TRADER",           # a 0.5.1 record
                reason_codes=("TRADER_WEAK_SETUP",), requests=6, **std),
    ]


def test_decisions_and_funnel(tmp_path):
    summary = backtest.summarize_swing(_write(tmp_path / "s.jsonl", _t3()))
    assert set(summary["variants"]) == {"standard"}
    standard = summary["variants"]["standard"]
    assert set(standard) == VARIANT_KEYS
    assert standard["decisions"] == {
        "n_records": 14, "n_plans": 12, "already_decided": 1, "skipped_by_book": 1,
        "enter": 0, "shadow": 2, "no_trade": 7, "review": 3, "degraded": 5, "unstaged": 2,
        "llm_requests": 33,
    }
    assert list(standard["no_trade_by_decided_by"].items()) == [
        ("PRE_GATE", 2), ("TRADER", 1), ("RISK_GATE", 1), ("PM", 2), ("VALIDATOR", 1)]
    assert standard["review_by_reason"] == {"TRADER_MISS": 1, "CRITIC_MISS": 1, "PM_MISS": 1}
    assert standard["funnel"] == [
        {"stage": "PRE_GATE", "reached": 10, "rejected": 2, "review": 1, "rejection_rate": 0.2},
        {"stage": "RISK_GATE", "reached": 7, "rejected": 1, "review": 1,
         "rejection_rate": 0.1429},
        {"stage": "PM", "reached": 5, "rejected": 2, "review": 1, "rejection_rate": 0.4},
    ]
    assert standard["passed"] == 2
    assert standard["rejections_without_counterfactual"] == 2  # 5 and 6 carry no bracket here
    assert standard["recommendations"]["recorded"] == 0
    assert standard["recommendations"]["unrecorded"] == 4  # 5, 6, 7, 8


# --- T4: the counterfactual block ---------------------------------------------------------------


def test_counterfactual_is_the_cio_block(tmp_path):
    std = {"variant": "standard", "eval_source": "COUNTERFACTUAL", "bracket": STD}
    rows = [
        (_record(4, trade_date="2026-09-04", decided_by="PM", reason_codes=("PM_REGIME",), **std),
         _res("STOP", -1.0, -1.0, 0.3, 2, -0.02)),
        (_record(5, trade_date="2026-09-07", decided_by="PM", reason_codes=("PM_WEAK_SETUP",),
                 **std), _res("TARGET", 3.0, -0.3, 3.0, 4, 0.06)),
        (_shadow(6, STD, variant="standard", trade_date="2026-09-08"),
         _res("TARGET", 1.5, -0.1, 1.5, 3, 0.03)),
        (_record(7, trade_date="2026-09-09", variant="standard", decided_by="PM",
                 reason_codes=("PM_REGIME",), degraded=True), None),
    ]
    standard = backtest.summarize_swing(_store_of(tmp_path, rows))["variants"]["standard"]
    cf = standard["counterfactual"]
    assert list(cf) == ["PM"] and backtest.COUNTERFACTUAL_STAGES == ("PM",)
    pm = cf["PM"]
    assert (pm["n_settled"], pm["n_filled"], pm["win_rate"]) == (2, 2, 0.5)
    assert (pm["ev_per_fill_r"], pm["ev_per_plan_r"]) == (1.0, 1.0)
    assert (pm["avg_win_r"], pm["avg_loss_r"], pm["profit_factor"]) == (3.0, -1.0, 3.0)
    assert pm["mae_r"] == {"p50": -0.65, "p90": -0.93}
    assert pm["mfe_r"] == {"p50": 1.65, "p90": 2.73}
    assert pm["avg_alpha"] == 0.02
    assert (standard["evaluated"]["n"], standard["evaluated"]["ev_per_plan_r"]) == (1, 1.5)
    assert standard["rejections_without_counterfactual"] == 1     # row 7: degraded, no bracket
    unfilled = backtest.metric_block([(_record(8, decided_by="PM", reason_codes=("PM_REGIME",),
                                               **std), NO_FILL)])
    assert (unfilled["fill_rate"], unfilled["ev_per_fill_r"], unfilled["ev_per_plan_r"]) == (
        0.0, None, 0.0)
    no_loss = backtest.metric_block([(_record(9, decided_by="PM", reason_codes=("PM_REGIME",),
                                              **std), _res("TARGET", 2.0, -0.2, 2.0, 3, 0.01))])
    assert (no_loss["win_rate"], no_loss["profit_factor"]) == (1.0, None)


def test_recommendations_against_the_cio(tmp_path):
    recs = {
        "a": {"setup": {"overall_grade": "B"}, "trader": {"decision": "PROPOSE"},
              "critic": {"verdict": "acceptable"}},
        "b": {"setup": {"overall_grade": "no_setup"}, "trader": {"decision": "NO_TRADE"},
              "critic": {"verdict": "reject"}},
        "c": {"setup": {"overall_grade": "A"}, "trader": {"decision": "PROPOSE"},
              "critic": {"verdict": "acceptable"}},
    }
    cf = {"variant": "standard", "eval_source": "COUNTERFACTUAL", "bracket": STD}
    rows = [
        (_record(1, trade_date="2026-09-01", decided_by="PM", reason_codes=("PM_REGIME",),
                 recommendations=recs["a"], **cf), _res("TARGET", 2.0, -0.2, 2.0, 3, 0.01)),
        (_shadow(2, STD, variant="standard", trade_date="2026-09-02",
                 recommendations=recs["b"]), _res("STOP", -1.0, -1.0, 0.4, 2, -0.01)),
        (_shadow(3, STD, variant="standard", trade_date="2026-09-03",
                 recommendations=recs["c"]), _res("TARGET", 1.5, -0.1, 1.5, 3, 0.03)),
    ]
    summary = backtest.summarize_swing(_store_of(tmp_path, rows))
    block = summary["variants"]["standard"]["recommendations"]
    assert (block["recorded"], block["unrecorded"]) == (3, 0)
    roles = block["roles"]
    assert list(roles) == ["setup", "trader", "critic"]
    assert list(roles["setup"]) == ["A", "B", "C", "no_setup"]
    propose = roles["trader"]["PROPOSE"]
    assert (propose["n"], propose["cio_enter"], propose["cio_no_trade"]) == (2, 1, 1)
    assert propose["entered"]["ev_per_plan_r"] == 1.5
    assert propose["declined"]["ev_per_plan_r"] == 2.0
    no_trade = roles["trader"]["NO_TRADE"]
    assert (no_trade["n"], no_trade["cio_enter"], no_trade["entered"]["ev_per_plan_r"]) == (
        1, 1, -1.0)
    assert roles["critic"]["reject"]["cio_enter"] == 1 and roles["setup"]["C"]["n"] == 0
    md = backtest.render_swing_summary(json.loads(json.dumps(summary)))
    assert "- trader PROPOSE: 2 (CIO enter 1, CIO no-trade 1)" in md
    assert "- setup C:" not in md


def test_recommendations_tolerate_old_records(tmp_path):
    old = [(_record(1, trade_date="2026-09-01", variant="standard", decided_by="PM",
                    reason_codes=("PM_REGIME",)), None),
           (_record(2, trade_date="2026-09-02", variant="standard", decided_by="TRADER",
                    reason_codes=("TRADER_WEAK_SETUP",)), None)]
    summary = backtest.summarize_swing(_store_of(tmp_path, old))
    block = summary["variants"]["standard"]["recommendations"]
    assert (block["recorded"], block["unrecorded"]) == (0, 1)
    md = backtest.render_swing_summary(json.loads(json.dumps(summary)))
    assert ("Recommendations against the CIO decision (CIO-decided plans with a recommendations "
            "record: 0; without one: 1):") in md
    assert "rating" not in md.casefold() and md.endswith(TIER_WORDS_LINE + "\n")


# --- T6, paired, PIT ----------------------------------------------------------------------------


def test_empty_and_null_safe(tmp_path):
    summary = backtest.summarize_swing(_write(tmp_path / "empty.jsonl", []))
    assert set(summary) == SUMMARY_KEYS
    assert summary["variants"] == {} and summary["paired"] is None
    assert summary["source"] == "store" and summary["duplicates"] == 0
    assert summary["first_signal_date"] is None and summary["run_ids"] == []
    json.dumps(summary, allow_nan=False)
    block = backtest.metric_block([])
    assert block["n"] == 0 and block["small_sample"] is True
    for key in EMPTY_BLOCK_RATIOS:
        assert block[key] is None, key
    assert block["mae_r"] == {"p50": None, "p90": None}
    assert set(block["exit_shares"].values()) == {None}
    assert (block["sleeve_pnl_bps"], block["tier_effect_bps"]) == (0.0, 0.0)
    json.dumps(block, allow_nan=False)
    text = backtest.render_swing_summary(summary)
    assert text.endswith("\n" + TIER_WORDS_LINE + "\n") and parse_rating(text) == "REVIEW"


def test_paired_block_is_post_cutoff_only(tmp_path):
    rows = []
    for n, day in ((1, "2026-06-30"), (3, "2026-07-01")):
        rows.append((_shadow(n, STD, trade_date=day), NO_FILL))
        rows.append((_shadow(n + 1, STD, variant="standard", trade_date=day), NO_FILL))
    rows.append((_shadow(9, STD, trade_date="2026-07-02"), NO_FILL))  # no standard record
    summary = backtest.summarize_swing(_store_of(tmp_path, rows))
    paired = summary["paired"]
    assert set(paired) == {"cutoff", "cells", "llm_took", "llm_declined", "standard"}
    assert (paired["cutoff"], paired["cells"]) == ("2026-07-01", 1)
    assert (paired["llm_took"]["n"], paired["llm_declined"]["n"]) == (1, 0)
    assert paired["standard"]["n"] == 1
    quant_only = [(rec, res) for rec, res in rows if rec["key"]["variant"] == "quant_only"]
    assert backtest.summarize_swing(_store_of(tmp_path / "q", quant_only))["paired"] is None


def test_paired_leaves_out_standard_cells_that_decided_nothing(tmp_path):
    """Final review F3: only a standard NO_TRADE a funnel stage decided is "the LLM declined"; a
    standard REVIEW (a provider error, a schema miss, the request cap), an ALREADY_DECIDED
    answer or an unstaged record (VALIDATION_FAILED) leaves the cell out of the paired block --
    out of ``cells``, ``llm_took``, ``llm_declined`` and ``standard`` -- because an outage is no
    selection and a REVIEW cell is never retried."""
    std = {"variant": "standard"}
    llm_error = [{"role": "swing_setup_analyst", "miss_code": "LLM_ERROR"}]
    rows = [
        # 07-01: a +3R quant accept beside a standard LLM_ERROR REVIEW -> left out
        (_shadow(1, STD, trade_date="2026-07-01"), _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05)),
        (_record(2, trade_date="2026-07-01", action="REVIEW", decided_by="SETUP_ANALYST",
                 reason_codes=("SETUP_ANALYST_MISS",), degraded=True, requests=1,
                 misses=llm_error, **std), None),
        # 07-02: a quant accept the PM turned down (a decided NO_TRADE) -> declined
        (_shadow(3, STD, trade_date="2026-07-02"), _res("STOP", -1.0, -1.0, 0.5, 2, -0.03)),
        (_record(4, trade_date="2026-07-02", decided_by="PM", reason_codes=("PM_REGIME",),
                 eval_source="COUNTERFACTUAL", bracket=STD, requests=7, **std),
         _res("TARGET", 2.0, -0.3, 2.0, 3, 0.02)),
        # 07-03: both accepted -> took
        (_shadow(5, STD, trade_date="2026-07-03"), NO_FILL),
        (_shadow(6, STD, variant="standard", trade_date="2026-07-03"), NO_FILL),
        # 07-06: an ALREADY_DECIDED standard answer -> left out
        (_shadow(7, STD, trade_date="2026-07-06"), _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05)),
        (_record(8, trade_date="2026-07-06", decided_by="RUNNER",
                 reason_codes=("ALREADY_DECIDED",), claims=False, **std), None),
        # 07-07: an unstaged standard plan (VALIDATION_FAILED by VALIDATOR) -> left out
        (_shadow(9, STD, trade_date="2026-07-07"), _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05)),
        (_record(10, trade_date="2026-07-07", decided_by="VALIDATOR",
                 reason_codes=("VALIDATION_FAILED",), degraded=True, requests=7, **std), None),
        # 07-08: the request cap -> left out
        (_shadow(11, STD, trade_date="2026-07-08"), _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05)),
        (_record(12, trade_date="2026-07-08", action="REVIEW", decided_by="TRADER",
                 reason_codes=("LLM_BUDGET_EXCEEDED",), degraded=True, requests=16, **std),
         None),
        # 07-09: no quant accept, a Pre-Gate NO_TRADE on both sides -> a paired cell, no row
        (_record(13, trade_date="2026-07-09", decided_by="PRE_GATE", reason_codes=("NO_SETUP",)),
         None),
        (_record(14, trade_date="2026-07-09", decided_by="PRE_GATE", reason_codes=("NO_SETUP",),
                 **std), None),
        # 07-10: no quant accept beside a standard REVIEW -> left out
        (_record(15, trade_date="2026-07-10", decided_by="PRE_GATE", reason_codes=("NO_SETUP",)),
         None),
        (_record(16, trade_date="2026-07-10", action="REVIEW", decided_by="PM",
                 reason_codes=("PM_MISS",), degraded=True, requests=7, **std), None),
    ]
    summary = backtest.summarize_swing(_store_of(tmp_path, rows))
    paired = summary["paired"]
    assert set(paired) == {"cutoff", "cells", "llm_took", "llm_declined", "standard"}
    assert paired["cells"] == 3  # 07-02, 07-03, 07-09
    took, declined = paired["llm_took"], paired["llm_declined"]
    assert (took["n"], took["n_settled"], took["n_filled"]) == (1, 1, 0)
    assert (declined["n"], declined["n_filled"], declined["ev_per_plan_r"]) == (1, 1, -1.0)
    assert (paired["standard"]["n"], paired["standard"]["n_filled"]) == (1, 0)
    # the left-out standard cells still count in the standard block
    standard = summary["variants"]["standard"]
    assert standard["decisions"]["review"] == 3 and standard["decisions"]["unstaged"] == 1
    assert standard["review_by_reason"] == {
        "SETUP_ANALYST_MISS": 1, "PM_MISS": 1, "LLM_BUDGET_EXCEEDED": 1}
    text = backtest.render_swing_summary(summary)
    assert ("## Paired (cells on or after 2026-07-01 that both variants answered and the "
            "standard path decided: 3)\n") in text


def test_pit_labels_and_counts(tmp_path):
    kr_sources = {"kr_quote": "NOT_PIT", "news": "PARTIAL"}
    records = [
        _record(1, trade_date="2026-09-14", warnings=("KR_STATUS_NOT_PIT",), sources=kr_sources),
        _record(2, trade_date="2026-09-15", decided_by="PRE_GATE",
                reason_codes=("NOTICES_UNVERIFIED", "NO_SETUP"), degraded=True,
                warnings=("KR_STATUS_NOT_PIT",), sources={"kr_quote": "NOT_PIT", "news": "OK"}),
        _record(3, ticker=US, trade_date="2026-09-15", sources={"news": "NOT_PIT"}),
    ]
    summary = backtest.summarize_swing(_run_dir(tmp_path / "a", (KR, US), records))
    assert summary["source"] == "run_dir"
    assert summary["pit_labels"] == [*PIT_KR, "US_EARNINGS_HINDSIGHT", *PIT_ALWAYS]
    assert summary["pit_counts"] == {
        "sentiment_not_pit": 0, "kr_status_not_pit": 2, "kr_quote_not_pit": 2, "news_not_pit": 1,
        "news_partial": 1, "notices_unverified_by_ticker": {KR: 1},
    }
    standard = _record(4, variant="standard", trade_date="2026-09-16", decided_by="PM",
                       reason_codes=("PM_REGIME",), warnings=("SENTIMENT_NOT_PIT",))
    summary = backtest.summarize_swing(_run_dir(tmp_path / "b", (KR, US), [*records, standard]))
    assert summary["pit_labels"] == [
        "SENTIMENT_STUB", *PIT_KR, "US_EARNINGS_HINDSIGHT", *PIT_ALWAYS]
    assert summary["pit_counts"]["sentiment_not_pit"] == 1
    kr_only = backtest.summarize_swing(_run_dir(tmp_path / "c", (KR,), records[:2]))
    assert kr_only["pit_labels"] == [*PIT_KR, *PIT_ALWAYS]
    bare = backtest.summarize_swing(_write(tmp_path / "bare.jsonl", records))
    assert bare["pit_labels"] == [] and bare["source"] == "store"
    assert bare["pit_counts"]["kr_quote_not_pit"] == 2


# --- the engine and the files -------------------------------------------------------------------


def test_engine_writes_the_summary_files(tmp_path):
    result = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    assert result.summary_path == result.run_dir / "summary.json"
    raw = result.summary_path.read_text(encoding="utf-8")
    summary = json.loads(raw)
    assert set(summary) == SUMMARY_KEYS
    evaluated = summary["variants"]["quant_only"]["evaluated"]
    assert (evaluated["n"], evaluated["n_settled"], evaluated["n_filled"]) == (4, 4, 1)
    assert evaluated["ev_per_fill_r"] == 3.1339
    assert summary["cells"] == result.cells
    assert summary["as_of"] == BT_CLOCK and summary["backtest_id"] == result.backtest_id
    assert summary["source"] == "run_dir" and summary["tickers"] == [KR]
    assert (summary["start"], summary["end"], summary["llm"]) == (
        "2026-09-14", "2026-09-18", False)
    assert summary["paired"] is None
    assert raw == json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False,
                             allow_nan=False) + "\n"
    text = (result.run_dir / "summary.md").read_text(encoding="utf-8")
    assert text.startswith(f"# Swing Backtest Summary: {result.backtest_id}\n")
    assert text.endswith("\n" + TIER_WORDS_LINE + "\n") and text.count(TIER_WORDS_LINE) == 1
    assert parse_rating(text) == "REVIEW"
    assert "rating" not in text.casefold()
    assert "WARNING: 1 filled plans (< 30): small samples are noise." in text
    assert "Not point-in-time: " + ", ".join([*PIT_KR, *PIT_ALWAYS]) in text
    assert text == backtest.render_swing_summary(summary)
    again = run_bt(tmp_path, [KR], "2026-09-14", "2026-09-18")
    assert again.summary_path.read_text(encoding="utf-8") == raw


def test_summary_reads_an_operational_store_read_only(tmp_path):
    path = _store_of(tmp_path, _t1())
    before = (path.read_bytes(), os.stat(path).st_mtime_ns)
    summary = backtest.summarize_swing(path, as_of=NOW)
    assert summary["source"] == "store" and summary["cells"] == {} and summary["pit_labels"] == []
    assert summary["backtest_id"] is None and summary["as_of"] == NOW.isoformat()
    assert summary["tickers"] == [KR] and summary["run_ids"] == [RUN_ID]
    assert (summary["first_signal_date"], summary["last_signal_date"]) == (
        "2026-08-01", "2026-08-09")
    assert (path.read_bytes(), os.stat(path).st_mtime_ns) == before
    assert not Path(str(path) + ".lock").exists()
    assert sorted(p.name for p in path.parent.iterdir()) == ["swing_store.jsonl"]


def test_duplicates_keep_the_first_record_per_cell(tmp_path):
    first = _shadow(1, STD, trade_date="2026-09-14")
    second = _shadow(2, STD, trade_date="2026-09-14", run_id="c" * 32)
    summary = backtest.summarize_swing(
        _write(tmp_path / "d.jsonl", [first, second, _outcome(2, NO_FILL)]))
    assert summary["duplicates"] == 1 and summary["run_ids"] == [RUN_ID]
    assert summary["variants"]["quant_only"]["evaluated"]["pending"] == 1


def test_a_plan_settles_by_its_first_outcome(tmp_path):
    """Final review M8: two outcome records for one plan_id (a re-settle after a crash) -- the
    summary scores the first, as the store does; the later one is ignored."""
    plan = _shadow(1, STD, trade_date="2026-09-14")
    first = _outcome(1, _res("TARGET", 3.0, -0.2, 3.0, 4, 0.05))
    later = _outcome(1, _res("STOP", -1.0, -1.0, 0.5, 2, -0.03))
    summary = backtest.summarize_swing(_write(tmp_path / "two.jsonl", [plan, first, later]))
    evaluated = summary["variants"]["quant_only"]["evaluated"]
    assert (evaluated["n"], evaluated["n_settled"], evaluated["wins"], evaluated["losses"]) == (
        1, 1, 1, 0)
    assert (evaluated["ev_per_fill_r"], evaluated["exit_shares"]["TARGET"]) == (3.0, 1.0)
    assert backtest._first_outcomes([plan, first, later]) == {_pid(1): first["result"]}


def test_pit_vocabulary_lives_in_the_contract():
    labels = ("SENTIMENT_STUB", "KR_QUOTE_TIME_FIELDS_UNUSED", "DART_DATE_GRANULAR",
              "FLOW_D_ROW_UNMODELLED", "KOSCOM_BATCH_STAMPS", "KRX_RULES_CURRENT",
              "US_EARNINGS_HINDSIGHT", "SPLIT_BACK_ADJUSTED", "SURVIVORSHIP",
              "MANAGE_NOT_SIMULATED", "SLEEVE_CAPS_NOT_SIMULATED")
    assert labels == C.BACKTEST_PIT_LABELS
    for label in labels:
        assert getattr(C, f"PIT_{label}") == label
    assert set(labels) <= C.all_vocabulary()
