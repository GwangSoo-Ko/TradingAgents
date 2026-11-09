"""Bar-walk evaluator (spec §6.3): every entry/exit branch, R definitions, MAE/MFE windows,
date-aligned benchmark."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tests.swing._eval_samples import (
    KR_SIGNAL_DIGEST,
    KR_TARGET_GOLDEN,
    kr_shadow_record,
    us_shadow_record,
)
from tests.swing._synthetic import (
    append_rows,
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.swing import contract as C
from tradingagents.swing.evaluate import SimResult, simulate_plan
from tradingagents.swing.quant import ticks

KST = ZoneInfo("Asia/Seoul")
GOLDEN_FILL_BAR = (date(2026, 9, 18), 71300, 72600, 71000, 72400, 700000)


def _as_of(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 21, 30, tzinfo=KST)


def _kr(rows, *, as_of: date, record=None, index=None) -> SimResult:
    bars = append_rows(kr_breakout_frame(), rows)
    return simulate_plan(
        record or kr_shadow_record(),
        bars,
        index if index is not None else kr_index_frame(with_future=True),
        as_of=_as_of(as_of),
    )


def test_kr_target_golden():
    result = simulate_plan(
        kr_shadow_record(),
        kr_breakout_frame(with_future=True),
        kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert result.to_state() == KR_TARGET_GOLDEN
    # the literals, spelled out: fill at trigger 72400 + 1 tick, R = 2419, c = 219
    assert result.fill_price == 72500 and isinstance(result.fill_price, int)
    assert result.planned_r == float(round(Decimal(80300 - 72500 - 219) / 2419, 4))
    realized = Decimal(80300 - 72500 - 219) / (72500 - 70800 + 219)
    assert result.realized_r == float(round(realized, 4))
    # min 72300 on 09-21; the 09-18 pre-fill low 71000 is excluded
    assert result.mae_r == float(round(Decimal(72300 - 72500 - 219) / 2419, 4))


def test_pending_when_window_not_traded():
    result = simulate_plan(
        kr_shadow_record(),
        kr_breakout_frame(with_future=True),
        kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 21)),
    )
    assert result.status == C.SIM_PENDING
    assert result.exit_class is None and result.planned_r is None


def test_pending_without_sessions_or_signal_bar():
    no_session = simulate_plan(
        kr_shadow_record(), kr_breakout_frame(with_future=True), kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 17)),
    )
    assert no_session.status == C.SIM_PENDING
    assert no_session.detail == "no session after the signal date"
    missing = kr_breakout_frame(with_future=True).drop(index=[datetime(2026, 9, 17)])
    no_signal = simulate_plan(
        kr_shadow_record(), missing, kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert no_signal.status == C.SIM_PENDING
    assert no_signal.detail == "signal bar missing"


@pytest.mark.parametrize(
    ("bar", "exit_class"),
    [
        ((date(2026, 9, 18), 73100, 73500, 72900, 73200, 700000), "CANCEL_GAP_UP"),
        ((date(2026, 9, 18), 70700, 71000, 70500, 70900, 700000), "CANCEL_GAP_DOWN"),
        ((date(2026, 9, 18), 71300, 72300, 71000, 72000, 700000), "NO_FILL"),
    ],
)
def test_cancel_gap_up_and_down_and_no_fill(bar, exit_class):
    result = _kr([bar], as_of=date(2026, 9, 18))
    assert result.status == C.SIM_SETTLED
    assert result.exit_class == exit_class
    assert result.planned_r == 0.0 and result.realized_r == 0.0 and result.conservative_r == 0.0
    assert result.sessions_held == 0
    assert result.exit_date == "2026-09-18"
    assert result.fill_date is None and result.fill_price is None and result.exit_price is None
    assert result.mae_r is None and result.mfe_r is None
    assert result.bench_ret is None and result.alpha is None


def test_limit_up_lock_no_fill():
    lower, upper = ticks.krx_daily_limits(71200)
    assert (lower, upper) == (Decimal(49900), Decimal(92500))
    result = _kr([(date(2026, 9, 18), 92500, 92500, 92500, 92500, 100)], as_of=date(2026, 9, 18))
    assert result.exit_class == "NO_FILL"  # not CANCEL_GAP_UP: the lock check comes first
    assert result.planned_r == 0.0


def test_limit_down_lock_carries_over():
    # limits of the fill-session close 72400 are (50700, 94100): 09-21 trades only at 50700
    assert ticks.krx_daily_limits(72400)[0] == Decimal(50700)
    rows = [
        GOLDEN_FILL_BAR,
        (date(2026, 9, 21), 50700, 50700, 50700, 50700, 100),
        (date(2026, 9, 22), 48000, 49000, 47000, 48500, 900000),
    ]
    locked_day = _kr(rows[:2], as_of=date(2026, 9, 21))
    assert locked_day.status == C.SIM_PENDING  # no exit on the locked session
    result = _kr(rows, as_of=date(2026, 9, 22))
    assert result.exit_class == "GAP_STOP"
    assert result.exit_date == "2026-09-22"
    assert result.exit_price == 47950  # open 48000 − 1 tick (50-won band)
    assert result.sessions_held == 3
    assert result.planned_r == -10.2394
    assert result.mae_r == -10.2187  # min 48000 (the open), the locked 50700 is held too
    assert result.mfe_r == -0.0492  # max 72600 after the fill on 09-18


def test_ambiguous_bar_and_conservative_variant():
    rows = [GOLDEN_FILL_BAR, (date(2026, 9, 21), 75000, 80500, 70000, 74000, 900000)]
    result = _kr(rows, as_of=date(2026, 9, 21))
    assert result.exit_class == "TARGET"  # C < O → O→H→L→C reaches 80300 first
    assert result.exit_price == 80300
    assert result.ambiguous is True
    assert result.planned_r == 3.1339
    assert result.conservative_r == -0.8346  # (70700 − 72500 − 219) / 2419
    assert result.sessions_held == 2


def test_intraday_stop_exits_one_tick_below_and_mae_stops_at_the_exit_point():
    rows = [GOLDEN_FILL_BAR, (date(2026, 9, 21), 72000, 72500, 70500, 71000, 900000)]
    result = _kr(rows, as_of=date(2026, 9, 21))
    assert result.exit_class == "STOP"
    assert result.exit_price == 70700
    assert result.ambiguous is False
    assert result.planned_r == -0.8346
    assert result.realized_r == -1.0521  # (70700 − 72500 − 219) / (72500 − 70800 + 219)
    assert result.mae_r == -0.7933  # the path is cut at 70800, never 70500


def test_intraday_fill_ignores_pre_fill_path():
    rows = [
        (date(2026, 9, 18), 72000, 74000, 70500, 73500, 700000),  # O→L→H→C: low before fill
        (date(2026, 9, 21), 80500, 81000, 80000, 80800, 700000),  # opens above the target
    ]
    result = _kr(rows, as_of=date(2026, 9, 21))
    assert result.fill_date == "2026-09-18" and result.fill_price == 72500
    assert result.exit_class == "TARGET"  # never a STOP: 70500 came before the fill
    assert result.exit_price == 80500  # an open at or above the target fills at the open
    assert result.mae_r == -0.1319  # min 72400 (the trigger point), not 70500
    assert result.planned_r == 3.2166
    assert result.sessions_held == 2


def test_open_fill_when_the_open_is_between_trigger_and_limit():
    rows = [
        (date(2026, 9, 18), 72600, 73500, 72300, 73000, 700000),
        (date(2026, 9, 21), 80500, 81000, 80000, 80800, 700000),
    ]
    result = _kr(rows, as_of=date(2026, 9, 21))
    assert result.fill_price == 72700  # min(limit 73000, open 72600 + 1 tick)
    assert result.mae_r == -0.2559  # the whole fill bar counts: min 72300
    assert result.exit_class == "TARGET"


def test_close_exits_precede_invalidation():
    flat = [
        GOLDEN_FILL_BAR,
        (date(2026, 9, 21), 72400, 73000, 72000, 72500, 700000),
        (date(2026, 9, 22), 72500, 73000, 72000, 72600, 700000),
        (date(2026, 9, 23), 72600, 73000, 72100, 72500, 700000),
        (date(2026, 9, 24), 72000, 72300, 71000, 71200, 700000),  # 5th session, close < 71700
    ]
    result = _kr(flat, as_of=date(2026, 9, 24))
    assert result.exit_class == "TIME_STOP"
    assert result.exit_date == "2026-09-24" and result.exit_price == 71200
    assert result.sessions_held == 5
    assert result.planned_r == -0.6279


def test_time_stop_next_open_execution():
    rows = [
        GOLDEN_FILL_BAR,
        (date(2026, 9, 21), 72400, 73000, 72000, 72500, 700000),
        (date(2026, 9, 22), 72500, 73000, 72000, 72600, 700000),
        (date(2026, 9, 23), 72600, 73000, 72100, 72500, 700000),
        (date(2026, 9, 24), 72500, 73000, 72000, 72800, 700000),
        (date(2026, 9, 25), 72900, 73200, 72500, 73000, 700000),
    ]
    record = kr_shadow_record(
        bracket_overrides={"exit_rules": {"time_exit_execution": "NEXT_OPEN"}}
    )
    pending = _kr(rows[:5], as_of=date(2026, 9, 24), record=record)
    assert pending.status == C.SIM_PENDING  # the next open is not traded yet
    result = _kr(rows, as_of=date(2026, 9, 25), record=record)
    assert result.exit_class == "TIME_STOP"
    assert result.exit_date == "2026-09-25" and result.exit_price == 72900
    assert result.sessions_held == 6


def test_invalidation_from_fill_session_close():
    rows = [
        (date(2026, 9, 18), 71300, 72600, 71000, 71600, 700000),  # fills, closes below 71700
        (date(2026, 9, 21), 71500, 72000, 71200, 71800, 700000),
    ]
    assert _kr(rows[:1], as_of=date(2026, 9, 18)).status == C.SIM_PENDING
    result = _kr(rows, as_of=date(2026, 9, 21))
    assert result.exit_class == "INVALIDATION_EXIT"
    assert result.exit_date == "2026-09-21" and result.exit_price == 71500
    assert result.sessions_held == 2
    assert result.planned_r == -0.5039
    assert result.mae_r == -0.5039  # the exit open 71500 is the low of the held path
    assert result.bench_ret == 0.0004  # index Close(09-21) 2650.5 / Open(09-18) 2649.5 − 1
    assert result.alpha == -0.0142


@pytest.mark.parametrize(
    ("exit_before", "expected"),
    [("2026-09-22", "EXIT_BEFORE_EVENT"), ("2026-09-23", None)],
)
def test_exit_before_on_last_bar_pending_or_confirmed(exit_before, expected):
    record = kr_shadow_record(
        bracket_overrides={"exit_rules": {"exit_before": exit_before,
                                          "exit_before_reason": "EARNINGS_WINDOW_EST"}}
    )
    result = simulate_plan(
        record, kr_breakout_frame(with_future=True), kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 21)),
    )
    if expected is None:
        assert result.status == C.SIM_PENDING  # next weekday 09-22 < exit_before: undecidable
    else:
        assert result.exit_class == expected
        assert result.exit_date == "2026-09-21" and result.exit_price == 74800
        assert result.sessions_held == 2
        assert result.planned_r == 0.8603


def test_exit_before_with_a_next_bar_exits_at_this_close():
    record = kr_shadow_record(
        bracket_overrides={"exit_rules": {"exit_before": "2026-09-22",
                                          "exit_before_reason": "EARNINGS_WINDOW_EST"}}
    )
    result = simulate_plan(
        record, kr_breakout_frame(with_future=True), kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert result.exit_class == "EXIT_BEFORE_EVENT"
    assert result.exit_date == "2026-09-21"


def test_void_corp_action():
    two_ticks = {**KR_SIGNAL_DIGEST, "signal_bar": {**KR_SIGNAL_DIGEST["signal_bar"], "c": 71400.0}}
    result = simulate_plan(
        kr_shadow_record(digest=two_ticks), kr_breakout_frame(with_future=True),
        kr_index_frame(with_future=True), as_of=_as_of(date(2026, 9, 25)),
    )
    assert result.status == C.SIM_VOID
    assert result.exit_class == "VOID_CORP_ACTION"
    assert result.planned_r is None
    one_tick = {**KR_SIGNAL_DIGEST, "signal_bar": {**KR_SIGNAL_DIGEST["signal_bar"], "c": 71300.0}}
    within = simulate_plan(
        kr_shadow_record(digest=one_tick), kr_breakout_frame(with_future=True),
        kr_index_frame(with_future=True), as_of=_as_of(date(2026, 9, 25)),
    )
    assert within.to_state() == KR_TARGET_GOLDEN


def test_benchmark_alignment_by_date():
    index = kr_index_frame(with_future=True)
    gapped = index.drop(index=[datetime(2026, 9, 22)])
    result = simulate_plan(
        kr_shadow_record(), kr_breakout_frame(with_future=True), gapped,
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert result.to_state() == KR_TARGET_GOLDEN  # bench_ret 0.0008 = 2651.5 / 2649.5 − 1
    # a position-based pairing would read the 4th index row after the signal (09-24) instead
    after_signal = gapped.loc[gapped.index > datetime(2026, 9, 17)]
    by_position = after_signal["Close"].iloc[3] / after_signal["Open"].iloc[0] - 1
    assert round(by_position, 4) == 0.0009 != result.bench_ret
    # an index without the exit session leaves the benchmark unknown, the walk unchanged
    no_exit_day = index.drop(index=[datetime(2026, 9, 23)])
    blind = simulate_plan(
        kr_shadow_record(), kr_breakout_frame(with_future=True), no_exit_day,
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert blind.bench_ret is None and blind.alpha is None
    assert blind.planned_r == KR_TARGET_GOLDEN["planned_r"]


def test_future_rows_never_leak():
    later = append_rows(
        kr_breakout_frame(with_future=True),
        [(date(2026, 9, 28), 60000, 60000, 50000, 50000, 1)],
    )
    result = simulate_plan(
        kr_shadow_record(), later, kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 25)),
    )
    assert result.to_state() == KR_TARGET_GOLDEN


@pytest.mark.parametrize(
    ("bar", "fill_price"),
    [
        ((date(2026, 9, 18), 70800, 71500, 70500, 71200, 700000), 70800),  # open ≤ limit
        ((date(2026, 9, 18), 71500, 71800, 70900, 71600, 700000), 71000),  # trades through
    ],
)
def test_limit_entry_fills(bar, fill_price):
    record = kr_shadow_record(
        bracket_overrides={
            "entry": {"kind": "LIMIT", "trigger_price": None, "limit_price": 71000,
                      "cancel_if_open_above": None, "cancel_if_open_at_or_below": 69400},
            "stop": {"price": 69400, "basis": "STRUCTURE", "atr_multiple": 0.73},
            "target": {"price": 75000, "basis": "RESISTANCE"},
            "exit_rules": {"invalidation_close_below": None},
            "sizing": {"risk_per_share": 1813},
        }
    )
    rows = [bar, (date(2026, 9, 21), 75500, 76000, 75000, 75800, 700000)]
    result = _kr(rows, as_of=date(2026, 9, 21), record=record)
    assert result.fill_price == fill_price
    assert result.exit_class == "TARGET" and result.exit_price == 75500
    assert result.planned_r == float(round(Decimal(75500 - fill_price - 213) / 1813, 4))


@pytest.mark.parametrize(
    ("bar", "exit_class"),
    [
        ((date(2026, 9, 18), 69000, 70000, 68500, 69500, 700000), "CANCEL_GAP_DOWN"),
        ((date(2026, 9, 18), 71500, 72000, 71000, 71800, 700000), "NO_FILL"),  # low = limit
    ],
)
def test_limit_entry_cancels(bar, exit_class):
    record = kr_shadow_record(
        bracket_overrides={
            "entry": {"kind": "LIMIT", "trigger_price": None, "limit_price": 71000,
                      "cancel_if_open_above": None, "cancel_if_open_at_or_below": 69400},
            "stop": {"price": 69400},
            "target": {"price": 75000},
            "sizing": {"risk_per_share": 1813},
        }
    )
    result = _kr([bar], as_of=date(2026, 9, 18), record=record)
    assert result.exit_class == exit_class
    assert result.planned_r == 0.0


def test_us_prices_are_floats_and_missing_index_day_leaves_benchmark_unknown():
    bars = append_rows(
        us_breakout_frame(),
        [
            (date(2026, 9, 17), 120.00, 121.50, 119.80, 121.20, 2_000_000),
            (date(2026, 9, 18), 129.50, 130.00, 129.00, 129.80, 2_000_000),
        ],
    )
    result = simulate_plan(
        us_shadow_record(), bars, us_index_frame(partial_today=True),
        as_of=datetime(2026, 9, 19, 7, 0, tzinfo=KST),
    )
    assert result.fill_price == 121.12 and isinstance(result.fill_price, float)
    assert result.exit_class == "TARGET" and result.exit_price == 129.5
    assert result.planned_r == 3.5408  # (129.50 − 121.12 − 0.13) / 2.33
    assert result.bench_ret is None and result.alpha is None  # index has no 09-18 row


def test_to_state_is_json_native():
    state = simulate_plan(
        kr_shadow_record(), kr_breakout_frame(with_future=True), kr_index_frame(with_future=True),
        as_of=_as_of(date(2026, 9, 25)),
    ).to_state()
    assert C.canonical_json(state)
    assert set(state) == {
        "status", "exit_class", "fill_date", "fill_price", "exit_date", "exit_price", "planned_r",
        "realized_r", "mae_r", "mfe_r", "sessions_held", "bench_ret", "alpha", "ambiguous",
        "conservative_r", "detail",
    }
