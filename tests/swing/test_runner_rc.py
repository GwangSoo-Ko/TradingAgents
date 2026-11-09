"""Runner: every rc path and code, dates, book rules and the contract outputs (§2.8, §5.7, §10).

Since P2 standard entry runs the LLM workflow: every test here serves the in-memory data of both
P1 nights (``offline_fetchers``) and the no_setup, then a CIO NO_TRADE script (``_fake_llm``'s
``NO_SETUP_PASS_ROLES``), so nothing reaches the network or a real model. Since P3 a manage
request needs its stored ENTER (rc 3 without one); the runs over a seeded ENTER are in
``test_runner_manage.py``.
"""

from __future__ import annotations

import copy
import json
import signal
import sys
import time
from pathlib import Path

import pytest

from tests.swing._book_samples import EXAMPLE_BOOK, book_json
from tests.swing._fake_llm import ENTER_ROLES, NO_SETUP_PASS_ROLES, install_fake_llm
from tests.swing._fakes import kr_breakout_fetchers, offline_fetchers
from tests.swing._llm_states import (
    GOLDEN_NOW,
    KR_PM_PASS_PLAN_ID,
    MARKET_REF,
    US_MANAGE_HOLD_PLAN_ID,
)
from tests.swing._manage_runs import seed_us_enter
from tests.swing._manage_samples import us_book_json
from tests.swing._runner_helpers import (
    fixed_clock,
    input_error_codes,
    payload_of,
    run,
    swing_environ,
)
from tradingagents.swing import contract as C, graph as swing_graph, runner
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import builder
from tradingagents.swing.store import SwingStore, operational_store_path

FIXTURES = Path(__file__).resolve().parents[1] / "swing_contract" / "fixtures"
ENTRY = ["entry", "005930.KS", "20260917"]
MANAGE = ["manage", "247540.KQ", "swp-0001", "20260917"]


def _fixture(stem: str) -> dict:
    return json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))


def _without(payload: dict, *keys: str) -> dict:
    return {k: v for k, v in payload.items() if k not in keys}


def _store_lines(tmp_path: Path, name: str = "swing_store.jsonl") -> list[dict]:
    path = tmp_path / "results" / "swing" / "store" / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def _book_with_stop(stop: float, *, ticker: str = "247540.KQ") -> str:
    position = copy.deepcopy(EXAMPLE_BOOK["positions"][0])
    position.update({"current_stop": stop, "ticker": ticker})
    return book_json(positions=[position])


@pytest.fixture(autouse=True)
def _offline_standard_entry(monkeypatch):
    """P2: standard entry runs the LLM workflow -- serve the in-memory data of both P1 nights and
    the no_setup, then a CIO NO_TRADE script ``NO_SETUP_PASS_ROLES`` (never the network, never a
    real model)."""
    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers())
    return install_fake_llm(monkeypatch, NO_SETUP_PASS_ROLES)


def test_entry_three_lines(tmp_path, capfd):
    rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0, err
    assert [line.split(": ", 1)[0] + ": " for line in lines] == [
        C.DECISION_PREFIX, C.PLAN_PREFIX, C.REPORT_PREFIX]
    assert lines[0] == "SWING_DECISION: NO_TRADE"
    payload = payload_of(lines)
    assert payload["action"] == "NO_TRADE" and payload["reason_codes"] == ["PM_REGIME"]
    assert payload["decided_by"] == "PM" and payload["degraded"] is False
    assert payload["plan_id"] == KR_PM_PASS_PLAN_ID
    assert payload["trade_date"] == "2026-09-17" and payload["signal_date"] == "2026-09-17"
    assert payload["stale_after"] == "2026-09-21T23:59:59+09:00"
    assert payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)
    assert payload["market_ref"] == MARKET_REF and payload["entry"] is None
    report = Path(lines[2][len(C.REPORT_PREFIX):])
    assert report.is_absolute() and report.is_file()
    assert report.is_relative_to((tmp_path / "results" / "swing" / "reports").resolve())
    records = _store_lines(tmp_path)
    assert len(records) == 1 and records[0]["claims_key"] is True
    assert records[0]["eval_source"] == C.EVAL_COUNTERFACTUAL
    assert records[0]["plan"] == payload and records[0]["report_path"] == str(report)
    assert records[0]["key"] == {"ticker": "005930.KS", "signal_date": "2026-09-17",
                                 "mode": "entry", "variant": "standard", "position_id": None}


def test_entry_matches_the_in_process_graph_except_run_id(tmp_path, capfd):
    rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path / "runner", book=book_json()),
                         fixed_clock())
    assert rc == 0, err
    payload = payload_of(lines)
    flags = C.RunFlags("off")
    root = tmp_path / "direct"
    environ = {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}
    ops = SwingStore(operational_store_path(root / "results" / "swing"))
    graph = SwingTradingGraph(build_swing_config(environ, flags), store=ops, ops_store=ops,
                              clock=fixed_clock(), fetchers=offline_fetchers())
    direct = graph.run_entry(
        "005930.KS", "2026-09-17", as_of=GOLDEN_NOW,
        book=parse_book(book_json(), required=True, now=GOLDEN_NOW), flags=flags,
        run_id="0" * 32,
    ).payload
    assert _without(payload, "run_id") == _without(direct, "run_id")
    assert payload["plan_id"] == KR_PM_PASS_PLAN_ID
    assert payload["code_version"] == C.CODE_VERSION
    assert C.RUN_ID_RE.match(payload["run_id"]) and payload["run_id"] != direct["run_id"]


def test_manage_without_its_entry_plan_is_rc3(tmp_path, capfd):
    rc, lines, err = run(capfd, MANAGE, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert (rc, lines) == (3, [])
    assert err.splitlines()[-1] == ("SWING_INPUT_ERROR: ENTRY_PLAN_NOT_FOUND no entry plan "
                                    "sw1-3f2a0c9d11e4b7a2 for 247540.KQ in the operational store")
    assert _files(tmp_path) == []


def test_settle_skeleton_one_line(tmp_path, capfd):
    env = swing_environ(tmp_path)
    rc, lines, _ = run(capfd, ["settle"], env, fixed_clock())
    assert rc == 0 and len(lines) == 1 and lines[0].startswith(C.SETTLE_PREFIX)
    payload = payload_of(lines)
    assert {k: payload[k] for k in ("settled", "still_pending", "voided", "errors")} == {
        "settled": 0, "still_pending": 0, "voided": 0, "errors": 0}
    assert payload["as_of"] == "2026-09-17T23:00:00+09:00"
    assert _without(payload, "run_id", "code_version") == _without(_fixture("settle_zero"),
                                                                   "run_id", "code_version")
    rc, lines, _ = run(capfd, ["settle", "20260901"], env, fixed_clock())
    assert rc == 0 and payload_of(lines)["as_of"] == "2026-09-01T21:30:00+09:00"
    assert not (tmp_path / "results" / "swing" / "reports").exists()


def test_date_forms_give_the_same_plan(tmp_path, capfd):
    plans = []
    for day in ("20260917", "2026-09-17"):  # own roots: a PM NO_TRADE plan claims its key
        env = swing_environ(tmp_path / day, book=book_json())
        rc, lines, _ = run(capfd, ["entry", "005930.KS", day], env, fixed_clock())
        assert rc == 0
        plans.append(payload_of(lines))
    assert plans[0]["plan_id"] == plans[1]["plan_id"]
    assert plans[0]["trade_date"] == plans[1]["trade_date"] == "2026-09-17"
    assert plans[0]["run_id"] != plans[1]["run_id"]


def _rc3_cases():
    stale = book_json(as_of="2026-09-17T22:00:00+09:00")
    return [
        ("TICKER_INVALID", ["entry", "../x", "20260917"], {}, True),
        ("ASSET_UNSUPPORTED", ["entry", "7203.T", "20260917"], {}, True),
        ("ASSET_UNSUPPORTED", ["entry", "005930", "20260917"], {}, True),
        ("ASSET_UNSUPPORTED", ["entry", "0015G0.KS", "20260917"], {}, True),
        ("ASSET_UNSUPPORTED", ["entry", "005930.ks", "20260917"], {}, True),
        ("DATE_INVALID", ["entry", "005930.KS", "2026-13-01"], {}, True),
        ("DATE_INVALID", ["entry", "005930.KS", "20260918"], {}, True),
        ("DATE_OUT_OF_REALTIME_RANGE", ["entry", "005930.KS", "20260915"], {}, True),
        ("BOOK_MISSING", ENTRY, {C.ENV_SWING_BOOK: ""}, True),
        ("BOOK_INVALID", ENTRY, {C.ENV_SWING_BOOK: '{"cash": 1}'}, True),
        ("BOOK_STALE", ENTRY, {C.ENV_SWING_BOOK: stale}, True),
        ("POSITION_NOT_FOUND", ["manage", "247540.KQ", "swp-9999", "20260917"], {}, True),
        ("POSITION_NOT_FOUND", ["manage", "005930.KS", "swp-0001", "20260917"], {}, True),
        ("LIVE_LEVEL_INVALID", ENTRY, {C.ENV_SWING_LIVE: "on"}, True),
        ("TEST_CLOCK_FORBIDDEN", ENTRY, {C.ENV_SWING_LIVE: "entry", C.ENV_SWING_TEST_MODE: "1",
                                         C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00+09:00"}, True),
        ("SWING_ROOT_UNSET", ENTRY, {C.ENV_RESULTS_DIR: ""}, True),
        ("CACHE_ROOT_UNSET", ENTRY, {C.ENV_CACHE_DIR: ""}, True),
        ("PATH_COLLISION", ENTRY, {C.ENV_SWING_RESULTS_DIR: "{results}"}, True),
        ("CONFIG_INVALID", ENTRY, {C.ENV_LLM_MAX_RETRIES: "abc"}, True),
        ("CONFIG_INVALID", ENTRY, {C.ENV_SWING_TEST_MODE: "1",
                                   C.ENV_SWING_TEST_NOW: "2026-09-17T23:00:00"}, False),
    ]


@pytest.mark.parametrize("code,argv,edits,with_clock", _rc3_cases(),
                         ids=[f"{c[0]}-{i}" for i, c in enumerate(_rc3_cases())])
def test_rc3_codes(tmp_path, capfd, code, argv, edits, with_clock):
    env = swing_environ(tmp_path, book=book_json())
    env.update({k: v.replace("{results}", env[C.ENV_RESULTS_DIR]) for k, v in edits.items()})
    rc, lines, err = run(capfd, argv, env, fixed_clock() if with_clock else None)
    assert rc == 3 and lines == []
    assert input_error_codes(err) == [code], err
    assert err.splitlines()[-1].startswith(f"SWING_INPUT_ERROR: {code}")
    assert _files(tmp_path) == []


def test_platform_unsupported(tmp_path, capfd, monkeypatch):
    monkeypatch.delattr(signal, "SIGALRM")
    rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 3 and lines == [] and input_error_codes(err) == ["PLATFORM_UNSUPPORTED"]


def test_platform_is_checked_before_argv(capfd, monkeypatch):
    monkeypatch.setattr(runner, "_platform_supported", lambda: False)
    rc, lines, err = run(capfd, ["bogus"], {}, None)
    assert rc == 3 and lines == [] and input_error_codes(err) == ["PLATFORM_UNSUPPORTED"]


@pytest.mark.parametrize("argv", [[], ["bogus"], ["entry"], ["entry", "-h"],
                                  ["entry", "005930.KS", "--trace", "5"], ["-h"],
                                  ["manage", "247540.KQ"], ["settle", "--quant-only"]])
def test_usage_errors_are_rc2_with_empty_stdout(tmp_path, capfd, argv):
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 2 and lines == []
    assert "usage:" in err
    if "-h" in argv:
        assert "--help" in err


@pytest.mark.parametrize("clock_iso,ok", [("2026-09-17T14:00:00+09:00", False),
                                          ("2026-09-17T21:30:00+09:00", True),
                                          ("2026-09-17T23:00:00+09:00", True)])
@pytest.mark.parametrize("argv", [["entry", "005930.KS", "20260917", "--historical"],
                                  ["settle", "2026-09-17"]])
def test_historical_as_of_bound(tmp_path, capfd, argv, clock_iso, ok):
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path), fixed_clock(clock_iso))
    if ok:
        assert rc == 0 and payload_of(lines)
        if argv[0] == "settle":
            assert payload_of(lines)["as_of"] == "2026-09-17T21:30:00+09:00"
    else:
        assert rc == 3 and lines == [] and input_error_codes(err) == ["DATE_INVALID"]
        assert _files(tmp_path / "results" / "swing") == []


def test_historical_entry_without_date_uses_today_at_2130(tmp_path, capfd):
    env = swing_environ(tmp_path)
    rc, _, err = run(capfd, ["entry", "005930.KS", "--historical"], env,
                     fixed_clock("2026-09-17T14:00:00+09:00"))
    assert rc == 3 and input_error_codes(err) == ["DATE_INVALID"]
    rc, lines, _ = run(capfd, ["entry", "005930.KS", "--historical"], env, fixed_clock())
    assert rc == 0 and payload_of(lines)["trade_date"] == "2026-09-17"


def test_us_session_in_progress(tmp_path, capfd):
    env = swing_environ(tmp_path)
    clock = fixed_clock("2026-09-18T03:00:00+09:00")
    rc, lines, err = run(capfd, ["entry", "ACME", "20260918", "--historical"], env, clock)
    assert rc == 3 and lines == [] and input_error_codes(err) == ["DATE_INVALID"]
    rc, lines, _ = run(capfd, ["entry", "ACME", "20260917", "--historical"], env, clock)
    assert rc == 0
    payload = payload_of(lines)
    assert payload["market"] == "US" and payload["currency"] == "USD"
    assert payload["signal_date"] == "2026-09-16"
    assert payload["stale_after"] == "2026-09-20T23:59:59-04:00"
    assert _store_lines(tmp_path, "nonrealtime.jsonl")[0]["key"]["signal_date"] == "2026-09-16"


@pytest.fixture
def ny_process_tz(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_realtime_today_and_yesterday(tmp_path, capfd):
    env = swing_environ(tmp_path, book=book_json())
    for day in ("20260917", "20260916"):
        rc, lines, _ = run(capfd, ["entry", "005930.KS", day], env, fixed_clock())
        assert rc == 0, day
        assert payload_of(lines)["signal_date"] == "2026-09-17"


def test_kst_today_on_the_new_york_lane(tmp_path, capfd, ny_process_tz):
    env = swing_environ(tmp_path, book=book_json(as_of="2026-09-18T00:20:00+09:00"))
    rc, lines, err = run(capfd, ["entry", "005930.KS", "20260918"], env,
                         fixed_clock("2026-09-18T00:30:00+09:00"))
    assert rc == 0, err
    payload = payload_of(lines)
    assert payload["trade_date"] == "2026-09-18" and payload["signal_date"] == "2026-09-17"


def test_missing_date_defaults_to_kst_today(tmp_path, capfd, ny_process_tz):
    env = swing_environ(tmp_path, book=book_json(as_of="2026-09-18T00:20:00+09:00"))
    rc, lines, _ = run(capfd, ["entry", "005930.KS"], env,
                       fixed_clock("2026-09-18T00:30:00+09:00"))
    assert rc == 0 and payload_of(lines)["trade_date"] == "2026-09-18"


@pytest.mark.parametrize("argv,trade_date", [
    (["entry", "005930.KS", "--historical", "20260916"], "2026-09-16"),
    (["entry", "--historical", "005930.KS", "20260916"], "2026-09-16"),
    (["settle", "--trace", "1", "2026-09-16"], None),
])
def test_flags_may_come_before_the_date(tmp_path, capfd, argv, trade_date):
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0, err
    payload = payload_of(lines)
    if trade_date is None:
        assert payload["as_of"] == "2026-09-16T21:30:00+09:00"
    else:
        assert payload["trade_date"] == trade_date


def test_empty_env_values_are_unset(tmp_path, capfd):
    env = swing_environ(tmp_path, book=book_json(), live="")
    env.update({C.ENV_SWING_TEST_MODE: "", C.ENV_SWING_TEST_NOW: "", C.ENV_LLM_MAX_RETRIES: "",
                C.ENV_SWING_RESULTS_DIR: ""})
    rc, _, _ = run(capfd, ENTRY, env, fixed_clock())
    assert rc == 0
    rc, _, err = run(capfd, ENTRY, {**env, C.ENV_SWING_BOOK: ""}, fixed_clock())
    assert rc == 3 and input_error_codes(err) == ["BOOK_MISSING"]


def test_environ_none_is_an_empty_mapping(capfd):
    rc, lines, err = run(capfd, ENTRY, None, fixed_clock())
    assert rc == 3 and lines == [] and input_error_codes(err) == ["SWING_ROOT_UNSET"]


def test_dev_entry_without_book(tmp_path, capfd):
    rc, lines, _ = run(capfd, ["entry", "005930.KS", "--dev"], swing_environ(tmp_path),
                       fixed_clock())
    assert rc == 0
    payload = payload_of(lines)
    assert (payload["action"], payload["reason_codes"]) == ("NO_TRADE", ["PM_REGIME"])
    (record,) = _store_lines(tmp_path, "nonrealtime.jsonl")
    assert record["key"]["variant"] == "standard"
    assert not (tmp_path / "results" / "swing" / "store" / "swing_store.jsonl").exists()


def test_quant_only_entry_uses_its_own_variant(tmp_path, capfd, monkeypatch):
    # P1: --quant-only runs the real graph, so serve the in-memory fakes (never the network).
    monkeypatch.setattr(builder, "default_fetchers", lambda: kr_breakout_fetchers())
    rc, _, _ = run(capfd, ["entry", "005930.KS", "20260917", "--quant-only"],
                   swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0
    (record,) = _store_lines(tmp_path)
    assert record["key"]["variant"] == "quant_only"


def test_historical_entry_without_book(tmp_path, capfd):
    rc, lines, _ = run(capfd, ["entry", "005930.KS", "20260916", "--historical"],
                       swing_environ(tmp_path), fixed_clock())
    assert rc == 0
    assert payload_of(lines)["signal_date"] == "2026-09-16"
    assert _store_lines(tmp_path, "nonrealtime.jsonl")[0]["plan"]["trade_date"] == "2026-09-16"


def test_long_term_holding_comes_from_the_book(tmp_path, capfd):
    rc, lines, _ = run(capfd, ["entry", "000660.KS", "20260917"],
                       swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0 and payload_of(lines)["long_term_holding"] is True


@pytest.mark.parametrize("stop,ticker,argv", [
    (112100.5, "247540.KQ", MANAGE),
    (112150, "247540.KQ", MANAGE),
    (99.505, "ACME", ["manage", "ACME", "swp-0001", "20260917"]),
])
def test_manage_rejects_off_tick_or_fractional_stop(tmp_path, capfd, stop, ticker, argv):
    env = swing_environ(tmp_path, book=_book_with_stop(stop, ticker=ticker))
    rc, lines, err = run(capfd, argv, env, fixed_clock())
    assert rc == 3 and lines == [] and input_error_codes(err) == ["BOOK_INVALID"]
    assert _files(tmp_path) == []


@pytest.mark.parametrize("field,value", [
    ("exit_before", "1789776000"), ("fill_date", "1789776000"), ("exit_before", "0"),
])
def test_manage_refuses_numeric_string_dates(tmp_path, capfd, field, value):
    # strict JSON would read "1789776000" as 2026-09-19 and echo it as exit_before (F1)
    book = copy.deepcopy(EXAMPLE_BOOK)
    book["positions"][0][field] = value
    env = swing_environ(tmp_path, book=json.dumps(book))
    rc, lines, err = run(capfd, MANAGE, env, fixed_clock())
    assert rc == 3 and lines == [] and input_error_codes(err) == ["BOOK_INVALID"]
    assert _files(tmp_path) == []


def test_manage_accepts_a_two_decimal_us_stop(tmp_path, capfd):
    seed_us_enter(tmp_path)  # the synthetic US ENTER (ruling R-09)
    env = swing_environ(tmp_path, book=us_book_json())
    rc, lines, err = run(capfd, ["manage", "ACME", "swp-0003", "20260917"], env, fixed_clock())
    assert rc == 0, err
    payload = payload_of(lines)
    assert payload["previous_stop_price"] == 99.5 and payload["currency"] == "USD"
    assert payload["stale_after"] == "2026-09-17T09:30:00-04:00"
    assert payload["plan_id"] == US_MANAGE_HOLD_PLAN_ID


def test_alarm_is_cancelled_and_handler_restored(tmp_path, capfd):
    def sentinel(signum, frame):
        raise AssertionError("the swing alarm fired after main returned")

    old = signal.signal(signal.SIGALRM, sentinel)
    try:
        for argv in (ENTRY, ["settle"], ["entry", "../x"]):
            run(capfd, argv, swing_environ(tmp_path, book=book_json()), fixed_clock())
            assert signal.alarm(0) == 0
            assert signal.getsignal(signal.SIGALRM) is sentinel
    finally:
        signal.signal(signal.SIGALRM, old)


def test_stats_line_on_stderr(tmp_path, capfd):
    rc, _, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0
    (stats_line,) = [line for line in err.splitlines() if line.startswith(C.STATS_PREFIX)]
    stats = json.loads(stats_line[len(C.STATS_PREFIX):])
    assert stats["mode"] == "entry" and stats["outcome"] == "NO_TRADE"
    assert stats["llm"]["requests"] == 8 and stats["llm"]["misses"] == []
    assert stats["llm"]["by_role"] == dict.fromkeys(ENTER_ROLES, 1)
    assert stats["replayed"] is False


def test_unexpected_failure_is_rc1_with_empty_stdout(tmp_path, capfd, monkeypatch):
    def boom(ctx):
        print("partial work")
        raise RuntimeError("boom")

    with monkeypatch.context() as m:
        m.setattr(runner, "execute", boom)
        rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()),
                             fixed_clock())
    assert rc == 1 and lines == []
    assert "RuntimeError: boom" in err and "partial work" in err

    # The report and the store record are required steps (§2.8 9.4/9.5, §8 row 기록): a failed
    # write is rc 1 with empty stdout, never a swallowed error; a failed report stores nothing.
    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    # ENTRY writes its report and its record through the graph (P2); the manage legs run over a
    # seeded ENTER in test_runner_manage.py.
    for target, name in ((swing_graph, "write_swing_report_tree"),
                         (runner.store.SwingStore, "append_plan")):
        root = tmp_path / f"entry-{name}"
        with monkeypatch.context() as m:
            m.setattr(target, name, disk_full)
            rc, lines, err = run(capfd, ENTRY, swing_environ(root, book=book_json()),
                                 fixed_clock())
        assert (rc, lines) == (1, []), (name, err)
        assert "OSError" in err and "No space left on device" in err, name
        if name != "append_plan":
            stored = [p for p in _files(root / "results") if p.suffix == ".jsonl"
                      and p.read_text(encoding="utf-8").strip()]
            assert stored == [], stored


def test_guard_violation_is_rc1_with_empty_stdout(tmp_path, capfd, monkeypatch):
    real_execute = runner.execute

    def relative_report(ctx):
        outcome = real_execute(ctx)
        return runner.RunOutcome(mode=outcome.mode, payload=outcome.payload,
                                 report_path=Path("relative/complete_report.md"))

    monkeypatch.setattr(runner, "execute", relative_report)
    rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 1 and lines == [] and "output guard" in err


# --- P0 final review F3-F5: hostile input is rc 3, details are escaped, BaseException is rc 1 ---

_DEPTH = max(10_000, 2 * sys.getrecursionlimit())
_US_MANAGE = ["manage", "ACME", "swp-0001", "20260917"]


def _hostile_cases():
    return [
        ("BOOK_INVALID", ENTRY, {C.ENV_SWING_BOOK: "[" * _DEPTH + "]" * _DEPTH}),
        ("BOOK_INVALID", MANAGE, {C.ENV_SWING_BOOK: _book_with_stop(1e300)}),
        ("BOOK_INVALID", _US_MANAGE, {C.ENV_SWING_BOOK: _book_with_stop(1e300, ticker="ACME")}),
        ("BOOK_INVALID", _US_MANAGE, {C.ENV_SWING_BOOK: _book_with_stop(1e20, ticker="ACME")}),
        ("CONFIG_INVALID", ENTRY, {C.ENV_LLM_MAX_RETRIES: "9" * 4301}),
        ("DATE_INVALID", ["entry", "005930.KS", "00010103", "--historical"], {}),
        ("DATE_INVALID", ["entry", "005930.KS", "00010101", "--historical"], {}),
        ("DATE_INVALID", ["entry", "005930.KS", "19000103", "--historical"], {}),
        ("DATE_INVALID", ["entry", "005930.KS", "1989-12-29", "--historical"], {}),
        ("DATE_INVALID", ["entry", "005930.KS", "19891231"], {}),
        ("DATE_INVALID", ["entry", "ACME", "00010103", "--historical"], {}),
        ("DATE_INVALID", ["manage", "247540.KQ", "swp-0001", "00010103", "--dev"], {}),
        ("DATE_INVALID", ["settle", "00010103"], {}),
        ("DATE_INVALID", ["settle", "19891231"], {}),
    ]


@pytest.mark.parametrize("code,argv,edits", _hostile_cases(),
                         ids=[f"{c[0]}-{i}" for i, c in enumerate(_hostile_cases())])
def test_hostile_inputs_are_rc3_not_a_crash(tmp_path, capfd, code, argv, edits):
    env = swing_environ(tmp_path, book=book_json())
    env.update(edits)
    rc, lines, err = run(capfd, argv, env, fixed_clock())
    assert rc == 3 and lines == []
    assert input_error_codes(err) == [code], err[-2000:]
    assert err.splitlines()[-1].startswith(f"SWING_INPUT_ERROR: {code}")
    assert "Traceback" not in err
    assert _files(tmp_path) == []


def test_date_lower_bound_detail_and_boundary(tmp_path, capfd):
    env = swing_environ(tmp_path)
    rc, _, err = run(capfd, ["entry", "005930.KS", "19891231", "--historical"], env,
                     fixed_clock())
    assert rc == 3
    assert err.splitlines()[-1] == "SWING_INPUT_ERROR: DATE_INVALID 1989-12-31 is before 1990-01-01"
    for argv in (["entry", "005930.KS", "19900101", "--historical"], ["settle", "1990-01-01"]):
        rc, lines, err = run(capfd, argv, env, fixed_clock())
        assert rc == 0, err
        assert payload_of(lines)


@pytest.mark.parametrize("code,argv,edits", [
    ("POSITION_NOT_FOUND", ["manage", "247540.KQ", "swp-0001\nSWING_DECISION: ENTER",
                            "20260917"], {}),
    ("POSITION_NOT_FOUND", ["manage", "005930.KS", "swp-0001", "20260917"], {}),
    ("TICKER_INVALID", ["entry", "A/B\nSWING_DECISION: ENTER", "20260917"], {}),
    ("DATE_INVALID", ["entry", "005930.KS", "2026\nSWING_DECISION: ENTER"], {}),
    ("LIVE_LEVEL_INVALID", ENTRY, {C.ENV_SWING_LIVE: "on\nSWING_DECISION: ENTER"}),
    ("BOOK_INVALID", ENTRY, {C.ENV_SWING_BOOK: json.dumps(
        {**json.loads(book_json()), "x\nSWING_DECISION: ENTER": 1})}),
])
def test_input_error_detail_cannot_inject_a_line(tmp_path, capfd, code, argv, edits):
    env = swing_environ(tmp_path, book=book_json())
    env.update(edits)
    rc, lines, err = run(capfd, argv, env, fixed_clock())
    assert rc == 3 and lines == []
    err_lines = err.splitlines()
    assert [ln for ln in err_lines if ln.startswith(C.INPUT_ERROR_PREFIX)] == err_lines
    assert len(err_lines) == 1 and err_lines[0].startswith(f"SWING_INPUT_ERROR: {code}")
    assert not any(ln.startswith(C.DECISION_PREFIX) for ln in err_lines)


def test_path_collision_detail_cannot_inject_a_line(tmp_path, capfd):
    evil = str(tmp_path / "x\nSWING_DECISION: ENTER")
    env = swing_environ(tmp_path, book=book_json())
    env.update({C.ENV_SWING_RESULTS_DIR: evil, C.ENV_RESULTS_DIR: evil})
    rc, lines, err = run(capfd, ENTRY, env, fixed_clock())
    assert rc == 3 and lines == []
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert err_lines[0].startswith("SWING_INPUT_ERROR: PATH_COLLISION")
    assert not any(ln.startswith(C.DECISION_PREFIX) for ln in err_lines)


@pytest.mark.parametrize("exc", [SystemExit(0), SystemExit(5), SystemExit("bye"),
                                 GeneratorExit()], ids=repr)
@pytest.mark.parametrize("target", ["execute", "emit", "prepare"])
def test_base_exception_is_rc1_with_empty_stdout(tmp_path, capfd, monkeypatch, exc, target):
    def raiser(*args, **kwargs):
        if target != "prepare":  # prepare runs before the stdout firewall (§2.8 step 8)
            print("partial work")
        raise exc

    monkeypatch.setattr(runner, target, raiser)
    rc, lines, err = run(capfd, ENTRY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 1 and lines == []
    assert type(exc).__name__ in err and "Traceback" in err
    assert C.INPUT_ERROR_PREFIX not in err


def test_keyboard_interrupt_still_propagates(tmp_path, capfd, monkeypatch):
    def interrupted(ctx):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "execute", interrupted)
    with pytest.raises(KeyboardInterrupt):
        runner.main(ENTRY, environ=swing_environ(tmp_path, book=book_json()),
                    clock=fixed_clock())
    assert capfd.readouterr().out == ""
