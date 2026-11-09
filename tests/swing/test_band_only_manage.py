"""C-3: a band-only MANAGE night still runs the non-price forced rules (spec §3.14, §8; rulings
R-15, R-16; controller C-3).

When the KRX band test is the only verification failure (cross-check and tick history passed,
no other data code), the close is not read: STOP_BREACHED and INVALIDATION_CLOSE are not
evaluated, ALERT_OR_HALT, LANDMINE, CORP_ACTION and TIME_STOP are. The first true one gives a
degraded, claimed EXIT whose ``reason_codes`` are every true non-price code plus
PRICE_UNVERIFIED in ``REASON_CODES`` order; none true is ``REVIEW [PRICE_UNVERIFIED]``. Any other
data failure beside it is the verification-first REVIEW. A real limit-down lock (close at the
lower limit, inside the band's lower margin) stays a verified STOP_BREACHED, also at a base where
the draft limit formula puts the lower limit 2-4 ticks lower (controller C-12, R-91).
"""

from __future__ import annotations

import copy
import dataclasses
import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from tests.swing._band_samples import BAND_COLUMNS, all_four, bogus_bar_fetchers
from tests.swing._fakes import (
    KR_INDEX,
    KR_TICKER,
    KST,
    bars_from,
    dart_list_payload,
    kr_trend_payload,
)
from tests.swing._llm_states import (
    KR_ENTER_PLAN_ID,
    KR_MANAGE_BAND_CORP_ACTION_EXIT_PLAN_ID,
    KR_MANAGE_BAND_DEV_EXIT_PLAN_ID,
    KR_MANAGE_BAND_EDGE_STOP_EXIT_PLAN_ID,
    KR_MANAGE_BAND_HALT_EXIT_PLAN_ID,
    KR_MANAGE_BAND_HALT_PARTIAL_EXIT_PLAN_ID,
    KR_MANAGE_BAND_HALT_TIME_STOP_EXIT_PLAN_ID,
    KR_MANAGE_BAND_LANDMINE_EXIT_PLAN_ID,
    KR_MANAGE_BAND_REVIEW_PLAN_ID,
    KR_MANAGE_BAND_STALE_REVIEW_PLAN_ID,
    KR_MANAGE_BAND_TIME_STOP_EXIT_PLAN_ID,
)
from tests.swing._manage_runs import ops_store, run_kr_manage, seed_kr_entry
from tests.swing._manage_samples import (
    ADVANCE_FILINGS,
    N3,
    N5,
    kr_manage_fetchers,
    kr_position_state,
    manage_book_json,
    manage_initial_state,
    manage_snapshot,
    night_as_of,
)
from tests.swing._runner_helpers import fixed_clock, payload_of, run, swing_environ
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tests.swing_contract.harness_swing import FIXTURES, shape_mismatches
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.dataflows.swing_naver import parse_trend
from tradingagents.swing import contract as C, validator
from tradingagents.swing.quant import builder, gates
from tradingagents.swing.quant.kr_signals import CROSSCHECK_OUT_OF_BAND
from tradingagents.swing.store import SwingStore

JM_TITLE = "삼성전자(주) 정리매매 개시"
JM_N3 = (("2026-09-21T17:00:00", JM_TITLE),)
JM_N5 = (("2026-09-23T17:00:00", JM_TITLE),)
STALE_BASIC = {"localTradedAt": "2026-09-23T20:00:00+09:00"}
PU, AOH, TS = C.PRICE_UNVERIFIED, C.ALERT_OR_HALT, C.TIME_STOP
LM, CA = C.LANDMINE, C.CORP_ACTION
EXIT_EXEC = (C.MANAGE_EXEC_NEXT_OPEN, 100)
NO_EXEC = (None, None)


def _b_list(title: str):
    """A DART B list with one ``title`` filed 2026-09-21 (after the 2026-09-18 fill)."""
    listing = DartList(status="OK", filings=tuple(parse_list(dart_list_payload(
        [("20260921", title, "")]))), detail="", pages_fetched=1)
    return lambda ticker, as_of: listing


# name -> (night, fetcher kwargs, precheck (verified, codes, forced_by, forced_hits, warnings),
#          payload (action, reason_codes, forced_by, warnings, degraded, execution, sell %),
#          plan id, claims_key); every night's D bar is O=H=L=C=40,000 with volume 1,000,000
MATRIX = {
    "jm-complete": (N3, {"notices": JM_N3}, (False, [PU], AOH, [AOH], []),
                    ("EXIT", [PU, AOH], AOH, [], True, *EXIT_EXEC),
                    KR_MANAGE_BAND_HALT_EXIT_PLAN_ID, True),
    "jm-partial": (N3, {"notices": JM_N3, "complete": False},
                   (False, [PU], AOH, [AOH], [C.NOTICES_UNVERIFIED]),
                   ("EXIT", [PU, AOH], AOH, [C.NOTICES_UNVERIFIED], True, *EXIT_EXEC),
                   KR_MANAGE_BAND_HALT_PARTIAL_EXIT_PLAN_ID, True),
    "time-stop": (N5, {}, (False, [PU], TS, [TS], []),
                  ("EXIT", [PU, TS], TS, [], True, *EXIT_EXEC),
                  KR_MANAGE_BAND_TIME_STOP_EXIT_PLAN_ID, True),
    "jm-time-stop": (N5, {"notices": JM_N5}, (False, [PU], AOH, [AOH, TS], []),
                     ("EXIT", [PU, AOH, TS], AOH, [], True, *EXIT_EXEC),
                     KR_MANAGE_BAND_HALT_TIME_STOP_EXIT_PLAN_ID, True),
    "landmine": (N3, {"dart_disclosures": _b_list("유상증자결정")}, (False, [PU], LM, [LM], []),
                 ("EXIT", [PU, LM], LM, [], True, *EXIT_EXEC),
                 KR_MANAGE_BAND_LANDMINE_EXIT_PLAN_ID, True),
    "corp-action": (N3, {"dart_disclosures": _b_list("주식분할결정")},
                    (False, [PU], CA, [CA], []), ("EXIT", [PU, CA], CA, [], True, *EXIT_EXEC),
                    KR_MANAGE_BAND_CORP_ACTION_EXIT_PLAN_ID, True),
    "band-stale": (N3, {"basic": STALE_BASIC}, (False, [C.DATA_STALE, PU], None, [], []),
                   ("REVIEW", [C.DATA_STALE, PU], None, [], True, *NO_EXEC),
                   KR_MANAGE_BAND_STALE_REVIEW_PLAN_ID, False),
    "band-stale-jm": (N3, {"basic": STALE_BASIC, "notices": JM_N3},
                      (False, [C.DATA_STALE, PU], None, [], []),
                      ("REVIEW", [C.DATA_STALE, PU], None, [], True, *NO_EXEC),
                      KR_MANAGE_BAND_STALE_REVIEW_PLAN_ID, False),
    "band-only": (N3, {}, (False, [PU], None, [], []),
                  ("REVIEW", [PU], None, [], True, *NO_EXEC),
                  KR_MANAGE_BAND_REVIEW_PLAN_ID, False),
}


def _fetchers(night: str, x: float = 40000, **kwargs):
    return bogus_bar_fetchers(night, all_four(x), volume=1_000_000, **kwargs)


def _precheck(night: str, fetchers) -> dict:
    q = manage_snapshot(night, fetchers=fetchers)
    return gates.manage_precheck(q, kr_position_state(night)).to_state()


def _manage_records(store: SwingStore) -> list[dict]:
    return [r for r in store.iter_records()
            if r.get("type") == "plan" and r["key"]["mode"] == C.MODE_MANAGE]


@pytest.mark.parametrize("name", list(MATRIX))
def test_band_only_night_matrix(tmp_path, monkeypatch, name):
    night, kwargs, precheck, payload, plan_id, claims = MATRIX[name]
    fetchers = _fetchers(night, **kwargs)
    pre = _precheck(night, fetchers)
    assert (pre["verified"], pre["codes"], pre["forced_by"], pre["forced_hits"],
            pre["warnings"]) == precheck
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, night, fetchers=fetchers).payload
    assert (p["action"], p["reason_codes"], p["forced_by"], p["warnings"], p["degraded"],
            p["execution"], p["sell_pct_of_remaining"]) == payload
    assert p["plan_id"] == plan_id
    assert [r["claims_key"] for r in _manage_records(ops_store(tmp_path))] == [claims]


@pytest.mark.parametrize("detail", ["BASE_MISMATCH", "RECENT_OFF_TICK"])
def test_a_band_failure_beside_a_failed_cross_check_is_a_review(detail):
    """C-3's "the cross-check and the tick history pass": a night whose band failure comes
    with a failed cross-check or an off-tick recent bar (its crosscheck detail is not
    OUT_OF_BAND) is the verification-first REVIEW, even with the 정리매매 notice."""
    q = manage_snapshot(N3, fetchers=_fetchers(N3, notices=JM_N3))
    assert (q.kr.in_band, q.kr.crosscheck_detail) == (False, CROSSCHECK_OUT_OF_BAND)
    q2 = dataclasses.replace(q, kr=dataclasses.replace(q.kr, crosscheck_detail=detail))
    pre = gates.manage_precheck(q2, kr_position_state(N3)).to_state()
    assert (pre["verified"], pre["codes"], pre["forced_by"], pre["forced_hits"]) == (
        False, [PU], None, [])
    state = {**manage_initial_state(N3), "swing_quant": q2.to_state(),
             "swing_manage_precheck": pre}
    p = validator.materialize_manage(state, generated_at=night_as_of(N3)).payload
    assert (p["action"], p["reason_codes"], p["forced_by"], p["degraded"]) == (
        "REVIEW", [PU], None, True)
    assert p["plan_id"] == KR_MANAGE_BAND_REVIEW_PLAN_ID


def test_band_only_exit_through_the_runner(tmp_path, monkeypatch, capfd):
    """The degraded band-only forced EXIT through ``runner.main``: rc 0, the three contract
    lines, the re-validated payload in the golden forced-EXIT shape, and a same-night re-run
    that replays the same lines."""
    seed_kr_entry(monkeypatch, tmp_path)
    monkeypatch.setattr(builder, "default_fetchers", lambda: _fetchers(N3, notices=JM_N3))
    env = swing_environ(tmp_path, book=manage_book_json(N3))
    argv = ["manage", "005930.KS", "swp-0002", N3.replace("-", "")]
    clock = fixed_clock(night_as_of(N3).isoformat())
    rc, lines, err = run(capfd, argv, env, clock)
    assert rc == 0, err
    assert len(lines) == 3 and lines[0] == C.DECISION_PREFIX + "EXIT"
    p = payload_of(lines)
    assert (p["plan_id"], p["reason_codes"], p["forced_by"], p["degraded"]) == (
        KR_MANAGE_BAND_HALT_EXIT_PLAN_ID, [PU, AOH], AOH, True)
    golden = json.loads((FIXTURES / "manage_exit_forced_kr.json").read_text(encoding="utf-8"))
    assert shape_mismatches(p, golden) == []
    rc2, lines2, err2 = run(capfd, argv, env, clock)
    assert (rc2, lines2) == (0, lines) and "SWING_REPLAY" in err2


def test_band_only_exit_replays_on_a_same_night_rerun(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    fetchers = _fetchers(N3, notices=JM_N3)
    first = run_kr_manage(tmp_path, N3, fetchers=fetchers)
    again = run_kr_manage(tmp_path, N3, fetchers=fetchers, run_id="b" * 32)
    assert (again.replayed, again.payload["plan_id"]) == (True, first.payload["plan_id"])
    assert first.payload["plan_id"] == KR_MANAGE_BAND_HALT_EXIT_PLAN_ID
    assert len(_manage_records(ops_store(tmp_path))) == 1


def test_band_only_dev_wraps_the_exit(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=_fetchers(N3, notices=JM_N3),
                      flags=C.RunFlags(C.LIVE_OFF, dev=True)).payload
    assert (p["action"], p["reason_codes"], p["decided_by"], p["forced_by"],
            p["shadow_action"], p["degraded"]) == (
        "REVIEW", ["DEV_MODE"], "VALIDATOR", "ALERT_OR_HALT", "EXIT", False)
    assert p["plan_id"] == KR_MANAGE_BAND_DEV_EXIT_PLAN_ID
    ops = ops_store(tmp_path)
    assert [r["plan"]["plan_id"] for r in ops.iter_records()] == [KR_ENTER_PLAN_ID]
    nonrealtime = SwingStore(ops.path.parent / "nonrealtime.jsonl")
    assert [(r["plan"]["action"], r["claims_key"]) for r in nonrealtime.iter_records()] == [
        ("REVIEW", False)]


@pytest.mark.parametrize("x", (52300, 52400))
def test_in_band_lower_limit_is_still_a_stop(tmp_path, monkeypatch, x):
    fetchers = _fetchers(N3, x)
    pre = _precheck(N3, fetchers)
    assert (pre["verified"], pre["codes"], pre["forced_by"], pre["forced_hits"]) == (
        True, [], "STOP_BREACHED", ["STOP_BREACHED", "INVALIDATION_CLOSE"])
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=fetchers).payload
    assert (p["action"], p["reason_codes"], p["degraded"]) == ("EXIT", ["STOP_BREACHED"], False)
    assert p["plan_id"] == KR_MANAGE_BAND_EDGE_STOP_EXIT_PLAN_ID


def _limit_down_fetchers(base: float, close: float):
    """The N3 night with 2026-09-21 (D-1) at O=H=L=C=``base`` and the 2026-09-22 bar at
    O=H=L=C=``close`` (volume 1,000,000); the trend serves the same closes, so the cross-check
    passes and only the band test can fail."""
    frame = kr_breakout_frame(with_future=True).copy()
    for day, x in (("2026-09-21", base), (N3, close)):
        frame.loc[pd.Timestamp(day), [*BAND_COLUMNS, "Adj Close"]] = float(x)
    frame.loc[pd.Timestamp(N3), "Volume"] = 1_000_000.0

    def kr_flow(ticker: str, as_of: datetime) -> list:
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(kr_trend_payload(frame, bizdate=bizdate), as_of)

    bars = bars_from({KR_TICKER: frame, KR_INDEX: kr_index_frame(with_future=True)})
    return kr_manage_fetchers(bars=bars, kr_flow=kr_flow)


@pytest.mark.parametrize(("base", "close"), [(20150, 14150), (20150, 14110), (2015, 1415),
                                             (2015, 1411)],
                         ids=("20150-lower", "20150-draft", "2015-lower", "2015-draft"))
def test_a_draft_formula_limit_down_close_is_still_a_stop(tmp_path, monkeypatch, base, close):
    """C-12: at a base whose lower limit sits in a finer tick band than the base, a close at
    either formula's lower limit (``krx_daily_limits``, or the draft ``ceil_tick(0.7 x base)``
    2-4 ticks lower) below the 70,800 stop is a verified, claimed STOP_BREACHED EXIT, not a
    band-only night (with the t-tick edge alone the draft close was ``REVIEW``)."""
    fetchers = _limit_down_fetchers(base, close)
    q = manage_snapshot(N3, fetchers=fetchers)
    assert (q.kr.in_band, q.kr.out_of_band, q.kr.price_verified) == (True, (), True)
    pre = gates.manage_precheck(q, kr_position_state(N3)).to_state()
    assert (pre["verified"], pre["codes"], pre["forced_by"], pre["forced_hits"]) == (
        True, [], "STOP_BREACHED", ["STOP_BREACHED", "INVALIDATION_CLOSE"])
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=fetchers).payload
    assert (p["action"], p["reason_codes"], p["forced_by"], p["degraded"]) == (
        "EXIT", ["STOP_BREACHED"], "STOP_BREACHED", False)
    assert p["plan_id"] == KR_MANAGE_BAND_EDGE_STOP_EXIT_PLAN_ID
    assert [r["claims_key"] for r in _manage_records(ops_store(tmp_path))] == [True]


def _precheck_lines(root: Path, night: str, fetchers) -> list[str]:
    result = run_kr_manage(root, night, fetchers=fetchers)
    path = result.report_path.parent / "4_manage" / "precheck.md"
    return path.read_text(encoding="utf-8").splitlines()


def test_precheck_md_names_the_band(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path / "n3")
    lines = _precheck_lines(tmp_path / "n3", N3, _fetchers(N3, notices=JM_N3))
    expected = [
        "Verified: no; forced: ALERT_OR_HALT",
        next(line for line in lines if line.startswith("| PRICE_UNVERIFIED |")),
        "Exit before: none (existing: none)",
        "Signal-bar price band: close outside the KRX daily limits of the previous close; no "
        "price rule was evaluated",
        "Sessions held: 3 of 5 (book: 3)",
        "Close: 40,000; stop: 70,800; target: 80,300; invalidation: 71,700",
        "Other forced conditions: none",
    ]
    positions = [lines.index(line) for line in expected]
    assert positions == sorted(positions)
    seed_kr_entry(monkeypatch, tmp_path / "n5")
    lines = _precheck_lines(tmp_path / "n5", N5, _fetchers(N5, notices=JM_N5))
    assert "Other forced conditions: TIME_STOP" in lines
    seed_kr_entry(monkeypatch, tmp_path / "true")
    lines = _precheck_lines(tmp_path / "true", N3, kr_manage_fetchers())
    assert not any(line.startswith("Signal-bar price band") for line in lines)


def test_band_only_forced_exit_that_cannot_be_built_raises():
    q = manage_snapshot(N3, fetchers=_fetchers(N3, notices=JM_N3))
    pre = gates.manage_precheck(q, kr_position_state(N3))
    state = {**manage_initial_state(N3), "swing_quant": q.to_state(),
             "swing_manage_precheck": pre.to_state()}
    assert validator.materialize_manage(state, generated_at=night_as_of(N3)).payload[
        "action"] == "EXIT"
    position = copy.deepcopy(state["swing_position"])
    position["snapshot_sha"] = "x"
    with pytest.raises(validator.ForcedExitError):
        validator.materialize_manage({**state, "swing_position": position},
                                     generated_at=night_as_of(N3))


# --- final fix wave: builder-level verification-first rows (F4) and C-14 pins (F5) -----------


def _night_fetchers(night: str, edits: dict[str, dict[str, float]], **kwargs):
    """``_fetchers(night)`` (D bar O=H=L=C=40,000, out of band) whose Yahoo frame also carries
    ``edits`` ({day: {column: value}}) on earlier sessions; the Naver trend still comes from the
    TRUE frame, so an edited close is a real ``BASE_MISMATCH`` and an off-tick price a real
    ``RECENT_OFF_TICK`` built by the builder (no ``dataclasses.replace``)."""
    frame = kr_breakout_frame(with_future=True).copy()
    for column, value in all_four(40000).items():
        frame.loc[pd.Timestamp(night), column] = float(value)
    frame.loc[pd.Timestamp(night), "Adj Close"] = 40000.0
    frame.loc[pd.Timestamp(night), "Volume"] = 1_000_000.0
    for day, prices in edits.items():
        for column, value in prices.items():
            frame.loc[pd.Timestamp(day), column] = float(value)
            if column == "Close":
                frame.loc[pd.Timestamp(day), "Adj Close"] = float(value)
    bars = bars_from({KR_TICKER: frame, KR_INDEX: kr_index_frame(with_future=True)})
    return _fetchers(night, bars=bars, **kwargs)


# name -> (night, earlier-session edits, fetcher kwargs, crosscheck_detail prefix, the
#          non-price forced rule the band-only path would fire)
UNVERIFIED_BESIDE_BAND = {
    "base-mismatch-jm": (N3, {"2026-09-15": {"Close": 72000}}, {"notices": JM_N3},
                         "BASE_MISMATCH 2026-09-16", AOH),
    "base-mismatch-time-stop": (N5, {"2026-09-21": {"Close": 74000}}, {},
                                "BASE_MISMATCH 2026-09-22", TS),
    "recent-off-tick-jm": (N3, {"2026-09-15": {"High": 72350}}, {"notices": JM_N3},
                           "RECENT_OFF_TICK", AOH),
    "recent-off-tick-time-stop": (N5, {"2026-09-15": {"High": 72350}}, {},
                                  "RECENT_OFF_TICK", TS),
}


@pytest.mark.parametrize("name", list(UNVERIFIED_BESIDE_BAND))
def test_band_failure_beside_a_built_unverified_night_is_a_review(tmp_path, monkeypatch, name):
    """F4 (final fix wave), C-3 / spec §3.14: the builder writes ``OUT_OF_BAND`` only when the
    cross-check and the tick history passed. A night whose out-of-band close comes with a real
    failed cross-check (an earlier Yahoo close the Naver trend contradicts) or a real off-tick
    recent bar keeps that detail, so it is the verification-first ``REVIEW [PRICE_UNVERIFIED]``
    with no ``forced_by``, never a band-only EXIT, even with a non-price forced rule true."""
    night, edits, kwargs, detail, rule = UNVERIFIED_BESIDE_BAND[name]
    fetchers = _night_fetchers(night, edits, **kwargs)
    q = manage_snapshot(night, fetchers=fetchers)
    assert (q.kr.in_band, q.kr.price_verified) == (False, False)
    assert q.kr.crosscheck_detail == detail
    # the forcing rule is real: with the band failure alone this night is a band-only EXIT
    band_only = gates.manage_precheck(manage_snapshot(night, fetchers=_fetchers(night, **kwargs)),
                                      kr_position_state(night)).to_state()
    assert (band_only["codes"], band_only["forced_by"]) == ([PU], rule)
    pre = gates.manage_precheck(q, kr_position_state(night)).to_state()
    assert (pre["verified"], pre["codes"], pre["forced_by"], pre["forced_hits"]) == (
        False, [PU], None, [])
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, night, fetchers=fetchers,
                      book_json=manage_book_json(night)).payload
    assert (p["action"], p["reason_codes"], p["forced_by"], p["degraded"], p["execution"],
            p["sell_pct_of_remaining"]) == ("REVIEW", [PU], None, True, None, None)
    assert [r["claims_key"] for r in _manage_records(ops_store(tmp_path))] == [False]


def _advance_i_list(ticker, as_of):
    """The I list with two provisional-earnings filings: event candidate 2026-09-29 on N3."""
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(ADVANCE_FILINGS))),
                    detail="", pages_fetched=1)


# name -> (fetcher kwargs, the book's exit_before (E0), expected action, forced_by)
BAND_ONLY_EXIT_BEFORE = {
    "review-no-e0": ({}, None, "REVIEW", None),
    "review-e0": ({}, "2026-09-30", "REVIEW", None),
    "exit-no-e0": ({"notices": JM_N3}, None, "EXIT", AOH),
    "exit-e0": ({"notices": JM_N3}, "2026-09-30", "EXIT", AOH),
}


@pytest.mark.parametrize("name", list(BAND_ONLY_EXIT_BEFORE))
def test_a_band_only_night_carries_exit_before_unchanged(tmp_path, monkeypatch, name):
    """F5 (final fix wave), C-14: a band-only night runs no ``exit_before`` update. With an
    event candidate (2026-09-29) earlier than the book's ``exit_before`` (or with none), its
    REVIEW or EXIT carries E0 unchanged in the precheck and in the payload."""
    kwargs, e0, action, forced_by = BAND_ONLY_EXIT_BEFORE[name]
    fetchers = _fetchers(N3, dart_filings=_advance_i_list, **kwargs)
    q = manage_snapshot(N3, fetchers=fetchers)
    assert q.manage["event_candidate"] == "2026-09-29"
    assert (q.kr.in_band, q.kr.crosscheck_detail) == (False, CROSSCHECK_OUT_OF_BAND)
    pre = gates.manage_precheck(q, kr_position_state(N3, exit_before=e0)).to_state()
    assert (pre["verified"], pre["codes"], pre["forced_by"]) == (False, [PU], forced_by)
    assert (pre["exit_before"], pre["warnings"]) == (e0, [])
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=fetchers,
                      book_json=manage_book_json(N3, exit_before=e0)).payload
    assert (p["action"], p["reason_codes"][0], p["forced_by"], p["degraded"]) == (
        action, PU, forced_by, True)
    assert (p["exit_before"], p["warnings"]) == (e0, [])
