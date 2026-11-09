"""P1-01: shared quant types round-trip through JSON-native state; synthetic frames are well-formed."""

from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd

from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    kr_pullback_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.swing import contract as C
from tradingagents.swing.quant.ticks import D
from tradingagents.swing.quant.types import (
    Bracket,
    EntryCandidate,
    EventItem,
    GateResult,
    QuantSnapshot,
    SetupHit,
    StructureStop,
    blank_snapshot,
)

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
SIX_COLUMNS = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]


def _kr_bracket() -> Bracket:
    return Bracket(
        bracket_id="B1", order=0, setup_id="S1", setup=C.SETUP_BREAKOUT, entry_label="E1",
        entry_kind=C.ENTRY_BUY_STOP_LIMIT, trigger=D(72400), limit=D(73000), stop=D(70800),
        stop_basis=C.STOP_ATR_1_0, stop_atr_multiple=Decimal("1.00"), target=D(80300),
        target_basis=C.TARGET_HORIZON_CAP, c_ceil=D(219), risk_per_share=D(2419),
        rr_net_exact=(D(80300) - D(73000) - D(219)) / D(2419), time_stop=5, exit_before=None,
        exit_before_reason=None, invalidation_close_below=D(71700), setup_score=80,
    )


def _us_bracket() -> Bracket:
    return Bracket(
        bracket_id="B1", order=0, setup_id="S1", setup=C.SETUP_BREAKOUT, entry_label="E1",
        entry_kind=C.ENTRY_BUY_STOP_LIMIT, trigger=D("121.11"), limit=D("121.77"),
        stop=D("119.57"), stop_basis=C.STOP_ATR_1_0, stop_atr_multiple=Decimal("1.00"),
        target=D("129.14"), target_basis=C.TARGET_HORIZON_CAP, c_ceil=D("0.13"),
        risk_per_share=D("2.33"),
        rr_net_exact=(D("129.14") - D("121.77") - D("0.13")) / D("2.33"), time_stop=5,
        exit_before=date(2026, 9, 24), exit_before_reason=C.EXIT_BEFORE_EARNINGS,
        invalidation_close_below=D("120.55"), setup_score=90,
    )


def test_bracket_state_round_trip():
    kr = _kr_bracket()
    assert str(kr.rr_net_exact).startswith("2.9272")
    state = kr.to_state("KR")
    for key in ("trigger", "limit", "stop", "target", "c_ceil", "risk_per_share",
                "invalidation_close_below"):
        assert type(state[key]) is int, key
    assert (state["limit"], state["stop"], state["c_ceil"], state["risk_per_share"]) == (
        73000, 70800, 219, 2419)
    assert state["rr_net"] == 2.92
    assert kr.rr_net == 2.92
    assert state["rr_net_exact"] == str(kr.rr_net_exact)
    assert state["stop_atr_multiple"] == 1.0
    assert Bracket.from_state(state) == kr
    assert Bracket.from_state(json.loads(C.canonical_json(state))) == kr
    assert Bracket.from_state({**state, "codes": ["RG_RR"]}) == kr

    us = _us_bracket()
    us_state = us.to_state("US")
    assert (us_state["limit"], us_state["stop"], us_state["c_ceil"], us_state["risk_per_share"]) == (
        121.77, 119.57, 0.13, 2.33)
    assert type(us_state["limit"]) is float
    assert us_state["rr_net"] == 3.10
    assert us_state["exit_before"] == "2026-09-24"
    assert Bracket.from_state(us_state) == us
    assert Bracket.from_state(json.loads(C.canonical_json(us_state))) == us

    assert kr.with_id("B2").bracket_id == "B2"
    assert kr.with_id("B2").limit == kr.limit


def test_setup_and_event_round_trip():
    hit = SetupHit(
        setup_id="S1", kind=C.SETUP_BREAKOUT, time_stop=5,
        entries=(EntryCandidate("E1", C.ENTRY_BUY_STOP_LIMIT, D(72400), D(73000)),
                 EntryCandidate("E2", C.ENTRY_LIMIT, None, D(70500))),
        structure_stops=(StructureStop("LL10", D(70100.0), D(69600)),),
        invalidation=D(71700), score=80,
        evidence={"close": 71200.0, "rs_state": C.RS_NEUTRAL, "rejection_day": False},
    )
    state = hit.to_state("KR")
    assert state["entries"][0] == {"label": "E1", "kind": C.ENTRY_BUY_STOP_LIMIT, "trigger": 72400,
                                   "limit": 73000}
    assert state["entries"][1]["trigger"] is None
    assert state["structure_stops"] == [{"label": "LL10", "level": 70100.0, "price": 69600}]
    assert SetupHit.from_state(state) == hit
    assert SetupHit.from_state(json.loads(C.canonical_json(state))) == hit

    event = EventItem(kind=C.EXIT_BEFORE_EARNINGS_WINDOW_EST, date_local=date(2026, 10, 3),
                      reaction_date=date(2026, 10, 3), source="dart", confidence="estimated",
                      blocking=True)
    event_state = event.to_state()
    assert event_state["reaction_date"] == "2026-10-03"
    assert EventItem.from_state(event_state) == event
    assert EventItem.from_state(json.loads(C.canonical_json(event_state))) == event


def test_snapshot_round_trip_and_json_native():
    for ticker, signal in (("005930.KS", date(2026, 9, 17)), ("ACME", date(2026, 9, 16))):
        q = blank_snapshot(ticker=ticker, as_of=GOLDEN_NOW, signal_date=signal, realtime=True,
                           executable=False, entry_kinds=C.ENTRY_KINDS, long_term_holding=False,
                           track_record="(no settled swing plans yet)")
        state = q.to_state()
        assert QuantSnapshot.from_state(state) == q
        text = C.canonical_json(state)
        assert QuantSnapshot.from_state(json.loads(text)) == q
        assert q.as_of == "2026-09-17T23:00:00+09:00"
        assert q.signal_date == signal.isoformat()
        assert set(q.sources) == set(C.SOURCE_KEYS)
        assert q.setups is None and q.menu is None and q.candidates == ()
        assert q.data.history_sessions == 0 and q.data.stock_ok is False

    kr = blank_snapshot(ticker="005930.KS", as_of=GOLDEN_NOW, signal_date=date(2026, 9, 17),
                        realtime=True, executable=False, entry_kinds=C.ENTRY_KINDS,
                        long_term_holding=True, track_record="T")
    assert (kr.market, kr.currency) == ("KR", "KRW")
    assert set(kr.sources.values()) == {C.SRC_NOT_USED}
    assert kr.kr is not None and kr.kr.status_verified is False and kr.kr.notices == ()
    assert kr.long_term_holding is True

    us = blank_snapshot(ticker="ACME", as_of=GOLDEN_NOW, signal_date=date(2026, 9, 16),
                        realtime=True, executable=False, entry_kinds=C.ENTRY_KINDS,
                        long_term_holding=False, track_record="T")
    assert (us.market, us.currency, us.kr) == ("US", "USD", None)
    assert {k for k, v in us.sources.items() if v == C.SRC_OUT_OF_SCOPE} == {
        "kr_quote", "kr_flow", "kr_notices", "dart"}
    assert {k for k, v in us.sources.items() if v == C.SRC_NOT_USED} == {
        "bars", "index_bars", "news", "earnings"}


def test_snapshot_round_trip_keeps_filled_blocks():
    q = blank_snapshot(ticker="005930.KS", as_of=GOLDEN_NOW, signal_date=date(2026, 9, 17),
                       realtime=True, executable=False, entry_kinds=C.ENTRY_KINDS,
                       long_term_holding=False, track_record="T")
    filled = dataclasses.replace(
        q,
        setups=({"setup_id": "S1", "entries": [{"label": "E1"}]},),
        rejected_setups={"PULLBACK": ("HIGH_BAR_TOO_RECENT",)},
        menu=(_kr_bracket().to_state("KR"),),
        candidates=({**_kr_bracket().to_state("KR"), "codes": []},),
        exit_before_by_ts={"5": {"exit_before": None, "reason": None}},
        warnings=("EARNINGS_DATE_UNKNOWN",),
        kr=dataclasses.replace(q.kr, active_designations=("투자경고",),
                               notices=({"datetime": "2026-09-10T09:00:00+09:00",
                                         "class": "BLOCK", "title": "투자경고종목 지정"},)),
    )
    assert QuantSnapshot.from_state(json.loads(C.canonical_json(filled.to_state()))) == filled


def test_gate_result_state():
    assert GateResult(False, ("NO_SETUP",)).to_state() == {
        "passed": False, "codes": ["NO_SETUP"], "warnings": [], "flags": {}, "degraded": False}
    full = GateResult(True, (), ("WARN_DESIGNATION",), {"warn_designation": True}, False)
    assert full.to_state()["flags"] == {"warn_designation": True}
    C.canonical_json(full.to_state())


def test_synthetic_frames_shape():
    kr = kr_breakout_frame()
    assert len(kr) == 300
    assert kr.index[0] == pd.Timestamp("2025-07-25")
    assert kr.index[-1] == pd.Timestamp("2026-09-17")
    assert list(kr.columns) == SIX_COLUMNS
    assert all(str(t) == "float64" for t in kr.dtypes)
    assert kr.index.is_monotonic_increasing and kr.index.is_unique
    assert kr.index.tz is None
    assert kr_breakout_frame(with_future=True).index[-1] == pd.Timestamp("2026-09-25")
    assert len(kr_breakout_frame(with_future=True)) == 306
    assert us_breakout_frame().index[-1] == pd.Timestamp("2026-09-16")
    assert us_breakout_frame(partial_today=True).index[-1] == pd.Timestamp("2026-09-17")
    assert len(kr_pullback_frame()) == 300
    assert kr_index_frame(with_future=True).index.equals(kr_breakout_frame(with_future=True).index)
    assert us_index_frame(partial_today=True).index.equals(
        us_breakout_frame(partial_today=True).index)
    for frame in (kr_breakout_frame(with_future=True), kr_pullback_frame()):
        prices = frame[["Open", "High", "Low", "Close"]]
        assert ((prices % 100) == 0).all().all()
