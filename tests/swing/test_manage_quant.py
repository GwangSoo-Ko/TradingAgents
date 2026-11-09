"""MANAGE arithmetic (spec §3.14, rulings R-21, R-26, R-32, R-41)."""

from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

import pytest

from tests.swing._eval_samples import KR_TARGET_GOLDEN
from tests.swing._manage_samples import (
    KR_POSITION_PYDANTIC_SHA_N3,
    KR_POSITION_SHA_N3,
    KR_POSITION_SHA_N3_STOP,
    KR_POSITION_SHA_N5,
    KR_POSITION_SHA_STALE,
    N5,
    STALE_NIGHT,
    US_POSITION_SHA,
    kr_enter_plan,
    kr_position_state,
    manage_parsed_book,
    us_enter_plan,
    us_position_state,
)
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tradingagents.swing import contract as C
from tradingagents.swing.book import (
    BookError,
    OpenPosition,
    manage_stop_price,
    position_from_state,
    position_snapshot_sha,
    position_state,
)
from tradingagents.swing.quant import events
from tradingagents.swing.quant.manage import (
    PlanFacts,
    excursions,
    existing_exit_before,
    exit_before_update,
    next_blocking_reaction,
    r_multiple,
    r_units,
    sessions_held,
)
from tradingagents.swing.quant.ticks import D
from tradingagents.swing.quant.types import EventItem

N3_DATE = date(2026, 9, 22)


def test_plan_facts_recover_c_ceil_from_the_enter():
    kr = PlanFacts.from_plan(kr_enter_plan())
    assert (kr.c, kr.risk_per_share, kr.limit, kr.initial_stop, kr.target) == (
        Decimal(219), Decimal(2419), Decimal(73000), Decimal(70800), Decimal(80300))
    assert (kr.time_stop, kr.invalidation, kr.exit_before) == (5, Decimal(71700), None)
    assert kr.signal_date == date(2026, 9, 17) and kr.window_end == date(2026, 9, 30)
    us = PlanFacts.from_plan(us_enter_plan())
    assert (us.c, us.risk_per_share, us.invalidation) == (Decimal("0.13"), Decimal("3.78"), None)
    assert us.window_end == date(2026, 9, 28)


def test_plan_facts_refuse_an_inconsistent_risk():
    plan = copy.deepcopy(kr_enter_plan())
    plan["sizing"]["risk_per_share"] = 2420
    with pytest.raises(ValueError, match="c_ceil"):
        PlanFacts.from_plan(plan)


def test_sessions_held_counts_index_sessions_from_the_fill():
    index = kr_index_frame(with_future=True)
    fill = date(2026, 9, 18)
    assert sessions_held(index, fill, fill) == 1
    assert sessions_held(index, fill, N3_DATE) == 3
    assert sessions_held(index, fill, date(2026, 9, 25)) == 6
    assert sessions_held(index, date(2026, 9, 23), N3_DATE) == 0
    assert sessions_held(index, date(2026, 9, 19), N3_DATE) == 2


def test_r_multiples_use_the_entry_plans_c():
    kw = {"c": D(219), "risk_per_share": D(2419)}
    assert r_multiple(D(77200), base=D(72500), **kw) == 1.8524
    assert r_multiple(D(80300), base=D(72500), **kw) == KR_TARGET_GOLDEN["planned_r"] == 3.1339
    assert r_multiple(D(79100), base=D(73000), **kw) == 2.4312
    assert r_units(D(3100), D(2419)) == 1.2815


def test_excursions_take_the_fill_bars_close_not_its_range():
    frame = kr_breakout_frame(with_future=True)
    kw = {"fill_date": date(2026, 9, 18), "fill": D(72500), "c": D(219), "risk_per_share": D(2419)}
    assert excursions(frame, signal_date=date(2026, 9, 18), **kw) == (-0.1319, -0.1319)
    assert excursions(frame, signal_date=N3_DATE, **kw) == (1.9764, -0.1732)
    assert excursions(frame, signal_date=date(2026, 9, 25), **kw) == (3.382, -0.1732)
    assert excursions(frame, signal_date=N3_DATE, **{**kw, "fill_date": date(2026, 9, 19)}) == (
        None, None)
    broken = frame.copy()
    broken.loc["2026-09-21", "High"] = float("nan")
    assert excursions(broken, signal_date=N3_DATE, **kw) == (None, None)


def test_existing_exit_before_is_the_earliest_known():
    assert existing_exit_before(kr_position_state()) is None
    assert existing_exit_before(kr_position_state(exit_before="2026-09-28")) == date(2026, 9, 28)
    plan = copy.deepcopy(kr_enter_plan())
    plan["exit_rules"]["exit_before"] = "2026-09-29"
    position = kr_position_state(plan=plan, exit_before="2026-09-30")
    assert existing_exit_before(position) == date(2026, 9, 29)


def test_exit_before_moves_only_earlier():
    t = N3_DATE
    assert exit_before_update(None, signal_date=t, existing=None) == (None, False)
    assert exit_before_update(date(2026, 9, 29), signal_date=t, existing=None) == (
        date(2026, 9, 29), False)
    assert exit_before_update(date(2026, 9, 29), signal_date=t, existing=date(2026, 9, 28)) == (
        date(2026, 9, 28), False)
    assert exit_before_update(date(2026, 9, 29), signal_date=t, existing=date(2026, 9, 30)) == (
        date(2026, 9, 29), False)


def test_a_next_session_reaction_is_unavoidable():
    t = N3_DATE
    assert exit_before_update(date(2026, 9, 23), signal_date=t, existing=None) == (None, True)
    assert exit_before_update(date(2026, 9, 23), signal_date=t, existing=date(2026, 9, 25)) == (
        date(2026, 9, 25), True)


def test_saturday_reaction_after_a_friday_is_unavoidable():
    friday = date(2026, 9, 25)
    assert exit_before_update(date(2026, 9, 26), signal_date=friday, existing=None) == (None, True)
    assert exit_before_update(date(2026, 9, 29), signal_date=friday, existing=None) == (
        date(2026, 9, 29), False)


def test_a_weekday_holiday_is_alpha_pulses_calendar():
    """Ruling R-67 (spec §12.1, A13): TA has no KRX holiday table, so only the next weekday is
    unavoidable. Chuseok eve 2026-09-23 (09-24/25 closed) and 2026-10-08 (10-09 한글날): the
    reaction on the holiday or on the first session after it becomes the new exit_before, and
    alpha-pulse, whose calendar finds the session before it already closed, treats it as
    unavoidable (INTEGRATION §1c, P3)."""
    eve = date(2026, 9, 23)
    assert exit_before_update(date(2026, 9, 25), signal_date=eve, existing=None) == (
        date(2026, 9, 25), False)
    assert exit_before_update(date(2026, 9, 28), signal_date=eve, existing=None) == (
        date(2026, 9, 28), False)
    assert exit_before_update(date(2026, 9, 24), signal_date=eve, existing=None) == (None, True)
    assert exit_before_update(date(2026, 10, 12), signal_date=date(2026, 10, 8),
                              existing=None) == (date(2026, 10, 12), False)


def test_a_known_event_is_not_new():
    known = date(2026, 9, 23)
    assert exit_before_update(known, signal_date=N3_DATE, existing=known) == (known, False)


def _event(d: date, blocking: bool = True) -> EventItem:
    return EventItem(kind=C.EXIT_BEFORE_EARNINGS, date_local=d, reaction_date=d,
                     source=events.SOURCE_YAHOO, confidence=events.CONFIRMED, blocking=blocking)


def test_next_blocking_reaction_window():
    items = [_event(N3_DATE), _event(date(2026, 9, 23)), _event(date(2026, 10, 3)),
             _event(date(2026, 9, 24), blocking=False)]
    assert next_blocking_reaction(items, after=N3_DATE, until=date(2026, 9, 30)) == date(2026, 9, 23)
    assert next_blocking_reaction(items, after=N3_DATE, until=N3_DATE) is None
    # final review M12: ``until`` (the window end) is inside the window, as ENTRY's
    # events.in_holding_window; an exclusive bound drops a reaction on the window's last day
    last_day = [_event(date(2026, 10, 3)), _event(date(2026, 9, 24), blocking=False)]
    assert next_blocking_reaction(last_day, after=N3_DATE, until=date(2026, 10, 3)) == date(
        2026, 10, 3)
    assert next_blocking_reaction(last_day, after=N3_DATE, until=date(2026, 10, 2)) is None


def test_position_state_carries_the_raw_sha_and_the_plan():
    s = kr_position_state()
    assert s["snapshot_sha"] == KR_POSITION_SHA_N3
    assert s["avg_fill_price"] == 72500.0
    assert s["entry_plan"] == kr_enter_plan()
    pydantic_sha = position_snapshot_sha({k: s[k] for k in OpenPosition.model_fields})
    assert pydantic_sha == KR_POSITION_PYDANTIC_SHA_N3 != KR_POSITION_SHA_N3
    stop = manage_stop_price(position_from_state(s), "KR")
    assert stop == 70800 and isinstance(stop, int)
    with pytest.raises(BookError) as caught:
        position_state(manage_parsed_book(), "swp-9999", kr_enter_plan())
    assert caught.value.code == "POSITION_NOT_FOUND"
    assert us_position_state()["snapshot_sha"] == US_POSITION_SHA
    assert kr_position_state(N5)["snapshot_sha"] == KR_POSITION_SHA_N5
    assert kr_position_state(current_stop=77200)["snapshot_sha"] == KR_POSITION_SHA_N3_STOP
    stale = kr_position_state(STALE_NIGHT, current_stop=80600)
    assert stale["snapshot_sha"] == KR_POSITION_SHA_STALE
