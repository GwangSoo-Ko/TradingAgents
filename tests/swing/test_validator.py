"""P1-15: quant-only materialization, execution gates, Early Exit, plan markdown (§5.6)."""

from __future__ import annotations

import copy
import decimal
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from tests.swing._book_samples import book_json
from tests.swing._fakes import kr_basic_payload, kr_breakout_fetchers, us_breakout_fetchers
from tradingagents.dataflows.swing_naver import parse_basic
from tradingagents.swing import contract as C, validator
from tradingagents.swing.book import book_to_state, parse_book
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.schemas import SwingEntryPlan
from tradingagents.swing.validator import (
    bracket_for_eval,
    execution_gate_codes,
    materialize_early_exit,
    materialize_entry,
    materialize_entry_plan,
)

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
BOOK = parse_book(book_json(), required=True, now=None)
QUANT_ONLY = C.RunFlags("off", quant_only=True)
NO_RATING_RE = re.compile(r"(?im)^[\s*_#]*(?:\w+\s+)?rating\b")
GOLDEN_SHADOW = {
    "pm_decision": None,
    "bracket_id": "B1",
    "setup": "BREAKOUT",
    "entry": {
        "kind": "BUY_STOP_LIMIT",
        "trigger_price": 72400,
        "limit_price": 73000,
        "cancel_if_open_above": 73000,
        "cancel_if_open_at_or_below": 70800,
        "valid_sessions": 1,
        "arm_rule": "AFTER_OFFICIAL_OPEN",
    },
    "stop": {
        "price": 70800,
        "basis": "ATR_1_0",
        "atr_multiple": 1.0,
        "execution": "MARKET_ON_TOUCH_REGULAR",
    },
    "target": {"price": 80300, "basis": "HORIZON_CAP"},
    "exit_rules": {
        "time_stop_sessions": 5,
        "time_exit_execution": "CLOSING_AUCTION",
        "exit_before": None,
        "exit_before_reason": None,
        "invalidation_close_below": 71700,
        "min_hold_sessions": 2,
    },
    "sizing": {
        "tier": "standard",
        "risk_bps_of_sleeve": 50,
        "max_position_bps_of_sleeve": 2000,
        "max_adv_participation_bps": 100,
        "risk_per_share": 2419,
        "cost_bps_roundtrip": 30,
    },
    "rr_net": 2.92,
}


def _state(
    *,
    ticker: str = "005930.KS",
    fetchers=None,
    flags: C.RunFlags = QUANT_ONLY,
    as_of: datetime = GOLDEN_NOW,
    trade_date: str = "2026-09-17",
    book=BOOK,
) -> dict:
    """The keys the quant-only validator and Early Exit read, as the workflow would leave them."""
    q = build_quant(
        ticker,
        as_of=as_of,
        mode=C.MODE_ENTRY,
        book=book.book if book else None,
        position=None,
        track_record="",
        executable=False,
        realtime=C.is_realtime(flags),
        fetchers=fetchers
        or (kr_breakout_fetchers() if ticker.endswith(".KS") else us_breakout_fetchers()),
    )
    pregate = gates.pregate(q, book.book if book else None, flags)
    return {
        "company_of_interest": ticker,
        "trade_date": trade_date,
        "swing_run_id": RUN_ID,
        "swing_as_of": as_of.isoformat(),
        "swing_flags": flags.to_state(),
        "swing_book": book_to_state(book.book) if book else None,
        "swing_quant": q.to_state(),
        "swing_pregate": pregate.to_state(),
        "swing_quant_pick": {"bracket_id": "B1", "tier": gates.quant_tier(pregate.flags)[0]},
        "swing_plan": {},
        "swing_eval": None,
    }


def test_quant_only_kr_shadow_golden():
    m = materialize_entry(_state(), generated_at=GOLDEN_NOW)
    p = m.payload
    assert m.outcome == p["action"] == C.ACTION_NO_TRADE
    assert p["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    assert p["decided_by"] == C.STAGE_QUANT_ONLY and p["degraded"] is False and p["warnings"] == []
    assert (p["setup"], p["setup_score"], p["bracket_id"], p["rr_net"]) == (
        "BREAKOUT",
        80,
        "B1",
        2.92,
    )
    assert p["shadow"] == GOLDEN_SHADOW
    assert all(p[k] is None for k in ("entry", "stop", "target", "exit_rules", "sizing"))
    assert p["market_ref"]["last_close"] == 71200 and p["market_ref"]["after_market_price"] == 71400
    assert m.swing_eval == {"eval_source": "SHADOW", "bracket_id": "B1"}
    SwingEntryPlan.model_validate(p)
    assert materialize_entry_plan(_state(), generated_at=GOLDEN_NOW) == (
        m.outcome,
        m.payload,
        m.markdown,
    )


def test_quant_only_us_codes_include_market_and_too_late():
    p = materialize_entry(_state(ticker="ACME"), generated_at=GOLDEN_NOW).payload
    assert p["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "TOO_LATE"]
    assert p["signal_date"] == "2026-09-16" and p["stale_after"] == "2026-09-20T23:59:59-04:00"
    s = p["shadow"]
    assert (
        s["stop"]["price"],
        s["target"]["price"],
        s["sizing"]["risk_per_share"],
        s["sizing"]["cost_bps_roundtrip"],
    ) == (119.57, 129.14, 2.33, 10)
    assert s["entry"]["trigger_price"] == 121.11 and s["entry"]["limit_price"] == 121.77
    assert p["rr_net"] == 3.1 and p["degraded"] is False


def test_execution_gate_order_and_too_late_rule():
    d = date(2026, 9, 17)
    assert execution_gate_codes(
        C.RunFlags("entry", quant_only=True), "KR", as_of=GOLDEN_NOW, signal_date=d
    ) == ["QUANT_ONLY"]
    late = datetime(2026, 9, 18, 8, 46, tzinfo=KST)
    edge = datetime(2026, 9, 18, 8, 45, tzinfo=KST)
    assert execution_gate_codes(
        C.RunFlags("entry", quant_only=True), "KR", as_of=late, signal_date=d
    ) == ["QUANT_ONLY", "TOO_LATE"]
    assert execution_gate_codes(
        C.RunFlags("entry", quant_only=True), "KR", as_of=edge, signal_date=d
    ) == ["QUANT_ONLY"]
    assert execution_gate_codes(
        C.RunFlags("off", quant_only=True, historical=True), "KR", as_of=late, signal_date=d
    ) == ["QUANT_ONLY", "ENTRY_DISABLED", "HISTORICAL"]
    us_signal = date(2026, 9, 16)  # first US open 09-17 09:30 ET = 22:30 KST < 23:00
    assert execution_gate_codes(
        C.RunFlags("full", dev=True), "US", as_of=GOLDEN_NOW, signal_date=us_signal
    ) == ["MARKET_SHADOW_ONLY", "DEV_MODE", "TOO_LATE"]
    assert execution_gate_codes(
        C.RunFlags("full", dev=True), "US", as_of=GOLDEN_NOW, signal_date=d
    ) == ["MARKET_SHADOW_ONLY", "DEV_MODE"]
    assert execution_gate_codes(C.RunFlags("entry"), "KR", as_of=GOLDEN_NOW, signal_date=d) == []


def test_us_too_late_follows_new_york_daylight_time():
    """Final review F3: TOO_LATE is "past the first session's open minus 15 minutes" in the
    exchange's own time zone. At 23:00 KST a US run is TOO_LATE only while New York is on
    daylight time (open 22:30 KST); in winter the open is 23:30 KST (cut-off 23:15 KST), and a
    07:00 KST run is never TOO_LATE."""
    off, entry = C.RunFlags("off"), C.RunFlags("entry")
    summer = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
    assert execution_gate_codes(off, "US", as_of=summer, signal_date=date(2026, 9, 16)) == [
        "ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "TOO_LATE"]
    assert execution_gate_codes(entry, "US", as_of=summer, signal_date=date(2026, 9, 16)) == [
        "MARKET_SHADOW_ONLY", "TOO_LATE"]
    winter_signal = date(2026, 12, 16)
    for minute, late in ((0, False), (15, False), (16, True)):
        as_of = datetime(2026, 12, 17, 23, minute, tzinfo=KST)
        expected = ["ENTRY_DISABLED", "MARKET_SHADOW_ONLY"] + (["TOO_LATE"] if late else [])
        assert execution_gate_codes(off, "US", as_of=as_of, signal_date=winter_signal) == (
            expected), minute
    assert execution_gate_codes(entry, "US", as_of=datetime(2026, 12, 17, 23, 0, tzinfo=KST),
                                signal_date=winter_signal) == ["MARKET_SHADOW_ONLY"]
    for as_of, signal in ((datetime(2026, 9, 18, 7, 0, tzinfo=KST), date(2026, 9, 17)),
                          (datetime(2026, 12, 18, 7, 0, tzinfo=KST), date(2026, 12, 17))):
        assert execution_gate_codes(entry, "US", as_of=as_of, signal_date=signal) == [
            "MARKET_SHADOW_ONLY"]


def test_reduced_tier_warnings():
    state = _state()
    state["swing_pregate"]["warnings"] = ["EARNINGS_DATE_UNKNOWN"]
    state["swing_pregate"]["flags"].update(regime_restricted=True, earnings_unknown=True)
    state["swing_quant_pick"] = {
        "bracket_id": "B1",
        "tier": gates.quant_tier(state["swing_pregate"]["flags"])[0],
    }
    p = materialize_entry(state, generated_at=GOLDEN_NOW).payload
    assert (
        p["shadow"]["sizing"]["tier"] == "reduced"
        and p["shadow"]["sizing"]["risk_bps_of_sleeve"] == 25
    )
    assert p["warnings"] == [
        "EARNINGS_DATE_UNKNOWN",
        "TIER_REDUCED_REGIME",
        "TIER_REDUCED_EARNINGS_UNKNOWN",
    ]
    assert p["degraded"] is False


def test_microstructure_warning_on_shadow():
    fetchers = kr_breakout_fetchers(
        kr_quote=lambda t, a: parse_basic("005930", kr_basic_payload(over_price="73,100"))
    )
    p = materialize_entry(_state(fetchers=fetchers), generated_at=GOLDEN_NOW).payload
    assert p["warnings"] == ["AFTERMARKET_ABOVE_LIMIT"] and p["degraded"] is False
    assert p["market_ref"]["after_market_price"] == 73100


def test_missing_pick_and_unknown_id_fail_closed():
    state = _state()
    state["swing_quant_pick"] = None
    m = materialize_entry(state, generated_at=GOLDEN_NOW)
    assert m.payload["reason_codes"] == ["VALIDATION_FAILED"]
    assert m.payload["decided_by"] == C.STAGE_VALIDATOR and m.payload["degraded"] is True
    assert m.payload["shadow"] is None and m.swing_eval is None
    state["swing_quant_pick"] = {"bracket_id": "B9", "tier": "standard"}
    assert materialize_entry(state, generated_at=GOLDEN_NOW).payload["reason_codes"] == [
        "VALIDATION_FAILED",
        "RG_UNKNOWN_ID",
    ]


def test_recheck_failure_is_validation_failed():
    state = _state()
    state["swing_quant"]["menu"][0]["limit"] = 73050
    p = materialize_entry(state, generated_at=GOLDEN_NOW).payload
    assert p["reason_codes"] == ["VALIDATION_FAILED", "RG_TICK"] and p["degraded"] is True


def test_standard_flags_without_pm_object_are_pm_miss():
    state = _state()
    state["swing_flags"] = C.RunFlags("off").to_state()
    m = materialize_entry(state, generated_at=GOLDEN_NOW)
    assert m.payload["action"] == C.ACTION_REVIEW and m.payload["reason_codes"] == ["PM_MISS"]
    assert m.payload["decided_by"] == C.STAGE_PM and m.payload["degraded"] is True
    assert m.swing_eval is None and m.payload["shadow"] is None


def test_never_raises():
    state = _state()
    state["swing_quant"] = {"garbage": True}
    m = materialize_entry(state, generated_at=GOLDEN_NOW)
    assert m.payload["action"] == C.ACTION_NO_TRADE and m.payload["reason_codes"] == [
        "VALIDATION_FAILED"
    ]
    assert m.payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
    assert m.payload["signal_date"] == "2026-09-17" and m.payload["market_ref"] is None
    assert materialize_early_exit(state, generated_at=GOLDEN_NOW).payload["reason_codes"] == [
        "VALIDATION_FAILED"
    ]


def test_early_exit_pregate():
    state = _state()
    state["swing_pregate"] = {
        "passed": False,
        "codes": ["NO_SETUP"],
        "warnings": [],
        "flags": {},
        "degraded": False,
    }
    m = materialize_early_exit(state, generated_at=GOLDEN_NOW)
    assert m.payload["reason_codes"] == ["NO_SETUP"] and m.payload["decided_by"] == C.STAGE_PRE_GATE
    assert m.payload["degraded"] is False and m.swing_eval is None and m.payload["shadow"] is None
    assert m.payload["market_ref"]["last_close"] == 71200
    state["swing_pregate"] = {
        "passed": False,
        "codes": ["DATA_STALE"],
        "warnings": [],
        "flags": {},
        "degraded": True,
    }
    assert materialize_early_exit(state, generated_at=GOLDEN_NOW).payload["degraded"] is True
    state["swing_pregate"] = {
        "passed": True,
        "codes": [],
        "warnings": [],
        "flags": {},
        "degraded": False,
    }
    assert materialize_early_exit(state, generated_at=GOLDEN_NOW).payload["reason_codes"] == [
        "VALIDATION_FAILED"
    ]


def test_markdown_headings_and_no_rating():
    md = materialize_entry(_state(), generated_at=GOLDEN_NOW).markdown
    headings = [
        "**Swing Decision**",
        "**Bracket**",
        "**Sizing**",
        "**Reason Codes**",
        "**Warnings**",
        "**Thesis**",
    ]
    positions = [md.index(h) for h in headings]
    assert positions == sorted(positions)
    assert (
        md.splitlines()[0] == "**Swing Decision**: NO_TRADE (decided by QUANT_ONLY; degraded: no)"
    )
    assert (
        "**Bracket**: B1 BREAKOUT — BUY_STOP_LIMIT trigger 72,400 / limit 73,000; "
        "stop 70,800 (ATR_1_0, 1.00×ATR); target 80,300 (HORIZON_CAP); R:R net 2.92; "
        "time stop 5; exit before none [shadow — not executable]"
    ) in md
    assert (
        "**Sizing**: tier standard; risk 50 bps of sleeve; max position 2000 bps; ADV 100 bps; "
        "risk/share 2,419; cost 30 bps"
    ) in md
    assert "(quant-only baseline — no thesis)" in md
    assert not NO_RATING_RE.search(md) and "TRADE_PLAN_JSON" not in md


def test_bracket_for_eval_from_payload():
    state = _state()
    m = materialize_entry(state, generated_at=GOLDEN_NOW)
    final = {**state, "swing_plan": m.payload, "swing_eval": m.swing_eval}
    expected = copy.deepcopy(GOLDEN_SHADOW)
    del expected["pm_decision"]
    assert bracket_for_eval(final) == expected
    assert bracket_for_eval({**final, "swing_eval": None}) is None
    cf = bracket_for_eval(
        {**final, "swing_eval": {"eval_source": "COUNTERFACTUAL", "bracket_id": "B2"}}
    )
    assert (
        cf["bracket_id"] == "B2"
        and cf["stop"]["price"] == 69700
        and cf["sizing"]["tier"] == "standard"
    )


def test_historical_and_dev_without_book_validate():
    hist = C.RunFlags("off", quant_only=True, historical=True)
    p = materialize_entry(
        _state(flags=hist, as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST), book=None),
        generated_at=GOLDEN_NOW,
    ).payload
    assert p["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "HISTORICAL"]
    assert p["warnings"] == ["KR_STATUS_NOT_PIT"] and p["long_term_holding"] is False
    assert p["shadow"]["exit_rules"]["time_exit_execution"] == "CLOSING_AUCTION"
    dev = C.RunFlags("off", quant_only=True, dev=True)
    p = materialize_entry(_state(flags=dev, book=None), generated_at=GOLDEN_NOW).payload
    assert p["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "DEV_MODE"]


def test_early_exit_keeps_codes_when_market_ref_is_unusable():
    state = _state()
    state["swing_pregate"] = {
        "passed": False,
        "codes": ["ILLIQUID"],
        "warnings": [],
        "flags": {},
        "degraded": False,
    }
    state["swing_quant"]["market_ref"]["last_close"] = 71250  # off the 100-won grid
    p = materialize_early_exit(state, generated_at=GOLDEN_NOW).payload
    assert (
        p["reason_codes"] == ["ILLIQUID"]
        and p["decided_by"] == C.STAGE_PRE_GATE
        and p["market_ref"] is None
    )


def test_early_exit_falls_back_when_market_ref_raises_arithmetic(monkeypatch):
    state = _state()
    state["swing_pregate"] = {
        "passed": False,
        "codes": ["ILLIQUID"],
        "warnings": [],
        "flags": {},
        "degraded": False,
    }
    real = validator.build_entry_plan

    def flaky(env, **kwargs):
        if kwargs.get("market_ref") is not None:
            raise decimal.InvalidOperation("absurd magnitude")
        return real(env, **kwargs)

    monkeypatch.setattr(validator, "build_entry_plan", flaky)
    p = materialize_early_exit(state, generated_at=GOLDEN_NOW).payload
    assert (
        p["reason_codes"] == ["ILLIQUID"]
        and p["decided_by"] == C.STAGE_PRE_GATE
        and p["market_ref"] is None
    )
