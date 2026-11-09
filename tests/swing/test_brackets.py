"""Bracket candidates, menu ranking, sizing and plan sub-models (spec §3.9, §3.12, §5.3)."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tradingagents.swing import contract as C, schemas
from tradingagents.swing.quant import brackets as B
from tradingagents.swing.quant.ticks import floor_tick, to_dec
from tradingagents.swing.quant.types import EntryCandidate, GateResult, SetupHit, StructureStop

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
NO_EVENTS = {5: (None, None), 7: (None, None)}


def _setup(kind: str, ts: int, trigger, limit, stops=(), invalidation=None, score=80) -> SetupHit:
    return SetupHit(
        setup_id="S1",
        kind=kind,
        time_stop=ts,
        entries=(
            EntryCandidate("E1", "BUY_STOP_LIMIT", Decimal(str(trigger)), Decimal(str(limit))),
        ),
        structure_stops=tuple(
            StructureStop(label, Decimal(str(level)), Decimal(str(price)))
            for label, level, price in stops
        ),
        invalidation=None if invalidation is None else Decimal(str(invalidation)),
        score=score,
        evidence={},
    )


def _kr_breakout_setup() -> SetupHit:
    return _setup("BREAKOUT", 5, 72400, 73000, [("LL10", 70100, 69600)], 71700, 80)


def _kr_breakout_candidates():
    return B.enumerate_candidates(
        [_kr_breakout_setup()],
        atr=Decimal(2200),
        market="KR",
        pivot_highs=[Decimal(72300)],
        hh55=Decimal(72300),
        hh250=Decimal(72300),
        exit_before_by_ts=NO_EVENTS,
    )


def test_spec_example_numbers():
    setup = _setup("BREAKOUT", 5, 72400, 73000, (), 71700, 70)
    b10, b15 = B.enumerate_candidates(
        [setup],
        atr=Decimal(2150),
        market="KR",
        pivot_highs=[],
        hh55=Decimal(79400),
        hh250=Decimal(79400),
        exit_before_by_ts=NO_EVENTS,
    )
    assert (b10.stop, b10.stop_basis, b10.stop_atr_multiple) == (
        Decimal(70800),
        "ATR_1_0",
        Decimal("1.02"),
    )
    assert (b10.c_ceil, b10.risk_per_share) == (Decimal(219), Decimal(2419))
    assert (b10.target, b10.target_basis) == (Decimal(79100), "RESISTANCE")
    assert b10.rr_net_exact == pytest.approx(Decimal("2.4311699049"), abs=Decimal("1e-9"))
    assert b10.rr_net == 2.43
    assert b10.invalidation_close_below == Decimal(71700)
    assert (b15.stop, b15.stop_basis, b15.risk_per_share) == (
        Decimal(69700),
        "ATR_1_5",
        Decimal(3519),
    )
    assert b15.stop_atr_multiple == Decimal("1.53")
    assert b15.rr_net_exact == pytest.approx(Decimal("1.6712134129"), abs=Decimal("1e-9"))
    # even at the horizon cap 80,200 the 1.5-ATR stop stays below 2.0
    assert floor_tick(B.horizon_cap(Decimal(73000), Decimal(2150), 5), "KR") == Decimal(80200)
    assert B.rr_net_exact(
        Decimal(73000), Decimal(69700), Decimal(80200), Decimal(219)
    ) == pytest.approx(Decimal("1.9838022165"), abs=Decimal("1e-9"))


def test_kr_breakout_candidates():
    cands = _kr_breakout_candidates()
    assert [(b.order, b.stop, b.stop_basis) for b in cands] == [
        (0, Decimal(70800), "ATR_1_0"),
        (1, Decimal(69700), "ATR_1_5"),
        (2, Decimal(69600), "STRUCTURE"),
    ]
    assert all((b.target, b.target_basis) == (Decimal(80300), "HORIZON_CAP") for b in cands)
    assert [b.risk_per_share for b in cands] == [Decimal(2419), Decimal(3519), Decimal(3619)]
    expected = [Decimal("2.9272426623"), Decimal("2.0122193805"), Decimal("1.9566178502")]
    for b, rr in zip(cands, expected, strict=True):
        assert b.rr_net_exact == pytest.approx(rr, abs=Decimal("1e-9"))
    assert [b.rr_net for b in cands] == [2.92, 2.01, 1.95]
    assert [b.stop_atr_multiple for b in cands] == [
        Decimal("1.00"),
        Decimal("1.50"),
        Decimal("1.55"),
    ]
    assert all(b.bracket_id is None and b.setup_id == "S1" and b.entry_label == "E1" for b in cands)
    assert all(b.invalidation_close_below == Decimal(71700) for b in cands)


def test_kr_pullback_candidates():
    setup = _setup("PULLBACK", 7, 72200, 72800, [("PULLBACK_LOW", 69900, 69400)], 69500, 100)
    b10, b15, bst = B.enumerate_candidates(
        [setup],
        atr=Decimal(2200),
        market="KR",
        pivot_highs=[Decimal(78700)],
        hh55=Decimal(78700),
        hh250=Decimal(78700),
        exit_before_by_ts=NO_EVENTS,
    )
    assert (b10.stop, b10.target, b10.target_basis) == (
        Decimal(70600),
        Decimal(78400),
        "RESISTANCE",
    )
    assert b10.rr_net_exact == pytest.approx(Decimal("2.2244729227"), abs=Decimal("1e-9"))
    assert b10.invalidation_close_below is None  # 69,500 is not above the 70,600 stop
    assert b15.stop == Decimal(69500)
    assert b15.rr_net_exact == pytest.approx(Decimal("1.5291275931"), abs=Decimal("1e-9"))
    assert b15.invalidation_close_below is None  # equal to the stop: not above it
    assert (bst.stop, bst.stop_basis) == (Decimal(69400), "STRUCTURE")
    assert bst.rr_net_exact == pytest.approx(Decimal("1.4868748273"), abs=Decimal("1e-9"))
    assert bst.invalidation_close_below == Decimal(69500)


def test_us_breakout_candidates():
    setup = _setup("BREAKOUT", 5, "121.11", "121.77", [("LL10", "118.90", "118.46")], "120.55", 100)
    b10, b15, bst = B.enumerate_candidates(
        [setup],
        atr=to_dec("2.2"),
        market="US",
        pivot_highs=[Decimal("121.10")],
        hh55=Decimal("121.10"),
        hh250=Decimal("121.10"),
        exit_before_by_ts=NO_EVENTS,
    )
    assert (b10.stop, b10.target, b10.target_basis) == (
        Decimal("119.57"),
        Decimal("129.14"),
        "HORIZON_CAP",
    )
    assert (b10.c_ceil, b10.risk_per_share) == (Decimal("0.13"), Decimal("2.33"))
    assert b10.rr_net_exact == pytest.approx(Decimal("3.1072961373"), abs=Decimal("1e-9"))
    assert b10.rr_net == 3.10
    assert b15.stop == Decimal("118.47")
    assert b15.rr_net_exact == pytest.approx(Decimal("2.1107871720"), abs=Decimal("1e-9"))
    assert bst.stop == Decimal("118.46")
    assert bst.rr_net_exact == pytest.approx(Decimal("2.1046511628"), abs=Decimal("1e-9"))


def test_float_noise_does_not_cross_a_tick():
    noisy = 2.2000000000000455  # H − L of 2-dp prices in float
    raw = floor_tick(Decimal(121.77 - noisy), "US")  # exact binary expansion of 119.56999999999995
    assert raw == Decimal("119.56")
    setup = _setup("BREAKOUT", 5, "121.11", "121.77", (), None, 100)
    (b10, _b15) = B.enumerate_candidates(
        [setup],
        atr=to_dec(noisy),
        market="US",
        pivot_highs=[],
        hh55=Decimal("121.10"),
        hh250=Decimal("121.10"),
        exit_before_by_ts=NO_EVENTS,
    )
    assert b10.stop == Decimal("119.57")
    assert b10.risk_per_share == Decimal("2.33")


def test_hh15_is_never_a_resistance():
    got = B.resistances_above(
        Decimal(73000),
        pivot_highs=[Decimal(72300), Decimal(75000), Decimal(79400)],
        hh55=Decimal(79400),
        hh250=Decimal(81000),
    )
    assert got == [
        Decimal(75000),
        Decimal(79400),
        Decimal(81000),
    ]  # ascending, de-duplicated, > limit
    assert (
        B.resistances_above(
            Decimal(73000), pivot_highs=[], hh55=Decimal(73000), hh250=Decimal(73000)
        )
        == []
    )
    # a resistance just above the limit drags the target below it (the candidate then fails the gate)
    target, basis = B.target_for(Decimal(73000), Decimal(2200), 5, [Decimal(73100)], "KR")
    assert (target, basis) == (Decimal(72800), "RESISTANCE")


def test_stop_candidates_skip_duplicates_and_stops_above_limit():
    setup = _setup(
        "BREAKOUT",
        5,
        72400,
        73000,
        [("PIVOT_LOW", 71000, 70800), ("LL10", 70100, 69600), ("X", 74000, 73500)],
        71700,
    )
    got = B.stop_candidates(setup, setup.entries[0], Decimal(2200), "KR")
    assert got == [
        (Decimal(70800), "ATR_1_0"),
        (Decimal(69700), "ATR_1_5"),
        (Decimal(69600), "STRUCTURE"),
    ]


def test_rank_menu_order_and_ids():
    base = _kr_breakout_candidates()[0]

    def cand(order, rr, mult, score):
        return dataclasses.replace(
            base,
            order=order,
            rr_net_exact=Decimal(rr),
            stop_atr_multiple=Decimal(mult),
            setup_score=score,
        )

    cands = [
        cand(0, "2.5", "1.00", 80),
        cand(1, "3.0", "1.50", 80),
        cand(2, "2.5", "1.00", 90),
        cand(3, "2.5", "1.20", 99),
        cand(4, "2.5", "1.00", 90),
        cand(5, "1.0", "1.00", 99),
        cand(6, "2.1", "1.00", 50),
        cand(7, "2.2", "1.00", 50),
        cand(8, "2.3", "1.00", 50),
    ]
    ok, bad = GateResult(True, ()), GateResult(False, ("RG_RR",), degraded=True)
    results = [ok, ok, ok, ok, ok, bad, ok, ok, ok]
    menu = B.rank_menu(cands, results)
    assert [b.order for b in menu] == [
        1,
        2,
        4,
        0,
        3,
        8,
    ]  # rr desc, multiple asc, score desc, order asc
    assert [b.bracket_id for b in menu] == ["B1", "B2", "B3", "B4", "B5", "B6"]
    assert B.rank_menu(cands, [bad] * len(cands)) == []


def test_build_menu_keeps_every_candidate_with_its_codes():
    def fake_check(b, ctx):
        return GateResult(
            b.stop_basis != "STRUCTURE", () if b.stop_basis != "STRUCTURE" else ("RG_RR",)
        )

    menu, audit = B.build_menu(
        [_kr_breakout_setup()],
        atr=Decimal(2200),
        market="KR",
        pivot_highs=[Decimal(72300)],
        hh55=Decimal(72300),
        hh250=Decimal(72300),
        exit_before_by_ts=NO_EVENTS,
        ctx=None,
        check=fake_check,
    )
    assert [(b.bracket_id, b.stop) for b in menu] == [
        ("B1", Decimal(70800)),
        ("B2", Decimal(69700)),
    ]
    assert [(row["stop"], row["codes"]) for row in audit] == [
        (70800, []),
        (69700, []),
        (69600, ["RG_RR"]),
    ]
    assert all(row["bracket_id"] is None for row in audit)
    C.canonical_json(audit)


def test_exit_before_is_taken_per_time_stop():
    cands = B.enumerate_candidates(
        [_kr_breakout_setup()],
        atr=Decimal(2200),
        market="KR",
        pivot_highs=[],
        hh55=Decimal(72300),
        hh250=Decimal(72300),
        exit_before_by_ts={5: (date(2026, 9, 24), "EARNINGS_WINDOW_EST")},
    )
    assert {(b.exit_before, b.exit_before_reason) for b in cands} == {
        (date(2026, 9, 24), "EARNINGS_WINDOW_EST")
    }


def test_sizing_examples():
    b1 = _kr_breakout_candidates()[0]
    std = B.sizing_for(b1, tier="standard", market="KR", gap_p99_adverse=0.0)
    assert std == {
        "tier": "standard",
        "risk_bps_of_sleeve": 50,
        "max_position_bps_of_sleeve": 2000,
        "max_adv_participation_bps": 100,
        "risk_per_share": 2419,
        "cost_bps_roundtrip": 30,
    }
    raw = int(3 * 50 / (2200 / 73000))
    assert raw == 4977  # capped at 2000
    assert (
        B.sizing_for(b1, tier="reduced", market="KR", gap_p99_adverse=0.0)["risk_bps_of_sleeve"]
        == 25
    )
    assert (
        B.sizing_for(b1, tier="standard", market="KR", gap_p99_adverse=0.10)[
            "max_position_bps_of_sleeve"
        ]
        == 1500
    )  # floor(150 / 0.10)
    assert (
        B.sizing_for(b1, tier="standard", market="KR", gap_p99_adverse=float("nan"))[
            "max_position_bps_of_sleeve"
        ]
        == 2000
    )

    us = _setup("BREAKOUT", 5, "121.11", "121.77", (), None, 100)
    (u10, _u15) = B.enumerate_candidates(
        [us],
        atr=Decimal("2.2"),
        market="US",
        pivot_highs=[],
        hh55=Decimal("121.10"),
        hh250=Decimal("121.10"),
        exit_before_by_ts=NO_EVENTS,
    )
    us_sizing = B.sizing_for(u10, tier="standard", market="US", gap_p99_adverse=0.0)
    assert int(3 * 50 / (2.2 / 121.77)) == 8302
    assert us_sizing["max_position_bps_of_sleeve"] == 2000
    assert us_sizing["cost_bps_roundtrip"] == 10
    assert us_sizing["risk_per_share"] == 2.33


def _kr_market_ref() -> dict:
    return {
        "last_close": 71200,
        "atr14": 2200.0,
        "adv20_shares": 580000,
        "adv20_value": 41296000000.0,
        "tick_size": 100.0,
        "day1_upper": 92500,
        "day1_lower": 49900,
        "after_market_price": 71400,
        "price_basis": "NOMINAL",
    }


def test_plan_bracket_shape_validates():
    b1 = _kr_breakout_candidates()[0].with_id("B1")
    plan = B.plan_bracket(b1, market="KR", tier="standard", exit_at_close=None, gap_p99_adverse=0.0)
    assert tuple(plan) == schemas.PLAN_BRACKET_KEYS
    assert plan["entry"] == {
        "kind": "BUY_STOP_LIMIT",
        "trigger_price": 72400,
        "limit_price": 73000,
        "cancel_if_open_above": 73000,
        "cancel_if_open_at_or_below": 70800,
        "valid_sessions": 1,
        "arm_rule": "AFTER_OFFICIAL_OPEN",
    }
    assert plan["stop"] == {
        "price": 70800,
        "basis": "ATR_1_0",
        "atr_multiple": 1.0,
        "execution": "MARKET_ON_TOUCH_REGULAR",
    }
    assert plan["target"] == {"price": 80300, "basis": "HORIZON_CAP"}
    assert plan["exit_rules"] == {
        "time_stop_sessions": 5,
        "time_exit_execution": "CLOSING_AUCTION",
        "exit_before": None,
        "exit_before_reason": None,
        "invalidation_close_below": 71700,
        "min_hold_sessions": 2,
    }
    assert plan["rr_net"] == 2.92
    assert (
        B.plan_bracket(b1, market="KR", tier="standard", exit_at_close=False, gap_p99_adverse=0.0)[
            "exit_rules"
        ]["time_exit_execution"]
        == "NEXT_OPEN"
    )
    assert (
        B.plan_bracket(b1, market="KR", tier="standard", exit_at_close=True, gap_p99_adverse=0.0)[
            "exit_rules"
        ]["time_exit_execution"]
        == "CLOSING_AUCTION"
    )

    envelope = schemas.entry_envelope(
        run_id=RUN_ID,
        ticker="005930.KS",
        trade_date=date(2026, 9, 17),
        signal_date=date(2026, 9, 17),
        generated_at=GOLDEN_NOW,
        long_term_holding=False,
        sources=dict.fromkeys(C.SOURCE_KEYS, "OK"),
    )
    model = schemas.build_entry_plan(
        envelope,
        action="NO_TRADE",
        decided_by="QUANT_ONLY",
        reason_codes=["QUANT_ONLY", "ENTRY_DISABLED"],
        warnings=[],
        market_ref=_kr_market_ref(),
        shadow={**plan, "pm_decision": None},
        setup_score=b1.setup_score,
    )
    assert model.shadow.bracket_id == "B1"
    assert (model.bracket_id, model.setup, model.rr_net, model.setup_score) == (
        "B1",
        "BREAKOUT",
        2.92,
        80,
    )
    assert model.degraded is False
