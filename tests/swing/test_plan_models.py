"""Emitted plan models (spec §5.3 invariants 1–9, §5.4, §5.7 settle line).

Every negative case changes only what it names and keeps every other invariant
satisfied (moving the stop also moves risk_per_share and
cancel_if_open_at_or_below; payload edits are re-hashed through
``finalize_entry_plan``), so each failure is attributable to one rule, which
the ``match=`` pins.
"""

from __future__ import annotations

import copy
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from tradingagents.swing import contract as C
from tradingagents.swing.quant.ticks import c_ceil, money_out
from tradingagents.swing.schemas import (
    PLAN_BRACKET_KEYS,
    SwingEntryPlan,
    SwingManagePlan,
    SwingSettleSummary,
    build_entry_plan,
    build_manage_plan,
    build_settle_summary,
    entry_envelope,
    finalize_entry_plan,
    finalize_manage_plan,
    manage_envelope,
    plan_id_for,
)

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
ALL_OK = dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)
NOT_USED = dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
US_SOURCES = {**ALL_OK,
              "kr_quote": C.SRC_OUT_OF_SCOPE, "kr_flow": C.SRC_OUT_OF_SCOPE,
              "kr_notices": C.SRC_OUT_OF_SCOPE, "dart": C.SRC_OUT_OF_SCOPE}
SHA = "1e45d64f10a582249a15f78a1cef18ddd32d934f0f1ea6856e1709d56f2a5d90"


def kr_bracket(*, trigger=72400, limit=73000, stop=70800, target=79100, cost=30, kind="BUY_STOP_LIMIT",
               rps=None, cancel_above="auto", cancel_below="auto", invalidation=71700,
               exit_before=None, exit_before_reason=None, risk_bps=50, max_position=2000, adv=100,
               setup="BREAKOUT", bracket_id="B1", rr=2.43, market="KR") -> dict:
    """The §3.9/§5.3 KR bracket; derived fields follow the edited ones unless given explicitly."""
    stop_limit = kind == "BUY_STOP_LIMIT"
    if rps is None:
        rps = money_out(Decimal(str(limit)) - Decimal(str(stop)) + c_ceil(limit, cost, market), market)
    return {
        "bracket_id": bracket_id,
        "setup": setup,
        "entry": {
            "kind": kind,
            "trigger_price": trigger if stop_limit else None,
            "limit_price": limit,
            "cancel_if_open_above": (limit if stop_limit else None) if cancel_above == "auto" else cancel_above,
            "cancel_if_open_at_or_below": stop if cancel_below == "auto" else cancel_below,
            "valid_sessions": 1,
            "arm_rule": "AFTER_OFFICIAL_OPEN",
        },
        "stop": {"price": stop, "basis": "ATR_1_0", "atr_multiple": 1.02,
                 "execution": "MARKET_ON_TOUCH_REGULAR"},
        "target": {"price": target, "basis": "RESISTANCE"},
        "exit_rules": {"time_stop_sessions": 5, "time_exit_execution": "CLOSING_AUCTION",
                       "exit_before": exit_before, "exit_before_reason": exit_before_reason,
                       "invalidation_close_below": invalidation, "min_hold_sessions": 2},
        "sizing": {"tier": "standard", "risk_bps_of_sleeve": risk_bps,
                   "max_position_bps_of_sleeve": max_position, "max_adv_participation_bps": adv,
                   "risk_per_share": rps, "cost_bps_roundtrip": cost},
        "rr_net": rr,
    }


def kr_market_ref(**over) -> dict:
    ref = {"last_close": 71200, "atr14": 2150.0, "adv20_shares": 580000,
           "adv20_value": 41200000000.0, "tick_size": 100.0, "day1_upper": 92500,
           "day1_lower": 49900, "after_market_price": 71400, "price_basis": "NOMINAL"}
    ref.update(over)
    return ref


def kr_env(**over) -> dict:
    kw = {"run_id": RUN_ID, "ticker": "005930.KS", "trade_date": date(2026, 9, 17),
          "signal_date": date(2026, 9, 17), "generated_at": GOLDEN_NOW,
          "long_term_holding": False, "sources": ALL_OK}
    kw.update(over)
    return entry_envelope(**kw)


def enter_kr(bracket: dict | None = None, market_ref: dict | None | str = "default",
             **kw) -> SwingEntryPlan:
    return build_entry_plan(
        kr_env(), action="ENTER", decided_by="PM", reason_codes=kw.pop("reason_codes", []),
        warnings=kw.pop("warnings", []),
        market_ref=kr_market_ref() if market_ref == "default" else market_ref,
        bracket=bracket if bracket is not None else kr_bracket(), setup_score=70, **kw,
    )


def shadow_of(bracket: dict, pm_decision: str | None = "ENTER") -> dict:
    return {"pm_decision": pm_decision, **bracket}


def shadow_kr(codes=("ENTRY_DISABLED",), decided_by="VALIDATOR", pm_decision="ENTER",
              bracket=None) -> SwingEntryPlan:
    return build_entry_plan(
        kr_env(), action="NO_TRADE", decided_by=decided_by, reason_codes=list(codes), warnings=[],
        market_ref=kr_market_ref(), shadow=shadow_of(bracket or kr_bracket(), pm_decision),
        setup_score=70,
    )


def us_bracket(**over) -> dict:
    b = {
        "bracket_id": "B1", "setup": "BREAKOUT",
        "entry": {"kind": "BUY_STOP_LIMIT", "trigger_price": 122.36, "limit_price": 123.45,
                  "cancel_if_open_above": 123.45, "cancel_if_open_at_or_below": 119.80,
                  "valid_sessions": 1, "arm_rule": "AFTER_OFFICIAL_OPEN"},
        "stop": {"price": 119.80, "basis": "ATR_1_0", "atr_multiple": 1.0,
                 "execution": "MARKET_ON_TOUCH_REGULAR"},
        "target": {"price": 131.50, "basis": "RESISTANCE"},
        "exit_rules": {"time_stop_sessions": 5, "time_exit_execution": "CLOSING_AUCTION",
                       "exit_before": None, "exit_before_reason": None,
                       "invalidation_close_below": 121.43, "min_hold_sessions": 2},
        "sizing": {"tier": "standard", "risk_bps_of_sleeve": 50, "max_position_bps_of_sleeve": 2000,
                   "max_adv_participation_bps": 100, "risk_per_share": 3.78, "cost_bps_roundtrip": 10},
        "rr_net": 2.09,
    }
    for path, value in over.items():
        section, key = path.split(".")
        b[section][key] = value
    return b


def us_shadow(bracket: dict | None = None) -> SwingEntryPlan:
    env = entry_envelope(run_id=RUN_ID, ticker="ACME", trade_date=date(2026, 9, 17),
                         signal_date=date(2026, 9, 16), generated_at=GOLDEN_NOW,
                         long_term_holding=False, sources=US_SOURCES)
    return build_entry_plan(
        env, action="NO_TRADE", decided_by="VALIDATOR",
        reason_codes=["ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "TOO_LATE"], warnings=[],
        market_ref={"last_close": 121.00, "atr14": 3.65, "adv20_shares": 2500000,
                    "adv20_value": 302500000.0, "tick_size": 0.01, "day1_upper": None,
                    "day1_lower": None, "after_market_price": None, "price_basis": "NOMINAL"},
        shadow=shadow_of(bracket or us_bracket()), setup_score=80,
    )


def dump(model) -> dict:
    return model.model_dump(mode="json")


def enter_kr_with_env(env: dict) -> SwingEntryPlan:
    return build_entry_plan(env, action="ENTER", decided_by="PM", reason_codes=[], warnings=[],
                            market_ref=kr_market_ref(), bracket=kr_bracket(), setup_score=70)


def rehash_entry(payload: dict) -> SwingEntryPlan:
    """Re-finalize an edited payload so only the edited rule can fail."""
    body = {k: v for k, v in payload.items() if k != "plan_id"}
    return finalize_entry_plan(body)


# --- SwingEntryPlan ------------------------------------------------------------------------------


def test_enter_kr_example_validates():
    plan = enter_kr()
    assert plan.action == "ENTER" and plan.decided_by == "PM"
    assert plan.stale_after.isoformat() == "2026-09-21T23:59:59+09:00"
    assert plan.degraded is False
    assert C.PLAN_ID_RE.fullmatch(plan.plan_id)
    assert plan.sizing.risk_per_share == 2419
    assert plan.rules_hash == "0dca08ac3a8a" and plan.rules_version == "swing-rules/1"
    assert plan.code_version == C.CODE_VERSION
    assert PLAN_BRACKET_KEYS == (
        "bracket_id", "setup", "entry", "stop", "target", "exit_rules", "sizing", "rr_net")
    assert SwingEntryPlan.model_validate(dump(plan)) == plan
    assert SwingEntryPlan.model_validate_json(plan.model_dump_json()) == plan


def test_invariant1_presence():
    for key in ("entry", "stop", "target", "exit_rules", "sizing",
                "bracket_id", "setup", "setup_score", "rr_net"):
        payload = dump(enter_kr())
        payload[key] = None
        with pytest.raises(ValidationError, match="invariant 1"):
            rehash_entry(payload)
    for score in (-1, 101):  # the informational setup_score is bounded 0..100
        payload = dump(enter_kr())
        payload["setup_score"] = score
        with pytest.raises(ValidationError, match="setup_score"):
            rehash_entry(payload)
    for score in (0, 100):
        payload = dump(enter_kr())
        payload["setup_score"] = score
        assert rehash_entry(payload).setup_score == score
    with pytest.raises(ValidationError, match="ENTER is decided by PM"):
        enter_kr(reason_codes=["PM_REGIME"])  # allowed for PM, but ENTER carries no code
    payload = dump(enter_kr())
    payload["decided_by"] = "RISK_GATE"
    with pytest.raises(ValidationError, match="ENTER is decided by PM"):
        rehash_entry(payload)
    with pytest.raises(ValidationError, match="invariant 1"):
        build_entry_plan(kr_env(), action="NO_TRADE", decided_by="PRE_GATE",
                         reason_codes=["NO_SETUP"], warnings=[], market_ref=kr_market_ref(),
                         bracket=kr_bracket(), setup_score=70)
    with pytest.raises(ValidationError, match="needs at least one reason code"):
        build_entry_plan(kr_env(), action="NO_TRADE", decided_by="PRE_GATE", reason_codes=[],
                         warnings=[])
    payload = dump(build_entry_plan(kr_env(), action="NO_TRADE", decided_by="PRE_GATE",
                                    reason_codes=["NO_SETUP"], warnings=[]))
    payload["bracket_id"] = "B1"
    with pytest.raises(ValidationError, match="invariant 1"):
        rehash_entry(payload)


def test_invariant2_price_order():
    with pytest.raises(ValidationError, match="invariant 2"):
        enter_kr(kr_bracket(stop=72500))  # above the 72,400 trigger
    payload = dump(enter_kr(kr_bracket(kind="LIMIT")))  # a valid LIMIT entry ...
    payload["entry"]["trigger_price"] = 72400  # ... that carries a trigger
    with pytest.raises(ValidationError, match="invariant 2"):
        rehash_entry(payload)


def test_invariant3_on_tick():
    with pytest.raises(ValidationError, match="invariant 3"):
        enter_kr(kr_bracket(limit=73050))
    assert enter_kr().sizing.risk_per_share == 2419  # 2,419 is off the 5-tick grid, never checked
    assert enter_kr(market_ref=kr_market_ref(after_market_price=71450)).market_ref.after_market_price == 71450
    with pytest.raises(ValidationError, match="invariant 3"):
        enter_kr(market_ref=kr_market_ref(last_close=71250))


def test_invariant4_kr_day1_limits():
    with pytest.raises(ValidationError, match="invariant 4"):
        enter_kr(kr_bracket(target=92600))
    with pytest.raises(ValidationError, match="invariant 4"):
        enter_kr(kr_bracket(stop=49800))
    with pytest.raises(ValidationError, match="invariant 4"):
        enter_kr(market_ref=None)


def test_invariant5_risk_per_share_exact():
    with pytest.raises(ValidationError, match="invariant 5"):
        enter_kr(kr_bracket(rps=2418))
    assert us_shadow().shadow.sizing.risk_per_share == 3.78
    with pytest.raises(ValidationError, match="invariant 5"):
        us_shadow(us_bracket(**{"sizing.risk_per_share": 3.79}))


def test_invariant6_cancel_fields():
    with pytest.raises(ValidationError, match="invariant 6"):
        enter_kr(kr_bracket(cancel_below=70700))
    with pytest.raises(ValidationError, match="invariant 6"):
        enter_kr(kr_bracket(cancel_above=72900))
    with pytest.raises(ValidationError, match="invariant 6"):
        enter_kr(kr_bracket(exit_before="2026-09-24"))  # a date without its reason
    plan = enter_kr(kr_bracket(exit_before="2026-09-24", exit_before_reason="EARNINGS"))
    assert plan.exit_rules.exit_before == date(2026, 9, 24)


def test_invariant7_plan_id():
    plan = enter_kr()
    edited = plan.model_copy(update={"stop": plan.stop.model_copy(update={"atr_multiple": 1.5})})
    with pytest.raises(ValidationError, match="invariant 7"):
        SwingEntryPlan.model_validate(dump(edited))
    payload = dump(plan)
    same = dict(payload, run_id="0" * 32, generated_at="2026-09-17T23:04:11+09:00",
                code_version="swing-9.9.9")
    assert plan_id_for(same) == plan_id_for(payload) == plan.plan_id
    assert SwingEntryPlan.model_validate(same).plan_id == plan.plan_id


def test_invariant8_shadow():
    assert shadow_kr().degraded is False
    payload = dump(enter_kr())
    payload["shadow"] = shadow_of(kr_bracket())
    with pytest.raises(ValidationError, match="invariant 8"):
        rehash_entry(payload)
    payload = dump(shadow_kr())
    payload["bracket_id"] = "B2"
    with pytest.raises(ValidationError, match="invariant 8"):
        rehash_entry(payload)
    with pytest.raises(ValidationError, match="invariant 8"):
        shadow_kr(codes=["NO_SETUP"], decided_by="PRE_GATE")
    with pytest.raises(ValidationError, match="invariant 8"):
        build_entry_plan(kr_env(), action="NO_TRADE", decided_by="VALIDATOR",
                         reason_codes=["ENTRY_DISABLED"], warnings=[], market_ref=kr_market_ref())
    with pytest.raises(ValidationError, match="invariant 8"):
        shadow_kr(codes=["ENTRY_DISABLED", "QUANT_ONLY"], decided_by="QUANT_ONLY", pm_decision=None)
    with pytest.raises(ValidationError, match="invariant 8"):
        shadow_kr(codes=["ENTRY_DISABLED"], decided_by="VALIDATOR", pm_decision=None)
    with pytest.raises(ValidationError, match="invariant 8"):
        shadow_kr(codes=["ENTRY_DISABLED"], decided_by="QUANT_ONLY", pm_decision=None)
    quant_only = shadow_kr(codes=["QUANT_ONLY", "ENTRY_DISABLED"], decided_by="QUANT_ONLY",
                           pm_decision=None)
    assert quant_only.shadow.pm_decision is None and quant_only.degraded is False


def test_shadow_bracket_is_checked_like_enter():
    with pytest.raises(ValidationError, match="invariant 2"):
        shadow_kr(bracket=kr_bracket(stop=72500))
    with pytest.raises(ValidationError, match="invariant 5"):
        shadow_kr(bracket=kr_bracket(rps=2420))


def test_invariant9_degraded():
    payload = dump(enter_kr())
    payload["degraded"] = True
    with pytest.raises(ValidationError, match="invariant 9"):
        rehash_entry(payload)
    assert enter_kr(warnings=["CATALYST_ANALYST_MISS"]).degraded is True


def test_decided_by_must_be_allowed():
    with pytest.raises(ValidationError, match="not an allowed stage"):
        build_entry_plan(kr_env(), action="NO_TRADE", decided_by="VALIDATOR",
                         reason_codes=["NO_SETUP"], warnings=[])
    plan = build_entry_plan(kr_env(sources=NOT_USED), action="REVIEW", decided_by="RUNNER",
                            reason_codes=["PIPELINE_NOT_READY"], warnings=[])
    assert plan.decided_by == "RUNNER"


@pytest.mark.parametrize(
    "edit",
    [{"risk_bps": 0}, {"risk_bps": 101}, {"max_position": 2501}, {"adv": 201}, {"cost": 4},
     {"cost": 101}],
)
def test_bps_bounds(edit):
    with pytest.raises(ValidationError):
        enter_kr(kr_bracket(**edit))


def test_nan_and_inf_rejected():
    payload = dump(enter_kr())
    payload["market_ref"]["atr14"] = float("nan")
    with pytest.raises(ValidationError):
        SwingEntryPlan.model_validate(payload)
    payload = dump(enter_kr())
    payload["rr_net"] = float("inf")
    with pytest.raises(ValidationError):
        SwingEntryPlan.model_validate(payload)
    with pytest.raises(ValueError):  # canonical_json refuses NaN before validation
        enter_kr(market_ref=kr_market_ref(atr14=float("nan")))


def test_market_typed_prices():
    with pytest.raises(ValidationError, match="market-typed"):
        enter_kr(kr_bracket(limit=73000.0, cancel_above=73000.0))
    with pytest.raises(ValidationError, match="market-typed"):
        us_shadow(us_bracket(**{"target.price": 131.505}))
    with pytest.raises(ValidationError, match="market-typed"):
        us_shadow(us_bracket(**{"target.price": 131}))
    with pytest.raises(ValidationError):
        enter_kr(kr_bracket(target=True))


def test_absurd_prices_fail_closed_as_validation_errors():
    # pydantic converts only ValueError/AssertionError: a Decimal ArithmeticError must not escape
    with pytest.raises(ValidationError, match="market-typed"):  # US quantize(0.01): InvalidOperation
        us_shadow(us_bracket(**{"target.price": 1e26}))
    with pytest.raises(ValidationError, match="invariant 3"):  # KR % tick: DivisionImpossible
        enter_kr(kr_bracket(target=10**40))
    with pytest.raises(ValidationError, match="invariant 3"):
        enter_kr(market_ref=kr_market_ref(last_close=10**40))
    with pytest.raises(ValidationError, match="previous_stop_price"):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], env=m_env(previous_stop_price=10**300))


def test_sources_keys_are_exact():
    sources = {k: v for k, v in ALL_OK.items() if k != "earnings"}
    with pytest.raises(ValidationError, match="sources"):
        enter_kr_with_env(kr_env(sources=sources))
    with pytest.raises(ValidationError):
        enter_kr_with_env(kr_env(sources={**ALL_OK, "foo": "OK"}))


def test_ticker_market_currency_consistency():
    env = kr_env()
    with pytest.raises(ValidationError, match="market US does not match"):
        enter_kr_with_env(dict(env, market="US", currency="USD"))
    with pytest.raises(ValidationError, match="currency USD does not match"):
        enter_kr_with_env(dict(env, currency="USD"))


def test_stale_after_follows_signal_date():
    env = kr_env()
    with pytest.raises(ValidationError, match="stale_after"):
        enter_kr_with_env(dict(env, stale_after="2026-09-22T23:59:59+09:00"))


def test_finalize_rejects_non_canonical_payload():
    with pytest.raises(ValueError):
        enter_kr(market_ref=kr_market_ref(atr14=2150))  # int where the dump writes 2150.0
    payload = dump(enter_kr())
    payload["generated_at"] = "2026-09-17T14:00:00+00:00"  # pydantic writes ...Z
    with pytest.raises(ValueError, match="not canonical"):
        rehash_entry(payload)
    with pytest.raises(ValueError, match="must not carry plan_id"):
        finalize_entry_plan(dump(enter_kr()))


def test_envelope_renders_utc_clock_like_pydantic():
    env = kr_env(generated_at=datetime(2026, 9, 17, 14, 0, tzinfo=timezone.utc))
    assert env["generated_at"] == "2026-09-17T14:00:00Z"
    assert enter_kr_with_env(env).generated_at == GOLDEN_NOW
    with pytest.raises(ValueError):
        kr_env(generated_at=datetime(2026, 9, 17, 23, 0))


def test_review_pipeline_not_ready_payload():
    plan = build_entry_plan(kr_env(sources=NOT_USED), action="REVIEW", decided_by="RUNNER",
                            reason_codes=["PIPELINE_NOT_READY"], warnings=[])
    assert plan.degraded is True
    assert plan.market_ref is None and plan.shadow is None and plan.entry is None
    assert set(plan.sources.values()) == {"NOT_USED"}


def test_warnings_are_ordered_and_deduplicated_by_build():
    plan = enter_kr(warnings=["STATIC_VI_NEAR", "EARNINGS_DATE_UNKNOWN", "STATIC_VI_NEAR"])
    assert plan.warnings == ["EARNINGS_DATE_UNKNOWN", "STATIC_VI_NEAR"]


def test_json_has_bare_strings():
    text = enter_kr().model_dump_json()
    assert '"action":"ENTER"' in text
    assert "Literal" not in text and "Enum" not in text


def test_build_does_not_alias_caller_dicts():
    bracket = kr_bracket()
    before = copy.deepcopy(bracket)
    enter_kr(bracket)
    assert bracket == before


# --- SwingManagePlan -----------------------------------------------------------------------------


def m_env(**over) -> dict:
    kw = {"run_id": RUN_ID, "ticker": "247540.KQ", "trade_date": date(2026, 9, 17),
          "signal_date": date(2026, 9, 17), "generated_at": GOLDEN_NOW, "sources": ALL_OK,
          "position_id": "swp-0001", "entry_plan_id": "sw1-3f2a0c9d11e4b7a2",
          "position_snapshot_sha": SHA, "previous_stop_price": 112100, "exit_before": None}
    kw.update(over)
    return manage_envelope(**kw)


def manage(action, decided_by, codes, warnings=(), env=None, **kw) -> SwingManagePlan:
    return build_manage_plan(env or m_env(), action=action, decided_by=decided_by,
                             reason_codes=list(codes), warnings=list(warnings), **kw)


def test_manage_invariants():
    hold = manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"])
    assert hold.degraded is False
    assert hold.stale_after.isoformat() == "2026-09-18T09:00:00+09:00"
    degraded_hold = manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], ["NOTICES_UNVERIFIED"])
    assert degraded_hold.degraded is True
    payload = dump(degraded_hold)
    payload["degraded"] = False
    with pytest.raises(ValidationError, match="invariant 9"):
        finalize_manage_plan({k: v for k, v in payload.items() if k != "plan_id"})
    with pytest.raises(ValidationError, match="REVIEW carries no execution"):
        manage("REVIEW", "MANAGE_RULES", ["DATA_STALE"], execution="NEXT_OPEN")
    with pytest.raises(ValidationError, match="forced_by"):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], forced_by="STOP_BREACHED")
    exit_plan = manage("EXIT", "MANAGE_RULES", ["STOP_BREACHED"], forced_by="STOP_BREACHED",
                       execution="NEXT_OPEN", sell_pct_of_remaining=100)
    assert exit_plan.degraded is False
    dev = manage("REVIEW", "VALIDATOR", ["DEV_MODE"], ["NOTICES_UNVERIFIED"],
                 forced_by="STOP_BREACHED", shadow_action="EXIT")
    assert dev.degraded is False
    with pytest.raises(ValidationError, match="TIGHTEN_STOP carries new_stop_price"):
        manage("TIGHTEN_STOP", "REVIEWER", ["REVIEW_PROTECT_GAIN"])
    with pytest.raises(ValidationError, match="one tick above"):
        manage("TIGHTEN_STOP", "REVIEWER", ["REVIEW_PROTECT_GAIN"], new_stop_price=112100)
    with pytest.raises(ValidationError, match="TAKE_PARTIAL"):
        manage("TAKE_PARTIAL", "REVIEWER", ["REVIEW_STALLING_BELOW_RESISTANCE"],
               execution="NEXT_OPEN", sell_pct_of_remaining=100)
    with pytest.raises(ValidationError):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], env=m_env(position_snapshot_sha=SHA[:-1]))


def test_manage_more_invariants():
    assert manage("TIGHTEN_STOP", "REVIEWER", ["REVIEW_PROTECT_GAIN"],
                  new_stop_price=118900).new_stop_price == 118900
    with pytest.raises(ValidationError, match="invariant 3"):
        manage("TIGHTEN_STOP", "REVIEWER", ["REVIEW_PROTECT_GAIN"], new_stop_price=118950)
    assert manage("HOLD", "REVIEWER", ["DISCRETIONARY_DISABLED"],
                  shadow_action="TIGHTEN_STOP").shadow_action == "TIGHTEN_STOP"
    with pytest.raises(ValidationError, match="DISCRETIONARY_DISABLED"):
        manage("HOLD", "REVIEWER", ["DISCRETIONARY_DISABLED"])
    with pytest.raises(ValidationError, match="shadow_action only"):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], shadow_action="EXIT")
    with pytest.raises(ValidationError, match="a forced code makes the action EXIT"):
        manage("EXIT", "MANAGE_RULES", ["STOP_BREACHED"], execution="NEXT_OPEN",
               sell_pct_of_remaining=100)
    with pytest.raises(ValidationError, match="--dev manage"):
        manage("REVIEW", "VALIDATOR", ["DEV_MODE"])
    with pytest.raises(ValidationError, match="not an allowed stage"):
        manage("REVIEW", "VALIDATOR", ["DEV_MODE", "STOP_BREACHED"], shadow_action="EXIT")
    reviewer_exit = manage("EXIT", "REVIEWER", ["REVIEW_SETUP_FAILED"], execution="NEXT_OPEN",
                           sell_pct_of_remaining=100)
    assert reviewer_exit.forced_by is None
    # an off-tick or fractional KR stop cannot reach a plan: the book must refuse it first
    with pytest.raises(ValidationError, match="previous_stop_price"):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], env=m_env(previous_stop_price=112150))
    with pytest.raises(ValidationError, match="market-typed"):
        manage("HOLD", "MANAGE_RULES", ["NO_CHANGE"], env=m_env(previous_stop_price=112100.0))


def test_manage_review_pipeline_not_ready():
    plan = manage("REVIEW", "RUNNER", ["PIPELINE_NOT_READY"], env=m_env(sources=NOT_USED))
    assert plan.degraded is True and plan.mode == "manage"
    assert plan.position_snapshot_sha == SHA
    assert SwingManagePlan.model_validate(dump(plan)) == plan


# --- SwingSettleSummary ---------------------------------------------------------------------------


def test_settle_summary():
    zero = build_settle_summary(as_of=GOLDEN_NOW, settled=0, still_pending=0, voided=0, errors=0,
                                run_id=RUN_ID)
    assert dump(zero) == {"schema_version": 1, "pipeline": "swing", "mode": "settle",
                          "as_of": "2026-09-17T23:00:00+09:00", "settled": 0, "still_pending": 0,
                          "voided": 0, "errors": 0, "run_id": RUN_ID,
                          "code_version": C.CODE_VERSION}
    with pytest.raises(ValidationError):
        build_settle_summary(as_of=GOLDEN_NOW, settled=0, still_pending=0, voided=0, errors=-1,
                             run_id=RUN_ID)
    with pytest.raises(ValidationError):
        build_settle_summary(as_of=GOLDEN_NOW, settled=0, still_pending=0, voided=0, errors=0,
                             run_id="nope")
    with pytest.raises(ValidationError):
        build_settle_summary(as_of=datetime(2026, 9, 17, 23, 0), settled=0, still_pending=0,
                             voided=0, errors=0, run_id=RUN_ID)
    with pytest.raises(ValidationError):
        SwingSettleSummary.model_validate({**dump(zero), "extra": 1})
