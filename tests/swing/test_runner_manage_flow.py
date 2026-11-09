"""MANAGE through ``runner.main`` (spec §2.8, §3.14, §5.7, §6.2-§6.3, §8; rulings R-05 … R-11,
R-29, R-35, R-51, Review Focus 1-3): the real handoff (also over a degraded ENTER), the
entry-plan lookup codes and their order, the usage and US cases, the alarm, the store parses,
the nights of the timeline, the stale night, a forced EXIT that cannot be built, ``--dev``, the
replay and settle beside manage records."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests.swing._book_samples import book_json
from tests.swing._eval_samples import count_store_parses
from tests.swing._fake_llm import ENTER_ROLES, SENTIMENT_OK, install_fake_llm, roles_with
from tests.swing._fakes import bars_from, offline_fetchers
from tests.swing._llm_states import (
    KR_ENTER_PLAN_ID,
    KR_MANAGE_DEGRADED_HOLD_PLAN_ID,
    KR_MANAGE_DEV_HOLD_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
    KR_MANAGE_N1_HOLD_PLAN_ID,
    KR_MANAGE_N2_HOLD_PLAN_ID,
    KR_MANAGE_N4_HOLD_PLAN_ID,
    KR_MANAGE_N6_TIME_STOP_EXIT_PLAN_ID,
    KR_MANAGE_ON_DEGRADED_ENTER_PLAN_ID,
    KR_MANAGE_STALE_PLAN_ID,
    KR_MANAGE_TIME_STOP_EXIT_PLAN_ID,
    KR_SENTIMENT_DOUBLE_CALL_PLAN_ID,
)
from tests.swing._manage_runs import ops_store, seed_kr_entry
from tests.swing._manage_samples import (
    N3,
    fresh_kr_quote,
    kr_position,
    manage_book_json,
    night_as_of,
    stock_lagging_frames,
    us_book_json,
)
from tests.swing._runner_helpers import (
    fixed_clock,
    input_error_codes,
    payload_of,
    run,
    swing_environ,
)
from tests.swing.test_quant_only_graph import _seed_other_tickers
from tradingagents.swing import contract as C, runner, validator
from tradingagents.swing.quant import builder
from tradingagents.swing.store import SwingStore


def _fetch(monkeypatch, *, basic: dict | None = None, drop_basic: tuple[str, ...] = ()) -> None:
    """The P1 nights (KR and US) with the run night's own Naver basic (ruling R-65)."""
    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers(
        kr_quote=fresh_kr_quote(basic, drop_basic)))


def _manage(capfd, root: Path, night: str = N3, *, book: str | None = None, argv=None,
            env_extra: dict | None = None):
    argv = argv or ["manage", "005930.KS", "swp-0002", night]
    env = swing_environ(root, book=manage_book_json(night) if book is None else book,
                        **(env_extra or {}))
    return run(capfd, argv, env, fixed_clock(night_as_of(night).isoformat()))


def _lines(path: Path) -> list[str]:
    return [row for row in path.read_text(encoding="utf-8").split("\n") if row.strip()]


def _files(root: Path) -> list[tuple[str, str]]:
    return sorted(
        (p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
        for p in root.rglob("*")
        if p.is_file()
    )


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    _fetch(monkeypatch)


def test_the_entry_to_manage_handoff_through_runner_main(tmp_path, capfd, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    env = swing_environ(tmp_path, book=book_json(), live=C.LIVE_ENTRY)
    rc, lines, err = run(capfd, ["entry", "005930.KS", "20260917"], env,
                         fixed_clock("2026-09-17T23:00:00+09:00"))
    assert rc == 0 and payload_of(lines)["plan_id"] == KR_ENTER_PLAN_ID, err
    rc, lines, err = _manage(capfd, tmp_path)
    assert rc == 0, err
    assert (lines[0], payload_of(lines)["plan_id"]) == ("SWING_DECISION: HOLD",
                                                        KR_MANAGE_HOLD_PLAN_ID)


def _tamper(root: Path, edit) -> None:
    store = ops_store(root).path
    record = json.loads(_lines(store)[0])
    edit(record)
    store.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")


@pytest.mark.parametrize("case,code", [
    ("other_ticker", "ENTRY_PLAN_NOT_FOUND"),
    ("quant_only_variant", "ENTRY_PLAN_NOT_EXECUTABLE"),
    ("not_an_enter", "ENTRY_PLAN_NOT_EXECUTABLE"),
    ("broken_plan", "ENTRY_PLAN_NOT_EXECUTABLE"),
    ("variant_and_bad_fill", "ENTRY_PLAN_NOT_EXECUTABLE"),
    ("fill_on_the_signal_day", "BOOK_INVALID"),
    ("fill_after_stale_after", "BOOK_INVALID"),
])
def test_entry_plan_lookup_codes(tmp_path, capfd, monkeypatch, case, code):
    seed_kr_entry(monkeypatch, tmp_path)
    argv, book = None, None
    if case == "other_ticker":
        argv = ["manage", "000660.KS", "swp-0002", N3]
        book = manage_book_json(positions=[kr_position(ticker="000660.KS")])
    elif case == "quant_only_variant":
        _tamper(tmp_path, lambda r: r["key"].update(variant="quant_only"))
    elif case == "not_an_enter":
        _tamper(tmp_path, lambda r: r["plan"].update(action="NO_TRADE"))
    elif case == "broken_plan":
        _tamper(tmp_path, lambda r: r["plan"]["stop"].update(price=70700))
    elif case == "variant_and_bad_fill":  # R-08: the plan check comes before the fill check
        _tamper(tmp_path, lambda r: r["key"].update(variant="quant_only"))
        book = manage_book_json(fill_date="2026-09-17")
    elif case == "fill_on_the_signal_day":
        book = manage_book_json(fill_date="2026-09-17")
    else:
        book = manage_book_json(fill_date="2026-09-22", sessions_held=1)
    before = _files(tmp_path)
    rc, lines, err = _manage(capfd, tmp_path, argv=argv, book=book)
    assert (rc, lines) == (3, []) and input_error_codes(err) == [code], err
    assert _files(tmp_path) == before
    if case == "fill_on_the_signal_day":
        assert err.splitlines()[-1] == (
            "SWING_INPUT_ERROR: BOOK_INVALID positions[swp-0002].fill_date 2026-09-17 is not "
            "after its entry plan's signal session 2026-09-17")
    if case == "fill_after_stale_after":  # R-07: A13 drops an ENTER past its stale_after
        assert err.splitlines()[-1] == (
            "SWING_INPUT_ERROR: BOOK_INVALID positions[swp-0002].fill_date 2026-09-22 is after "
            "its entry plan's stale_after 2026-09-21")


def test_a_fill_on_the_stale_after_date_manages(tmp_path, capfd, monkeypatch):
    """Ruling R-07's upper bound is inclusive (final review F4): ``fill_date <=
    date(stale_after)``. The 2026-09-17 ENTER's stale_after is 2026-09-21 23:59:59 KST, so a fill
    on Monday 2026-09-21 (the first session after a closed Friday) manages: on the N3 night it
    has held two sessions and HOLDs. Break: an exclusive bound -- rc 3 BOOK_INVALID, and TA
    never manages a position filled after a holiday."""
    record = seed_kr_entry(monkeypatch, tmp_path)
    assert record["plan"]["stale_after"] == "2026-09-21T23:59:59+09:00"
    rc, lines, err = _manage(capfd, tmp_path,
                             book=manage_book_json(fill_date="2026-09-21", sessions_held=2))
    assert (rc, lines[:1]) == (0, ["SWING_DECISION: HOLD"]), err
    p = payload_of(lines)
    assert (p["decided_by"], p["reason_codes"], p["degraded"]) == ("MANAGE_RULES",
                                                                   ["NO_CHANGE"], False)


def test_the_book_is_checked_before_the_entry_plan(tmp_path, capfd):
    """Ruling R-08: every book code (also under --dev, where manage still needs its book)
    comes before the store lookup; an empty store is only NOT_FOUND after them."""
    for book, flags, code in (("", [], "BOOK_MISSING"), ("", ["--dev"], "BOOK_MISSING"),
                              (manage_book_json(as_of="2026-09-22T22:00:00+09:00"), [],
                               "BOOK_STALE")):
        rc, lines, err = _manage(capfd, tmp_path, book=book,
                                 argv=["manage", "005930.KS", "swp-0002", N3, *flags])
        assert (rc, lines, input_error_codes(err)) == (3, [], [code]), flags
    off_tick = manage_book_json(current_stop=70850)
    rc, _, err = _manage(capfd, tmp_path, book=off_tick)
    assert (rc, input_error_codes(err)) == (3, ["BOOK_INVALID"])
    rc, _, err = _manage(capfd, tmp_path, argv=["manage", "005930.KS", "swp-9999", N3])
    assert (rc, input_error_codes(err)) == (3, ["POSITION_NOT_FOUND"])
    rc, _, err = _manage(capfd, tmp_path)
    assert (rc, input_error_codes(err)) == (3, ["ENTRY_PLAN_NOT_FOUND"])


def test_a_stop_ticks_cannot_quantize_is_book_invalid(tmp_path, capfd, monkeypatch):
    """Final review M4: a current_stop of 1e21 sits on the KRX grid but ``ticks.D`` cannot
    quantize it, so the Manage Pre-Check would raise. ``book.manage_stop_price`` refuses it in
    ``runner.prepare``: rc 3 BOOK_INVALID before the firewall, nothing written. Break: check the
    grid only -- rc 1 with a ValueError traceback from the Pre-Check."""
    seed_kr_entry(monkeypatch, tmp_path)
    before = _files(tmp_path)
    rc, lines, err = _manage(capfd, tmp_path, book=manage_book_json(current_stop=1e21))
    assert (rc, lines, input_error_codes(err)) == (3, [], ["BOOK_INVALID"]), err
    assert err.splitlines()[-1] == (
        "SWING_INPUT_ERROR: BOOK_INVALID positions[swp-0002].current_stop is not a valid KR price")
    assert _files(tmp_path) == before


def test_the_nights_of_the_timeline(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    walk = []
    for night in ("2026-09-18", "2026-09-21", N3, "2026-09-23", "2026-09-24", "2026-09-25"):
        rc, lines, err = _manage(capfd, tmp_path, night)
        assert rc == 0, err
        p = payload_of(lines)
        walk.append((night, p["action"], p["reason_codes"], p["plan_id"]))
    assert walk == [
        ("2026-09-18", "HOLD", ["NO_CHANGE"], KR_MANAGE_N1_HOLD_PLAN_ID),
        ("2026-09-21", "HOLD", ["NO_CHANGE"], KR_MANAGE_N2_HOLD_PLAN_ID),
        (N3, "HOLD", ["NO_CHANGE"], KR_MANAGE_HOLD_PLAN_ID),
        ("2026-09-23", "HOLD", ["NO_CHANGE"], KR_MANAGE_N4_HOLD_PLAN_ID),
        ("2026-09-24", "EXIT", ["TIME_STOP"], KR_MANAGE_TIME_STOP_EXIT_PLAN_ID),
        ("2026-09-25", "EXIT", ["TIME_STOP"], KR_MANAGE_N6_TIME_STOP_EXIT_PLAN_ID),
    ]


def test_the_stale_night_is_a_review(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    _fetch(monkeypatch, basic={"localTradedAt": "2026-09-28T20:00:00+09:00"})
    rc, lines, err = _manage(capfd, tmp_path, "2026-09-28",
                             book=manage_book_json("2026-09-28", current_stop=80600))
    assert rc == 0, err
    p = payload_of(lines)
    assert (p["action"], p["reason_codes"], p["plan_id"]) == (
        "REVIEW", ["DATA_STALE", "SESSIONS_MISMATCH"], KR_MANAGE_STALE_PLAN_ID)


def test_a_halt_or_lag_night_after_a_claimed_night_answers_already_decided(tmp_path, capfd,
                                                                           monkeypatch):
    """Final review F2 (spec §2.8 step 9.1, §3.2 ``signal_date``, §6.2 / m9; ruling R-37): the
    manage key is the stock's last confirmed session. On the N3 night the stock has no
    2026-09-22 bar (a halt, or Yahoo lagging) while the index and the Naver basic are current,
    so the key is the 2026-09-21 session that the previous night already claimed: the run
    answers REVIEW [ALREADY_DECIDED] by RUNNER, not degraded, every source NOT_USED, with
    ``signal_date`` before the night -- not the DATA_STALE review an unclaimed key gives. The
    stock bars did not advance; INTEGRATION §1c says alpha-pulse alerts on this answer. Break:
    run the workflow when the stored trade date differs -- the night reviews DATA_STALE."""
    seed_kr_entry(monkeypatch, tmp_path)
    rc, lines, err = _manage(capfd, tmp_path, "2026-09-21")
    assert (rc, payload_of(lines)["plan_id"]) == (0, KR_MANAGE_N2_HOLD_PLAN_ID), err
    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers(
        kr_quote=fresh_kr_quote(), bars=bars_from(stock_lagging_frames())))
    rc, lines, err = _manage(capfd, tmp_path, N3)
    assert (rc, lines[:1]) == (0, ["SWING_DECISION: REVIEW"]), err
    p = payload_of(lines)
    assert (p["decided_by"], p["reason_codes"], p["warnings"], p["degraded"]) == (
        "RUNNER", ["ALREADY_DECIDED"], [], False)
    assert (p["signal_date"], p["trade_date"]) == ("2026-09-21", N3)
    assert set(p["sources"].values()) == {"NOT_USED"}
    replay = json.loads([r for r in err.splitlines() if r.startswith(C.REPLAY_PREFIX)][0][
        len(C.REPLAY_PREFIX):])
    assert (replay["plan_id"], replay["same_trade_date"]) == (KR_MANAGE_N2_HOLD_PLAN_ID, False)
    # the same data without the claimed previous night is the data REVIEW
    other = tmp_path / "unclaimed"
    seed_kr_entry(monkeypatch, other)
    rc, lines, err = _manage(capfd, other, N3)
    p = payload_of(lines)
    assert (rc, p["decided_by"], p["reason_codes"], p["degraded"]) == (
        0, "MANAGE_RULES", ["DATA_STALE", "SESSIONS_MISMATCH"], True), err


def test_a_forced_exit_that_cannot_be_built_is_rc1_and_writes_nothing(tmp_path, capfd,
                                                                      monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    before = _files(tmp_path)

    def broken(*args, **kwargs):
        raise ValueError("cannot build")

    monkeypatch.setattr(validator, "build_manage_plan", broken)
    rc, lines, err = _manage(capfd, tmp_path, book=manage_book_json(current_stop=77200))
    assert (rc, lines) == (1, []) and "ForcedExitError" in err
    assert _files(tmp_path) == before


def test_dev_reads_the_operational_store_only(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    ops = ops_store(tmp_path).path
    Path(f"{ops}.lock").unlink()
    before = ops.read_bytes()
    rc, lines, err = _manage(capfd, tmp_path, argv=["manage", "005930.KS", "swp-0002", N3,
                                                    "--dev"])
    assert rc == 0 and payload_of(lines)["plan_id"] == KR_MANAGE_DEV_HOLD_PLAN_ID, err
    assert ops.read_bytes() == before and not Path(f"{ops}.lock").exists()
    records = [json.loads(r) for r in _lines(ops.parent / "nonrealtime.jsonl")]
    assert [r["claims_key"] for r in records] == [False]


def test_a_degraded_hold_claims_nothing_and_reruns(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    _fetch(monkeypatch, drop_basic=("tradeStopType",))
    for _ in range(2):
        rc, lines, err = _manage(capfd, tmp_path)
        assert rc == 0 and "SWING_REPLAY" not in err, err
        assert payload_of(lines)["plan_id"] == KR_MANAGE_DEGRADED_HOLD_PLAN_ID
    assert [json.loads(r)["claims_key"] for r in _lines(ops_store(tmp_path).path)[1:]] == [
        False, False]


def test_a_same_night_rerun_replays_through_the_runner(tmp_path, capfd, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    rc, first, _ = _manage(capfd, tmp_path)
    rc2, again, err = _manage(capfd, tmp_path)
    assert (rc, rc2) == (0, 0) and again[:2] == first[:2]
    assert "SWING_REPLAY: " in err
    stats = json.loads([r for r in err.splitlines() if r.startswith(C.STATS_PREFIX)][0][
        len(C.STATS_PREFIX):])
    assert stats["replayed"] is True and stats["llm"] == {"requests": 0, "misses": []}
    assert len(_lines(ops_store(tmp_path).path)) == 2
    assert copy.deepcopy(payload_of(again)) == payload_of(first)


@pytest.mark.parametrize("flag", ["--historical", "--quant-only"])
def test_manage_takes_no_entry_only_flags(tmp_path, capfd, flag):
    """spec §2.8: --historical and --quant-only exist for entry only; manage rejects them."""
    rc, lines, err = _manage(capfd, tmp_path, argv=["manage", "005930.KS", "swp-0002", N3, flag])
    assert (rc, lines) == (2, [])
    assert f"unrecognized arguments: {flag}" in err


def test_the_manage_alarm_is_600_seconds(tmp_path, capfd, monkeypatch):
    """spec §8 / RULES.run_timeout_s["manage"]: the SIGALRM a manage run arms (and clears)."""
    seed_kr_entry(monkeypatch, tmp_path)
    alarms: list[int] = []
    monkeypatch.setattr(runner.signal, "alarm", lambda seconds: alarms.append(seconds) or 0)
    rc, _, err = _manage(capfd, tmp_path)
    assert rc == 0 and alarms == [600, 0], err


@pytest.mark.parametrize("dev", [False, True])
def test_a_manage_run_parses_each_store_once(tmp_path, capfd, monkeypatch, dev):
    """Ruling R-05 (F7): the runner's lookup view is the run's only parse of the operational
    store (51 lines); --dev adds one parse of nonrealtime.jsonl (5 lines). Break: a second
    view in run_manage, or a track-record re-read, parses the 51 lines twice."""
    seed_kr_entry(monkeypatch, tmp_path)
    _seed_other_tickers(ops_store(tmp_path), range(1, 51), outcomes=0)
    if dev:
        _seed_other_tickers(SwingStore(ops_store(tmp_path).path.parent / "nonrealtime.jsonl"),
                            range(51, 56), outcomes=0)
    parsed = count_store_parses(monkeypatch)
    argv = ["manage", "005930.KS", "swp-0002", N3, *(["--dev"] if dev else [])]
    rc, lines, err = _manage(capfd, tmp_path, argv=argv)
    assert rc == 0, err
    assert payload_of(lines)["plan_id"] == (KR_MANAGE_DEV_HOLD_PLAN_ID if dev
                                            else KR_MANAGE_HOLD_PLAN_ID)
    assert parsed.records == (56 if dev else 51)


def test_a_us_manage_needs_a_us_enter(tmp_path, capfd, monkeypatch):
    """Ruling R-09: before P4 no US ENTER exists -- an empty store is NOT_FOUND and the US
    shadow a real run stores is NOT_EXECUTABLE (an entry-mode NO_TRADE)."""
    clock = fixed_clock("2026-09-17T23:00:00+09:00")
    argv = ["manage", "ACME", "swp-0003", "20260917"]
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path, book=us_book_json()), clock)
    assert (rc, lines, input_error_codes(err)) == (3, [], ["ENTRY_PLAN_NOT_FOUND"])
    install_fake_llm(monkeypatch, ENTER_ROLES)
    rc, lines, err = run(capfd, ["entry", "ACME", "20260917"],
                         swing_environ(tmp_path, book=book_json()), clock)
    shadow = payload_of(lines)
    assert (rc, shadow["action"], shadow["reason_codes"][:2]) == (
        0, "NO_TRADE", ["ENTRY_DISABLED", "MARKET_SHADOW_ONLY"])
    book = us_book_json(entry_plan_id=shadow["plan_id"])
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path, book=book), clock)
    assert (rc, lines, input_error_codes(err)) == (3, [], ["ENTRY_PLAN_NOT_EXECUTABLE"])


def test_a_degraded_enter_grounds_a_manage_run(tmp_path, capfd, monkeypatch):
    """Ruling R-06 / A3: alpha-pulse executes a degraded ENTER, so its position must manage
    (never rc 3) -- here the reduced ENTER of a sentiment reply with two schema calls."""
    double = roles_with({C.ROLE_SENTIMENT: {"structured": {"tool_calls": [SENTIMENT_OK,
                                                                         SENTIMENT_OK]},
                                            "text": "Plain prose."}})
    record = seed_kr_entry(monkeypatch, tmp_path, roles=double,
                           plan_id=KR_SENTIMENT_DOUBLE_CALL_PLAN_ID)
    assert (record["plan"]["degraded"], record["claims_key"]) == (True, True)
    book = manage_book_json(positions=[kr_position(entry_plan_id=KR_SENTIMENT_DOUBLE_CALL_PLAN_ID)])
    rc, lines, err = _manage(capfd, tmp_path, book=book)
    assert rc == 0 and lines[0] == "SWING_DECISION: HOLD", err
    p = payload_of(lines)
    assert (p["entry_plan_id"], p["decided_by"], p["plan_id"]) == (
        KR_SENTIMENT_DOUBLE_CALL_PLAN_ID, "MANAGE_RULES", KR_MANAGE_ON_DEGRADED_ENTER_PLAN_ID)


def test_settle_is_unchanged_by_manage_records(tmp_path, capfd, monkeypatch):
    """Ruling R-35/R-41 (spec §6.3): settle scores the ENTER alone -- the same summary with or
    without a claimed HOLD and a claimed EXIT beside it."""
    summaries = {}
    for name in ("plain", "managed"):
        root = tmp_path / name
        seed_kr_entry(monkeypatch, root)
        if name == "managed":
            assert _manage(capfd, root)[0] == 0
            assert _manage(capfd, root, "2026-09-23",
                           book=manage_book_json("2026-09-23", current_stop=80000))[0] == 0
        rc, lines, err = run(capfd, ["settle", "20260925"], swing_environ(root, book=""),
                             fixed_clock("2026-09-25T23:00:00+09:00"))
        assert rc == 0, err
        summaries[name] = {k: payload_of(lines)[k]
                           for k in ("settled", "still_pending", "voided", "errors")}
    assert summaries["managed"] == summaries["plain"] == {
        "settled": 1, "still_pending": 0, "voided": 0, "errors": 0}

