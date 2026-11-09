"""The Manage Pre-Check rule matrix (spec §3.14 steps 1-3, §12.4 #14; rulings R-15 … R-25)."""

from __future__ import annotations

import copy
import dataclasses
import json
from datetime import date

import pandas as pd
import pytest

from tests.swing._fakes import KR_INDEX, KR_TICKER, bars_from, dart_list_payload
from tests.swing._manage_samples import (
    ADVANCE_FILINGS,
    N3,
    N5,
    SATURDAY_FILINGS,
    STARTED_FILINGS,
    kr_enter_plan,
    kr_manage_fetchers,
    kr_position_state,
    lagging_bars_fetchers,
    locked_limit_down_fetchers,
    manage_snapshot,
    stock_lagging_fetchers,
    stock_lagging_frames,
    us_manage_snapshot,
    us_noisy_close_fetchers,
    us_position_state,
)
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.swing import contract as C
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.types import ManagePrecheck, QuantSnapshot

QUIET = {"verified": True, "codes": [], "forced_by": None, "forced_hits": [], "warnings": [],
         "exit_before": None, "options": [], "refresh": False}
UNVERIFIED_STATUS = {**QUIET, "warnings": ["KR_STATUS_UNVERIFIED"]}
SUSPENDED = {"tradeStopType": {"code": "2", "text": "x", "name": "SUSPENDED"}}


def _i_list(filings) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(list(filings)))),
                    detail="", pages_fetched=1)


def _q(night: str = N3, **fetch_overrides) -> QuantSnapshot:
    return manage_snapshot(night, fetchers=kr_manage_fetchers(**fetch_overrides))


def _with(q: QuantSnapshot, *, data=None, kr=None, manage=None, **fields) -> QuantSnapshot:
    if data:
        fields["data"] = dataclasses.replace(q.data, **data)
    if kr:
        fields["kr"] = dataclasses.replace(q.kr, **kr)
    if manage:
        fields["manage"] = {**q.manage, **manage}
    return dataclasses.replace(q, **fields)


def _pre(q: QuantSnapshot, position: dict | None = None) -> dict:
    return gates.manage_precheck(q, position or kr_position_state()).to_state()


def test_a_verified_quiet_night_holds():
    assert _pre(_q()) == QUIET


@pytest.mark.parametrize("edit,codes", [
    ({"data": {"stale": True}}, ["DATA_STALE"]),
    ({"data": {"bar_nan": True}}, ["BAR_NAN"]),
    ({"manage": {"close": None}}, ["BAR_NAN"]),
    ({"manage": {"index_close_finite": False}}, ["BAR_NAN"]),
    ({"kr": {"price_verified": False}}, ["PRICE_UNVERIFIED"]),
    ({"kr": {"price_verified": None}}, ["PRICE_UNVERIFIED"]),
    ({"manage": {"sessions_held": 4}}, ["SESSIONS_MISMATCH"]),
    ({"data": {"stale": True}, "manage": {"sessions_held": 2}}, ["DATA_STALE", "SESSIONS_MISMATCH"]),
    ({"data": {"stock_ok": False, "stale": True}}, ["DATA_UNAVAILABLE"]),
    ({"data": {"index_ok": False}}, ["DATA_UNAVAILABLE"]),  # final review M11
    ({"quant_error": "ValueError: x"}, ["QUANT_ERROR"]),
    ({"manage_none": True}, ["QUANT_ERROR"]),
])
def test_verification_failures_are_review_codes(edit, codes):
    edit = dict(edit)
    q = _q()
    if edit.pop("manage_none", False):
        q = dataclasses.replace(q, manage=None)
    pre = _pre(_with(q, **edit), kr_position_state(exit_before="2026-09-28"))
    assert pre == {**QUIET, "verified": False, "codes": codes, "exit_before": "2026-09-28"}


@pytest.mark.parametrize("edit,stop,forced", [
    ({}, 77200, ["STOP_BREACHED"]),
    ({"manage": {"close": 71600.0}}, 70800, ["INVALIDATION_CLOSE"]),
    ({"kr": {"active_designations": ("투자경고",)}}, 70800, ["ALERT_OR_HALT"]),
    ({"kr": {"halt_notice": True}}, 70800, ["ALERT_OR_HALT"]),
    ({"kr": {"active_designations": ("투자주의환기",)}}, 70800, ["ALERT_OR_HALT"]),
    ({"kr": {"long_term_designations": ("관리종목",)}}, 70800, ["ALERT_OR_HALT"]),
    ({"kr": {"landmine_recent": ("유상증자결정",)}}, 70800, ["LANDMINE"]),
    ({"kr": {"corp_action_recent": ("주식분할결정",)}}, 70800, ["CORP_ACTION"]),
    ({"manage": {"sessions_held": 5}}, 70800, ["TIME_STOP"]),
    ({"manage": {"sessions_held": 5}, "kr": {"landmine_recent": ("유상증자결정",)}}, 77200,
     ["STOP_BREACHED", "LANDMINE", "TIME_STOP"]),
    # final review M10: ALERT_OR_HALT before LANDMINE before CORP_ACTION (contract.FORCED_CODES)
    ({"kr": {"active_designations": ("투자경고",), "landmine_recent": ("유상증자결정",),
             "corp_action_recent": ("주식분할결정",)}}, 70800,
     ["ALERT_OR_HALT", "LANDMINE", "CORP_ACTION"]),
    ({"kr": {"landmine_recent": ("유상증자결정",), "corp_action_recent": ("주식분할결정",)}},
     70800, ["LANDMINE", "CORP_ACTION"]),
])
def test_forced_rules_and_their_order(edit, stop, forced):
    sessions = 5 if (edit.get("manage") or {}).get("sessions_held") == 5 else 3
    position = kr_position_state(current_stop=stop, sessions_held=sessions,
                                 exit_before="2026-09-28")
    pre = _pre(_with(_q(), **edit), position)
    assert pre == {**QUIET, "forced_by": forced[0], "forced_hits": forced,
                   "exit_before": "2026-09-28"}


def test_a_halt_is_verified_before_it_forces():
    halted = {"halted": True, "halt_notice": True}
    gone = _with(_q(), data={"stock_ok": False}, kr=halted)
    assert _pre(gone)["codes"] == ["DATA_UNAVAILABLE"] and _pre(gone)["forced_by"] is None
    frozen = _with(_q(), kr={**halted, "price_verified": False}, zero_volume_last_bar=True)
    assert _pre(frozen)["codes"] == ["PRICE_UNVERIFIED"] and _pre(frozen)["forced_by"] is None
    stale = _with(_q(), data={"stale": True}, kr=halted)
    assert _pre(stale)["codes"] == ["DATA_STALE"] and _pre(stale)["forced_by"] is None


@pytest.mark.parametrize("basic", [
    {"tradeStopType": {"code": "1", "text": "정상", "name": "NORMAL"}},
    {"tradeStopType": {"code": "1", "text": "x", "name": "trading"}},
    {"tradableStatus": "TRADABLE"},
    {"tradableStatus": "Y"},
    SUSPENDED,
], ids=["name-NORMAL", "name-lower-case", "tradable-upper-case", "tradable-Y", "unrecorded-halt"])
def test_an_unknown_status_value_never_forces(basic):
    """Ruling R-65: a Naver value outside the OK pair and the recorded halt values (a rename, a
    case change, a new enum value, or a halt name nobody recorded) is unverified, never a halt
    -- a Naver change must not force-EXIT every KR position on the same night."""
    q = _q(basic=basic)
    assert q.kr.halted is True
    assert _pre(q) == UNVERIFIED_STATUS


def test_a_recorded_halt_value_forces_only_on_a_fresh_basic(monkeypatch):
    """Ruling R-65: once a halted name's live value is recorded, a basic of this session that
    shows it forces ALERT_OR_HALT; the same value in an older basic does not."""
    monkeypatch.setattr(gates, "KR_BASIC_HALT_STOP_NAMES", ("SUSPENDED",))
    monkeypatch.setattr(gates, "KR_BASIC_HALT_TRADABLE_STATUSES", ("untradable",))
    forced = {**QUIET, "forced_by": "ALERT_OR_HALT", "forced_hits": ["ALERT_OR_HALT"]}
    assert _pre(_q(basic=SUSPENDED)) == forced
    assert _pre(_q(basic={"tradableStatus": "untradable"})) == forced
    older = _q(basic={**SUSPENDED, "localTradedAt": "2026-09-17T20:00:00+09:00"})
    assert _pre(older) == UNVERIFIED_STATUS


def test_a_stale_or_unverified_basic_never_forces(monkeypatch):
    """Ruling R-65 (spec §3.1): the status fields count only from a quote not older than the
    signal session; a quote without ``localTradedAt`` or from 2026-09-17 on the N3 night is
    unverified and never forces, even with a recorded halt value."""
    monkeypatch.setattr(gates, "KR_BASIC_HALT_STOP_NAMES", ("SUSPENDED",))
    for basic, drop in ((SUSPENDED, ("localTradedAt",)),
                        ({**SUSPENDED, "localTradedAt": "2026-09-17T20:00:00+09:00"}, ()),
                        ({"localTradedAt": "2026-09-17T20:00:00+09:00"}, ())):
        q = _q(basic=basic, drop_basic=drop)
        assert q.kr.status_verified is (not drop)
        assert _pre(q) == UNVERIFIED_STATUS, (basic, drop)


def test_a_basic_without_status_fields_never_forces():
    """Ruling R-19: a basic without ``tradeStopType`` is ``halted`` at HEAD (fail-closed), but
    the precheck reads the raw fields: unverified, a degraded HOLD, never a forced EXIT."""
    q = _q(drop_basic=("tradeStopType",))
    assert q.kr.halted is True and q.kr.trade_stop_name is None
    assert _pre(q) == UNVERIFIED_STATUS


def test_surge_warn_designation_ref_price_and_zero_volume_alone_never_force():
    """Ruling R-30: the surge proxy, a WARN designation, a REF_PRICE notice and a zero volume
    on a verified close are informational; none of them is a forced rule."""
    q = _with(_q(), kr={"warn_designation": True, "ref_price_in_window": True}, surge_proxy=True,
              zero_volume_last_bar=True)
    assert _pre(q) == QUIET


def test_exit_before_rides_only_on_the_hold_path():
    advance = _q(dart_filings=lambda t, a: _i_list(ADVANCE_FILINGS))
    assert advance.manage["event_candidate"] == "2026-09-29"
    assert _pre(advance) == {**QUIET, "exit_before": "2026-09-29"}
    forced = _pre(advance, kr_position_state(current_stop=77200))
    assert (forced["forced_by"], forced["exit_before"]) == ("STOP_BREACHED", None)
    known = _pre(advance, kr_position_state(exit_before="2026-09-28"))
    assert known["exit_before"] == "2026-09-28" and known["warnings"] == []


def test_kr_status_unverified_warning_rule():
    """C.KR_STATUS_UNVERIFIED rides on the manage plan (spec:1281) for an unverified quote."""
    assert _pre(_q(drop_basic=("localTradedAt",)))["warnings"] == [C.KR_STATUS_UNVERIFIED]
    assert _pre(_q(drop_basic=("tradableStatus",)))["warnings"] == [C.KR_STATUS_UNVERIFIED]
    older = _q(basic={"localTradedAt": "2026-09-17T20:00:00+09:00"})
    assert _pre(older)["warnings"] == [C.KR_STATUS_UNVERIFIED]
    stale = _pre(_with(_q(drop_basic=("tradeStopType",)), data={"stale": True}))
    assert stale["codes"] == ["DATA_STALE"] and stale["warnings"] == [C.KR_STATUS_UNVERIFIED]


def test_notices_unverified_warning_rule():
    """C.NOTICES_UNVERIFIED for a PARTIAL or UNAVAILABLE KOSCOM notice list."""
    for status in (C.SRC_PARTIAL, C.SRC_UNAVAILABLE):
        q = _with(_q(), sources={**_q().sources, "kr_notices": status})
        assert _pre(q)["warnings"] == [C.NOTICES_UNVERIFIED], status


def test_disclosures_unverified_warning_rule():
    """C.DISCLOSURES_UNVERIFIED for a PARTIAL or UNAVAILABLE DART list, on EXIT too."""
    for status in (C.SRC_PARTIAL, C.SRC_UNAVAILABLE):
        q = _with(_q(), sources={**_q().sources, "dart": status})
        assert _pre(q)["warnings"] == [C.DISCLOSURES_UNVERIFIED], status
        forced = _pre(q, kr_position_state(current_stop=77200))
        assert forced["warnings"] == [C.DISCLOSURES_UNVERIFIED], status


def test_event_unavoidable_warning_rule():
    """C.EVENT_UNAVOIDABLE: a new blocking reaction on the next session keeps exit_before."""
    started = _q(dart_filings=lambda t, a: _i_list(STARTED_FILINGS))
    assert started.manage["event_candidate"] == "2026-09-23"
    assert _pre(started) == {**QUIET, "warnings": [C.EVENT_UNAVOIDABLE]}
    assert _pre(started, kr_position_state(current_stop=77200))["warnings"] == []
    assert _pre(_with(started, data={"stale": True}))["warnings"] == []


def test_only_manage_warnings_ride():
    noisy = (C.EARNINGS_DATE_UNKNOWN, C.SIGNAL_DAY_FLOW_MISSING, C.FLOW_DATA_MISSING,
             C.HISTORY_ADJUSTED, C.WARN_DESIGNATION, C.CALENDAR_TABLE_EXPIRING)
    q = _with(_q(), warnings=noisy)
    assert _pre(q)["warnings"] == ["EARNINGS_DATE_UNKNOWN", "CALENDAR_TABLE_EXPIRING"]
    assert gates.MANAGE_PLAN_WARNINGS == (
        C.EARNINGS_DATE_UNKNOWN, C.CALENDAR_TABLE_EXPIRING, C.CALENDAR_TABLE_EXPIRED,
        C.EVENT_UNAVOIDABLE, C.KR_STATUS_UNVERIFIED, C.NOTICES_UNVERIFIED,
        C.DISCLOSURES_UNVERIFIED)


def test_the_time_stop_night_and_the_us_path():
    pre = _pre(manage_snapshot(N5), kr_position_state(N5))
    assert (pre["forced_by"], pre["forced_hits"]) == ("TIME_STOP", ["TIME_STOP"])
    assert _pre(us_manage_snapshot(), us_position_state()) == QUIET


def test_precheck_state_round_trips():
    pre = gates.manage_precheck(_q(dart_filings=lambda t, a: _i_list(ADVANCE_FILINGS)),
                                kr_position_state())
    assert ManagePrecheck.from_state(json.loads(json.dumps(pre.to_state()))) == pre
    assert pre.exit_before == date(2026, 9, 29)


@pytest.mark.parametrize("exit_before", ["2026-09-21", "2026-09-22", "2026-09-23"])
def test_a_past_or_next_session_exit_before_is_echoed_without_warning(exit_before):
    """Ruling R-66 (critic R17): an E0 already passed, or on the next session, while the
    position is open is alpha-pulse's own exit to make (A7); MANAGE holds and echoes it, with no
    EVENT_UNAVOIDABLE (that warning names a new event, reason_text.py)."""
    assert _pre(_q(), kr_position_state(exit_before=exit_before)) == {
        **QUIET, "exit_before": exit_before}


def test_the_entry_plan_owns_the_exit_rules():
    """spec §3.14 / §5.8 single owner: the time stop, the invalidation and the target come from
    the stored ENTER, never from RULES (every sample plan's 5 equals RULES' BREAKOUT 5)."""
    def plan_with(edit) -> dict:
        p = copy.deepcopy(kr_enter_plan())
        edit(p)
        return p

    short = kr_position_state(plan=plan_with(
        lambda p: p["exit_rules"].update(time_stop_sessions=3)))
    q = manage_snapshot(position=short)
    assert q.manage["window_end"] == "2026-09-28"
    assert _pre(q, short) == {**QUIET, "forced_by": "TIME_STOP", "forced_hits": ["TIME_STOP"]}
    high = kr_position_state(plan=plan_with(
        lambda p: p["exit_rules"].update(invalidation_close_below=77300)))
    assert _pre(manage_snapshot(position=high), high)["forced_by"] == "INVALIDATION_CLOSE"
    near = kr_position_state(plan=plan_with(lambda p: p["target"].update(price=80000)))
    assert manage_snapshot(position=near).manage["to_target_r"] == 1.1575


def test_a_partial_notice_list_still_forces_what_it_found():
    """Ruling R-19: a PARTIAL list still forces what it found (the warning rides); dropping
    the found designation would turn the protective EXIT into a degraded HOLD."""
    notices = _with(_q(), sources={**_q().sources, "kr_notices": C.SRC_PARTIAL},
                    kr={"active_designations": ("투자경고",)})
    assert _pre(notices) == {**QUIET, "forced_by": "ALERT_OR_HALT",
                             "forced_hits": ["ALERT_OR_HALT"], "warnings": ["NOTICES_UNVERIFIED"]}
    dart = _with(_q(), sources={**_q().sources, "dart": C.SRC_PARTIAL},
                 kr={"long_term_designations": ("관리종목",)})
    assert _pre(dart) == {**QUIET, "forced_by": "ALERT_OR_HALT",
                          "forced_hits": ["ALERT_OR_HALT"], "warnings": ["DISCLOSURES_UNVERIFIED"]}


def test_a_locked_limit_down_close_breaches_only_when_it_traded():
    """spec:1286 (a stop the lock left unfilled): a traded lock at 52,400 breaches the 70,800
    stop; the same bar with zero volume is PRICE_UNVERIFIED, never a forced EXIT (C-3)."""
    traded = manage_snapshot(fetchers=locked_limit_down_fetchers(500000))
    assert _pre(traded) == {**QUIET, "forced_by": "STOP_BREACHED",
                            "forced_hits": ["STOP_BREACHED", "INVALIDATION_CLOSE"]}
    frozen = manage_snapshot(fetchers=locked_limit_down_fetchers(0))
    assert _pre(frozen) == {**QUIET, "verified": False, "codes": ["PRICE_UNVERIFIED"]}


def test_a_snapped_us_close_on_the_stop_breaches():
    """Ruling R-26: a float32 close equal to the stop (119.80000305175781 vs 119.80) breaches."""
    position = us_position_state(current_stop=119.8)
    q = us_manage_snapshot(fetchers=us_noisy_close_fetchers(), current_stop=119.8)
    assert _pre(q, position) == {**QUIET, "forced_by": "STOP_BREACHED",
                                 "forced_hits": ["STOP_BREACHED"]}


def test_basic_down_and_lagging_bars_are_a_mismatch():
    """Ruling R-31's second guard: no ``localTradedAt`` and both bar sets one session behind --
    the index rule expects 2026-09-21 (not stale) and SESSIONS_MISMATCH reviews the night."""
    q = manage_snapshot(fetchers=lagging_bars_fetchers(drop_basic=("localTradedAt",)))
    assert (q.signal_date, q.data.expected_last_session, q.data.stale) == (
        "2026-09-21", "2026-09-21", False)
    assert _pre(q) == {**QUIET, "verified": False, "codes": ["SESSIONS_MISMATCH"],
                       "warnings": ["KR_STATUS_UNVERIFIED"]}


def test_a_fill_after_the_signal_session_is_a_mismatch():
    """Ruling R-41: a fill dated after the signal session counts 0 sessions."""
    position = kr_position_state(fill_date="2026-09-23")
    q = manage_snapshot(position=position)
    assert (q.manage["sessions_held"], q.manage["mfe_r"]) == (0, None)
    assert _pre(q, position) == {**QUIET, "verified": False, "codes": ["SESSIONS_MISMATCH"]}


def test_a_saturday_reaction_after_a_friday_night_is_unavoidable():
    """Review Focus 4 at precheck level (W5): on Friday 2026-09-25 a provisional-earnings
    window opening Saturday 2026-09-26 keeps exit_before and warns (time stop 8, unforced)."""
    plan = copy.deepcopy(kr_enter_plan())
    plan["exit_rules"]["time_stop_sessions"] = 8
    position = kr_position_state("2026-09-25", plan=plan)
    q = manage_snapshot("2026-09-25", position=position, fetchers=kr_manage_fetchers(
        dart_filings=lambda t, a: _i_list(SATURDAY_FILINGS)))
    assert (q.manage["window_end"], q.manage["event_candidate"]) == ("2026-10-05", "2026-09-26")
    assert _pre(q, position) == {**QUIET, "warnings": [C.EVENT_UNAVOIDABLE]}


@pytest.mark.parametrize("basic,drop", [
    ({"tradableStatus": "untradable"}, ("tradeStopType",)),
    (SUSPENDED, ("tradableStatus",)),
], ids=["recorded-tradable-no-tradeStopType", "recorded-stop-name-no-tradableStatus"])
def test_a_fresh_basic_missing_a_field_never_forces_a_recorded_value(monkeypatch, basic, drop):
    """Final review F3 (ruling R-65): once halt values are recorded, a fresh basic that misses
    one status field and shows a recorded value in the other is unverified (a degraded HOLD
    with KR_STATUS_UNVERIFIED), never ALERT_OR_HALT. Break: drop the missing-field guard in
    ``gates._kr_basic`` -- the recorded value forces a non-degraded EXIT."""
    monkeypatch.setattr(gates, "KR_BASIC_HALT_STOP_NAMES", ("SUSPENDED",))
    monkeypatch.setattr(gates, "KR_BASIC_HALT_TRADABLE_STATUSES", ("untradable",))
    q = _q(basic=basic, drop_basic=drop)
    assert (q.kr.status_verified, q.kr.halted) == (True, True)
    assert q.kr.local_traded_at == "2026-09-22T20:00:00+09:00"
    assert _pre(q) == UNVERIFIED_STATUS


def test_a_close_exactly_at_the_invalidation_level_does_not_force():
    """Final review F5 (spec §3.14: ``C < invalidation_close_below``, as settle's
    evaluate.py): a close equal to the invalidation level holds; one tick below forces.
    Break: ``close <= invalidation`` -- an EXIT [INVALIDATION_CLOSE] on a close at the level."""
    position = kr_position_state(exit_before="2026-09-28")
    at = _pre(_with(_q(), manage={"close": 71700.0}), position)
    assert at == {**QUIET, "exit_before": "2026-09-28"}
    below = _pre(_with(_q(), manage={"close": 71600.0}), position)
    assert (below["forced_by"], below["forced_hits"]) == ("INVALIDATION_CLOSE",
                                                          ["INVALIDATION_CLOSE"])
    plan = copy.deepcopy(kr_enter_plan())
    plan["exit_rules"]["invalidation_close_below"] = 77200  # the N3 close itself
    level = kr_position_state(plan=plan)
    assert _pre(manage_snapshot(position=level), level) == QUIET


@pytest.mark.parametrize("basic,drop", [
    ({"localTradedAt": "2026-09-17T20:00:00+09:00"}, ()),
    ({}, ("localTradedAt",)),
    ({}, ()),
], ids=["older-quote", "no-localTradedAt", "fresh-quote"])
def test_a_lagging_stock_bar_is_stale_whatever_the_quote_date(basic, drop):
    """Final review M1 (ruling R-31's fallback, applied to an older quote too): on the N3 night
    the stock bars end 2026-09-21 while the index has 2026-09-22. The expected session is the
    later of the quote's KST date and the last confirmed index session, so the missing stock
    bar is DATA_STALE however old the quote is -- never a forced EXIT on the 2026-09-21 close
    (74,800 under a 75,000 stop) with a book that lags too. Break: expect the older quote's date
    (2026-09-17, in both bar sets) -- verified and STOP_BREACHED."""
    position = kr_position_state(sessions_held=2, current_stop=75000)
    q = manage_snapshot(position=position,
                        fetchers=stock_lagging_fetchers(basic=basic, drop_basic=drop))
    assert (q.signal_date, q.manage["sessions_held"], q.manage["close"]) == (
        "2026-09-21", 2, 74800.0)
    assert (q.data.expected_last_session, q.data.stale) == (N3, True)
    warnings = [] if basic == {} and drop == () else ["KR_STATUS_UNVERIFIED"]
    assert _pre(q, position) == {**QUIET, "verified": False, "codes": ["DATA_STALE"],
                                 "warnings": warnings}


def test_missing_index_bars_are_data_unavailable():
    """Final review M11: no ^KS11 series at all is DATA_UNAVAILABLE (no session count, no
    forced rule). Break: test ``stock_ok`` alone -- the missing index loses its code."""
    stock = stock_lagging_frames()[KR_TICKER]
    q = manage_snapshot(position=kr_position_state(sessions_held=2),
                        fetchers=kr_manage_fetchers(bars=bars_from({KR_TICKER: stock})))
    assert (q.data.stock_ok, q.data.index_ok, q.manage["sessions_held"]) == (True, False, None)
    assert _pre(q, kr_position_state(sessions_held=2)) == {
        **QUIET, "verified": False, "codes": ["DATA_UNAVAILABLE"]}


def test_a_non_finite_index_close_is_bar_nan():
    """Final review M13: an index whose last confirmed close is +inf (the NaN check of
    ``bar_nan`` does not catch it) is BAR_NAN through the builder's own check. Break: drop the
    ``math.isfinite`` test of the index close -- the night verifies beside a broken index bar."""
    index = kr_index_frame(with_future=True)
    index.loc[pd.Timestamp(N3), "Close"] = float("inf")
    bars = bars_from({KR_TICKER: kr_breakout_frame(with_future=True), KR_INDEX: index})
    q = manage_snapshot(fetchers=kr_manage_fetchers(bars=bars))
    assert (q.data.bar_nan, q.manage["index_close_finite"]) == (False, False)
    assert _pre(q) == {**QUIET, "verified": False, "codes": ["BAR_NAN"]}
