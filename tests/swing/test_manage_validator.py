"""The Manage Validator (spec §5.6 manage; rulings R-10, R-11, R-22, R-39, R-42)."""

from __future__ import annotations

import copy
from datetime import datetime

import pytest

from tests.swing._fakes import KR_INDEX, bars_from, dart_list_payload, us_breakout_fetchers
from tests.swing._llm_states import (
    KR_ENTER_PLAN_ID,
    KR_MANAGE_ADVANCED_HOLD_PLAN_ID,
    KR_MANAGE_BAD_PLAN_PLAN_ID,
    KR_MANAGE_CORP_ACTION_EXIT_PLAN_ID,
    KR_MANAGE_DEGRADED_HOLD_PLAN_ID,
    KR_MANAGE_DEV_ADVANCED_PLAN_ID,
    KR_MANAGE_DEV_EXIT_PLAN_ID,
    KR_MANAGE_DEV_HOLD_PLAN_ID,
    KR_MANAGE_DEV_UNVERIFIED_PLAN_ID,
    KR_MANAGE_HALT_EXIT_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
    KR_MANAGE_LANDMINE_EXIT_PLAN_ID,
    KR_MANAGE_MISMATCH_PLAN_ID,
    KR_MANAGE_NEXT_SESSION_EXIT_BEFORE_PLAN_ID,
    KR_MANAGE_NO_BARS_PLAN_ID,
    KR_MANAGE_PARTIAL_NOTICES_EXIT_PLAN_ID,
    KR_MANAGE_PASSED_EXIT_BEFORE_PLAN_ID,
    KR_MANAGE_STALE_PLAN_ID,
    KR_MANAGE_STOP_EXIT_PLAN_ID,
    KR_MANAGE_TIME_STOP_EXIT_PLAN_ID,
    KR_MANAGE_UNAVOIDABLE_HOLD_PLAN_ID,
    KR_MANAGE_VALIDATION_FAILED_PLAN_ID,
    KST,
    OFF_FLAGS,
    US_MANAGE_HOLD_PLAN_ID,
)
from tests.swing._manage_samples import (
    ADVANCE_FILINGS,
    KR_POSITION_SHA_N3,
    N3,
    N5,
    STALE_NIGHT,
    STARTED_FILINGS,
    US_ENTER_PLAN_ID,
    US_POSITION_SHA,
    kr_enter_plan,
    kr_manage_fetchers,
    manage_initial_state,
    night_as_of,
    us_book_json,
    us_enter_plan,
)
from tests.swing._synthetic import kr_index_frame
from tradingagents.agents.context import build_instrument_context
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.dataflows.swing_naver import Notice, NoticeList
from tradingagents.swing import contract as C, validator
from tradingagents.swing.book import book_to_state, parse_book, position_state
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.state import initial_state
from tradingagents.swing.store import claims_key_for
from tradingagents.swing.validator import ForcedExitError, materialize_manage

WARNING_NOTICE = Notice(datetime(2026, 9, 21, 17, 0, tzinfo=KST), "삼성전자(주) 투자경고종목 지정")
MANAGE_KR_SOURCES = {**dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK), "news": C.SRC_NOT_USED}
N3_HOLD_MARKDOWN = (
    "**Swing Decision**: HOLD (decided by MANAGE_RULES; degraded: no)\n\n"
    f"**Position**: swp-0002 (entry plan {KR_ENTER_PLAN_ID}) — filled 2026-09-18 at 72,500; "
    "sessions held 3 of 5; stop 70,800; target 80,300; open 1.85R (MFE 1.98R, MAE -0.17R)\n\n"
    "**Action**: execution none; sell none; new stop none; forced by none; shadow action none\n\n"
    "**Exit Before**: none\n\n"
    "**Reason Codes**\n\n"
    "| code | 설명 | description |\n|---|---|---|\n"
    "| NO_CHANGE | 강제 규칙에 해당이 없다. 보유한다. | No forced rule applies; hold. |\n\n"
    "**Warnings**\n\n(none)\n"
)


def _notices(*, complete: bool = True):
    return lambda t, a: NoticeList(notices=(WARNING_NOTICE,), complete=complete, pages_fetched=1)


def _list(filings) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(list(filings)))),
                    detail="", pages_fetched=1)


def _state(night: str = N3, *, flags: C.RunFlags = OFF_FLAGS, fetchers=None,
           **position_overrides) -> dict:
    """``manage_initial_state`` with the manage quant and Pre-Check updates applied."""
    state = manage_initial_state(night, flags=flags, **position_overrides)
    q = build_quant(state["company_of_interest"], as_of=night_as_of(night), mode=C.MODE_MANAGE,
                    book=None, position=state["swing_position"], track_record="", executable=False,
                    fetchers=fetchers or kr_manage_fetchers(), realtime=True)
    state["swing_quant"] = q.to_state()
    pre = gates.manage_precheck(QuantSnapshot.from_state(state["swing_quant"]),
                                state["swing_position"])
    state["swing_manage_precheck"] = pre.to_state()
    return state


def _m(state: dict):
    return materialize_manage(state, generated_at=night_as_of(state["trade_date"]))


def _summary(payload: dict) -> tuple:
    return (payload["action"], payload["decided_by"], payload["reason_codes"],
            payload["warnings"], payload["degraded"])


def test_a_quiet_night_is_a_hold():
    m = _m(_state())
    p = m.payload
    assert _summary(p) == ("HOLD", "MANAGE_RULES", ["NO_CHANGE"], [], False)
    assert p["plan_id"] == KR_MANAGE_HOLD_PLAN_ID and m.outcome == "HOLD" and m.swing_eval is None
    assert (p["forced_by"], p["execution"], p["sell_pct_of_remaining"], p["new_stop_price"],
            p["shadow_action"], p["exit_before"]) == (None, None, None, None, None, None)
    assert p["previous_stop_price"] == 70800 and isinstance(p["previous_stop_price"], int)
    assert (p["position_id"], p["entry_plan_id"], p["position_snapshot_sha"]) == (
        "swp-0002", KR_ENTER_PLAN_ID, KR_POSITION_SHA_N3)
    assert (p["signal_date"], p["trade_date"], p["stale_after"]) == (
        N3, N3, "2026-09-23T09:00:00+09:00")
    assert p["sources"] == MANAGE_KR_SOURCES
    assert m.markdown == N3_HOLD_MARKDOWN


@pytest.mark.parametrize("night,overrides,fetch,code,plan_id", [
    (N3, {"current_stop": 77200}, {}, "STOP_BREACHED", KR_MANAGE_STOP_EXIT_PLAN_ID),
    (N5, {}, {}, "TIME_STOP", KR_MANAGE_TIME_STOP_EXIT_PLAN_ID),
    (N3, {}, {"kr_notices": _notices()}, "ALERT_OR_HALT", KR_MANAGE_HALT_EXIT_PLAN_ID),
    (N3, {}, {"dart_disclosures": lambda t, a: _list([("20260921", "유상증자결정", "")])},
     "LANDMINE", KR_MANAGE_LANDMINE_EXIT_PLAN_ID),
    (N3, {}, {"dart_disclosures": lambda t, a: _list([("20260921", "주식분할결정", "")])},
     "CORP_ACTION", KR_MANAGE_CORP_ACTION_EXIT_PLAN_ID),
])
def test_forced_exits(night, overrides, fetch, code, plan_id):
    """Each forced rule is ``EXIT [code]`` at the next open for 100 % (ruling R-23); the
    KOSCOM 투자경고 notice forces ALERT_OR_HALT (an unrecorded basic value never does, R-65)."""
    p = _m(_state(night, fetchers=kr_manage_fetchers(**fetch), **overrides)).payload
    assert _summary(p) == ("EXIT", "MANAGE_RULES", [code], [], False)
    assert (p["forced_by"], p["execution"], p["sell_pct_of_remaining"]) == (code, "NEXT_OPEN", 100)
    assert p["plan_id"] == plan_id


def test_hold_variants_carry_the_precheck_exit_before_and_warnings():
    advance = _m(_state(fetchers=kr_manage_fetchers(
        dart_filings=lambda t, a: _list(ADVANCE_FILINGS)))).payload
    assert (advance["exit_before"], advance["plan_id"]) == ("2026-09-29",
                                                            KR_MANAGE_ADVANCED_HOLD_PLAN_ID)
    started = _m(_state(fetchers=kr_manage_fetchers(
        dart_filings=lambda t, a: _list(STARTED_FILINGS)))).payload
    assert _summary(started) == ("HOLD", "MANAGE_RULES", ["NO_CHANGE"], ["EVENT_UNAVOIDABLE"],
                                 False)
    assert started["plan_id"] == KR_MANAGE_UNAVOIDABLE_HOLD_PLAN_ID
    degraded = _m(_state(fetchers=kr_manage_fetchers(drop_basic=("tradeStopType",)))).payload
    assert _summary(degraded) == ("HOLD", "MANAGE_RULES", ["NO_CHANGE"],
                                  ["KR_STATUS_UNVERIFIED"], True)
    assert degraded["plan_id"] == KR_MANAGE_DEGRADED_HOLD_PLAN_ID


def test_unverified_data_is_a_review():
    mismatch = _m(_state(sessions_held=4)).payload
    assert _summary(mismatch) == ("REVIEW", "MANAGE_RULES", ["SESSIONS_MISMATCH"], [], True)
    assert mismatch["plan_id"] == KR_MANAGE_MISMATCH_PLAN_ID
    stale_fetch = kr_manage_fetchers(basic={"localTradedAt": "2026-09-28T20:00:00+09:00"})
    stale = _m(_state(STALE_NIGHT, fetchers=stale_fetch, current_stop=80600)).payload
    assert _summary(stale) == ("REVIEW", "MANAGE_RULES", ["DATA_STALE", "SESSIONS_MISMATCH"], [],
                               True)
    assert (stale["signal_date"], stale["plan_id"]) == ("2026-09-25", KR_MANAGE_STALE_PLAN_ID)


def test_a_review_and_a_forced_exit_echo_the_previous_exit_before():
    """INTEGRATION §1c / ruling R-22 (final review M9): only a HOLD carries an updated
    ``exit_before``; a data REVIEW and a forced EXIT carry E0, the book's 2026-09-28 here.
    Break: emit ``exit_before`` None on either -- alpha-pulse loses the date it would compare."""
    e0 = "2026-09-28"
    mismatch = _m(_state(sessions_held=4, exit_before=e0)).payload
    stale_fetch = kr_manage_fetchers(basic={"localTradedAt": "2026-09-28T20:00:00+09:00"})
    stale = _m(_state(STALE_NIGHT, fetchers=stale_fetch, current_stop=80600,
                      exit_before=e0)).payload
    stop = _m(_state(current_stop=77200, exit_before=e0)).payload
    time_stop = _m(_state(N5, exit_before=e0)).payload
    dev_exit = _m(_state(flags=C.RunFlags(C.LIVE_OFF, dev=True), current_stop=77200,
                         exit_before=e0)).payload
    assert [(p["action"], p["reason_codes"], p["exit_before"])
            for p in (mismatch, stale, stop, time_stop, dev_exit)] == [
        ("REVIEW", ["SESSIONS_MISMATCH"], e0),
        ("REVIEW", ["DATA_STALE", "SESSIONS_MISMATCH"], e0),
        ("EXIT", ["STOP_BREACHED"], e0),
        ("EXIT", ["TIME_STOP"], e0),
        ("REVIEW", ["DEV_MODE"], e0),
    ]


def test_dev_wraps_a_hold_or_an_exit_but_not_a_review():
    """Ruling R-11 (C-4): ``--dev`` wraps a computed HOLD or EXIT as ``REVIEW [DEV_MODE]`` with
    ``shadow_action`` and the precheck's ``exit_before`` (R-22); a computed REVIEW is emitted as
    computed."""
    dev = C.RunFlags(C.LIVE_OFF, dev=True)
    hold = _m(_state(flags=dev)).payload
    assert _summary(hold) == ("REVIEW", "VALIDATOR", ["DEV_MODE"], [], False)
    assert (hold["shadow_action"], hold["forced_by"], hold["plan_id"]) == (
        "HOLD", None, KR_MANAGE_DEV_HOLD_PLAN_ID)
    exit_ = _m(_state(flags=dev, current_stop=77200)).payload
    assert (exit_["shadow_action"], exit_["forced_by"], exit_["plan_id"]) == (
        "EXIT", "STOP_BREACHED", KR_MANAGE_DEV_EXIT_PLAN_ID)
    stale_fetch = kr_manage_fetchers(basic={"localTradedAt": "2026-09-28T20:00:00+09:00"})
    review = _m(_state(STALE_NIGHT, flags=dev, fetchers=stale_fetch, current_stop=80600)).payload
    assert (review["decided_by"], review["plan_id"]) == ("MANAGE_RULES", KR_MANAGE_STALE_PLAN_ID)
    advanced = _m(_state(flags=dev, fetchers=kr_manage_fetchers(
        dart_filings=lambda t, a: _list(ADVANCE_FILINGS)))).payload
    assert (advanced["exit_before"], advanced["shadow_action"], advanced["plan_id"]) == (
        "2026-09-29", "HOLD", KR_MANAGE_DEV_ADVANCED_PLAN_ID)
    unverified = _m(_state(flags=dev, fetchers=kr_manage_fetchers(
        drop_basic=("tradeStopType",)))).payload
    assert _summary(unverified) == ("REVIEW", "VALIDATOR", ["DEV_MODE"], ["KR_STATUS_UNVERIFIED"],
                                    False)
    assert unverified["plan_id"] == KR_MANAGE_DEV_UNVERIFIED_PLAN_ID


def test_dev_leaves_a_validation_failure_unwrapped(monkeypatch):
    """Ruling R-11 (C-4): a computed REVIEW -- here VALIDATION_FAILED -- is emitted as computed
    under --dev, with no DEV_MODE and no shadow_action."""
    real = validator.render_manage_markdown
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ZeroDivisionError("render")
        return real(*args, **kwargs)

    monkeypatch.setattr(validator, "render_manage_markdown", flaky)
    p = _m(_state(flags=C.RunFlags(C.LIVE_OFF, dev=True))).payload
    assert _summary(p) == ("REVIEW", "VALIDATOR", ["VALIDATION_FAILED"], [], True)
    assert (p["shadow_action"], p["plan_id"]) == (None, KR_MANAGE_VALIDATION_FAILED_PLAN_ID)


def test_the_us_position_holds():
    """Ruling R-09: the market-neutral path holds the synthetic US position (KR rules skipped)."""
    pb = parse_book(us_book_json(), required=True, now=None)
    position = position_state(pb, "swp-0003", us_enter_plan())
    as_of = night_as_of("2026-09-17")
    state = initial_state(ticker="ACME", trade_date="2026-09-17", mode=C.MODE_MANAGE,
                          run_id="7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f", as_of=as_of,
                          flags=C.RunFlags(C.LIVE_OFF), book=book_to_state(pb.book),
                          position=position, manage_since="2026-09-16", track_record="",
                          instrument_context=build_instrument_context("ACME"))
    q = build_quant("ACME", as_of=as_of, mode=C.MODE_MANAGE, book=None, position=position,
                    track_record="", executable=False, fetchers=us_breakout_fetchers())
    state["swing_quant"] = q.to_state()
    state["swing_manage_precheck"] = gates.manage_precheck(q, position).to_state()
    p = materialize_manage(state, generated_at=as_of).payload
    assert _summary(p) == ("HOLD", "MANAGE_RULES", ["NO_CHANGE"], [], False)
    assert (p["plan_id"], p["entry_plan_id"], p["position_snapshot_sha"]) == (
        US_MANAGE_HOLD_PLAN_ID, US_ENTER_PLAN_ID, US_POSITION_SHA)
    assert (p["previous_stop_price"], p["currency"], p["stale_after"]) == (
        99.5, "USD", "2026-09-17T09:30:00-04:00")


def test_a_forced_exit_that_cannot_be_built_raises(monkeypatch):
    """Ruling R-10: a forced EXIT (or its --dev REVIEW) that cannot be built is rc 1, never a
    silent HOLD or a REVIEW."""

    def broken(*args, **kwargs):
        raise ValueError("cannot build")

    monkeypatch.setattr(validator, "build_manage_plan", broken)
    with pytest.raises(ForcedExitError):
        _m(_state(current_stop=77200))
    with pytest.raises(ForcedExitError):
        _m(_state(flags=C.RunFlags(C.LIVE_OFF, dev=True), current_stop=77200))


def test_a_forced_exit_whose_markdown_fails_raises(monkeypatch):
    def broken(*args, **kwargs):
        raise KeyError("x")

    monkeypatch.setattr(validator, "render_manage_markdown", broken)
    with pytest.raises(ForcedExitError):
        _m(_state(current_stop=77200))


def test_any_other_failure_is_validation_failed(monkeypatch, capsys):
    """Ruling R-10: any other exception is REVIEW [VALIDATION_FAILED] by the VALIDATOR with E0
    and the precheck warnings, named on stderr by one ``[swing error]`` line."""
    real = validator.render_manage_markdown
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ZeroDivisionError("render")
        return real(*args, **kwargs)

    monkeypatch.setattr(validator, "render_manage_markdown", flaky)
    p = _m(_state(fetchers=kr_manage_fetchers(drop_basic=("tradeStopType",)),
                  exit_before="2026-09-28")).payload
    assert _summary(p) == ("REVIEW", "VALIDATOR", ["VALIDATION_FAILED"], ["KR_STATUS_UNVERIFIED"],
                           True)
    assert p["exit_before"] == "2026-09-28"
    assert capsys.readouterr().err == (
        "[swing error] Swing Manage Validator: VALIDATION_FAILED ZeroDivisionError\n")


def test_the_validation_failed_ladder_drops_inputs():
    """Ruling R-42: each rung drops one more input; when not even the fallback envelope builds,
    ``RuntimeError`` (rc 1)."""
    no_precheck = {**_state(), "swing_manage_precheck": {}}
    p = _m(no_precheck).payload
    assert _summary(p) == ("REVIEW", "VALIDATOR", ["VALIDATION_FAILED"], [], True)
    assert p["sources"] == MANAGE_KR_SOURCES
    no_snapshot = {**_state(), "swing_quant": {}}
    fallback = _m(no_snapshot).payload
    assert fallback["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
    assert (fallback["signal_date"], fallback["reason_codes"]) == (N3, ["VALIDATION_FAILED"])
    broken = _state()
    del broken["swing_position"]["snapshot_sha"]
    broken["swing_manage_precheck"] = {}
    with pytest.raises(RuntimeError, match="VALIDATION_FAILED manage plan"):
        _m(broken)


def test_the_second_rung_renders_without_the_position_facts(monkeypatch, capsys):
    """Ruling R-42: a render bug in the Position line fails rung 1 only; rung 2 drops the facts
    ("(not evaluated)"), so the night is REVIEW [VALIDATION_FAILED], not rc 1."""
    real = validator.render_manage_markdown

    def buggy(payload, *, position=None, facts=None):
        if facts is not None:
            raise ZeroDivisionError("position line bug")
        return real(payload, position=position, facts=facts)

    monkeypatch.setattr(validator, "render_manage_markdown", buggy)
    m = _m(_state())
    assert _summary(m.payload) == ("REVIEW", "VALIDATOR", ["VALIDATION_FAILED"], [], True)
    assert m.payload["plan_id"] == KR_MANAGE_VALIDATION_FAILED_PLAN_ID
    assert "**Position**: (not evaluated)" in m.markdown
    assert capsys.readouterr().err == (
        "[swing error] Swing Manage Validator: VALIDATION_FAILED ZeroDivisionError\n")


def test_a_bad_entry_plan_or_missing_bars_is_a_review():
    """Ruling R-16: a plan whose c does not recover is QUANT_ERROR before any fetch (the bars
    never load: DATA_UNAVAILABLE too, every source NOT_USED, the status unverified); a missing
    stock bar set is DATA_UNAVAILABLE. Both REVIEW by MANAGE_RULES, never a HOLD."""
    plan = copy.deepcopy(kr_enter_plan())
    plan["sizing"]["risk_per_share"] = 2420
    state = _state(plan=plan)
    outcome, payload, markdown = validator.materialize_manage_plan(
        state, generated_at=night_as_of(N3))
    assert (outcome, _summary(payload)) == ("REVIEW", (
        "REVIEW", "MANAGE_RULES", ["DATA_UNAVAILABLE", "QUANT_ERROR"], ["KR_STATUS_UNVERIFIED"],
        True))
    assert payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)
    assert (payload["signal_date"], payload["plan_id"]) == (N3, KR_MANAGE_BAD_PLAN_PLAN_ID)
    assert "**Position**: (not evaluated)" in markdown
    no_bars = kr_manage_fetchers(bars=bars_from({KR_INDEX: kr_index_frame(with_future=True)}))
    p = _m(_state(fetchers=no_bars)).payload
    assert _summary(p) == ("REVIEW", "MANAGE_RULES", ["DATA_UNAVAILABLE"], [], True)
    assert (p["sources"]["bars"], p["signal_date"], p["plan_id"]) == (
        "UNAVAILABLE", N3, KR_MANAGE_NO_BARS_PLAN_ID)


def test_a_forced_exit_on_a_partial_notice_list_is_not_degraded():
    """Ruling R-19 / §5.5: the found 투자경고 still forces on a PARTIAL list; an EXIT carries
    NOTICES_UNVERIFIED but is never degraded (only a HOLD is)."""
    p = _m(_state(fetchers=kr_manage_fetchers(kr_notices=_notices(complete=False)))).payload
    assert _summary(p) == ("EXIT", "MANAGE_RULES", ["ALERT_OR_HALT"], ["NOTICES_UNVERIFIED"],
                           False)
    assert (p["sources"]["kr_notices"], p["plan_id"]) == (
        "PARTIAL", KR_MANAGE_PARTIAL_NOTICES_EXIT_PLAN_ID)


@pytest.mark.parametrize("exit_before,plan_id", [
    ("2026-09-21", KR_MANAGE_PASSED_EXIT_BEFORE_PLAN_ID),
    ("2026-09-23", KR_MANAGE_NEXT_SESSION_EXIT_BEFORE_PLAN_ID),
])
def test_a_passed_exit_before_is_a_plain_hold(exit_before, plan_id):
    """Ruling R-66 (critic R17): TA holds and echoes an E0 that alpha-pulse should already have
    acted on; the HOLD claims the key like any verified HOLD (INTEGRATION tells alpha-pulse)."""
    p = _m(_state(exit_before=exit_before)).payload
    assert _summary(p) == ("HOLD", "MANAGE_RULES", ["NO_CHANGE"], [], False)
    assert (p["exit_before"], p["plan_id"], claims_key_for(p)) == (exit_before, plan_id, True)
