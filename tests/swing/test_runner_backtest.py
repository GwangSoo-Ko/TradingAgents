"""The ``swing_main.py backtest`` command (spec §6.6; rulings R-32 … R-34, R-46, R-62, R-66, R-74,
R-78): argv, the rc 3 order, the one ``SWING_BACKTEST_JSON:`` stdout line, the stats line, the
expected stops and the timeout handler.

Every run is ``runner.main`` in process with ``builder.backtest_sources`` serving
``StubSources(offline_fetchers())`` (never the network) and the fixed clock ``BT_CLOCK``.
"""

from __future__ import annotations

import fcntl
import json
import signal
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.alphapulse_contract import contract_reader
from tests.swing._backtest_samples import BT_CLOCK, BT_RUN_ID, StubSources
from tests.swing._book_samples import book_json
from tests.swing._fake_llm import install_fake_llm, roles_with
from tests.swing._fakes import offline_fetchers
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS
from tests.swing._runner_helpers import fixed_clock, input_error_codes, run, swing_environ
from tradingagents.swing import contract as C, output, runner, schemas
from tradingagents.swing.backtest import (
    BacktestRequest,
    CellRef,
    backtest_id_for,
    read_cells,
    run_dir_for,
)
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import builder
from tradingagents.swing.store import SwingStore

KR = "005930.KS"
KR_A = ["backtest", KR, "--start", "2026-09-14", "--end", "2026-09-18"]
KR_A_REQUEST = BacktestRequest((KR,), date(2026, 9, 14), date(2026, 9, 18))
KR_A_DAYS = ("2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17")
PREFIX = "SWING_BACKTEST_JSON: "
ZERO_SKIPS = {"ALREADY_IN_SWING": 0, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}


@pytest.fixture(autouse=True)
def _offline_sources(monkeypatch):
    """The runner asks ``builder.backtest_sources()`` per run: serve the in-memory fakes."""
    monkeypatch.setattr(builder, "backtest_sources", lambda: StubSources(offline_fetchers()))


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _payload(lines: list[str]) -> dict:
    (line,) = lines
    assert line.startswith(PREFIX), line
    value = json.loads(line[len(PREFIX):], parse_constant=_refuse_constant)
    assert isinstance(value, dict)
    return value


def _swing_root(tmp_path: Path) -> Path:
    return (tmp_path / "results" / "swing").resolve()


def _stats(err: str) -> list[dict]:
    return [json.loads(line[len(C.STATS_PREFIX):]) for line in err.splitlines()
            if line.startswith(C.STATS_PREFIX)]


def _plan_ids(run_dir: Path) -> list[str]:
    return [r["plan"]["plan_id"] for r in SwingStore(run_dir / "store.jsonl").iter_records()
            if r["type"] == "plan"]


def _written(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")} if root.exists() else set()


def test_backtest_prints_one_guarded_line(tmp_path, capfd):
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert rc == 0, err
    payload = _payload(lines)
    model = schemas.SwingBacktestSummary.model_validate(payload)
    assert C.canonical_json(model.model_dump(mode="json")) == C.canonical_json(payload)
    backtest_id = backtest_id_for(KR_A_REQUEST)
    run_dir = run_dir_for(_swing_root(tmp_path), backtest_id)
    assert C.RUN_ID_RE.fullmatch(payload["run_id"])
    assert {k: v for k, v in payload.items() if k != "run_id"} == {
        "schema_version": 1, "pipeline": "swing", "mode": "backtest",
        "backtest_id": backtest_id, "tickers": [KR], "start": "2026-09-14", "end": "2026-09-18",
        "llm": False,
        "cells": {"quant_only": {"plans": 4, "ALREADY_IN_SWING": 1,
                                 "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}},
        "summary_path": str(run_dir / "summary.json"), "as_of": "2026-09-28T09:00:00+09:00",
        "code_version": C.CODE_VERSION, "rules_hash": "0dca08ac3a8a",
    }
    assert Path(payload["summary_path"]).is_absolute()
    assert Path(payload["summary_path"]).is_file()
    (stats,) = _stats(err)
    assert stats["mode"] == "backtest" and '"mode":"backtest"' in err
    assert {k: v for k, v in stats.items() if k != "wall_s"} == {
        "mode": "backtest", "backtest_id": backtest_id, "run_id": payload["run_id"],
        "cells_run": 4, "cells_skipped": {**ZERO_SKIPS, "ALREADY_IN_SWING": 1},
        "cells_complete_before": 0, "llm": {"requests": 0, "misses": 0}, "requests": {},
    }
    assert isinstance(stats["wall_s"], float)
    text = "\n".join(lines) + "\n"
    assert contract_reader.read_stdout(text) == (None, None)
    assert contract_reader.read_trade_plan(text) is None
    swing_root = _swing_root(tmp_path)
    assert not (swing_root / "store").exists() and not (swing_root / "reports").exists()


def test_backtest_dates_accept_both_forms(tmp_path, capfd):
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert rc == 0, err
    first = _payload(lines)
    argv = ["backtest", KR, "--start", "20260914", "--end", "20260918"]
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert rc == 0, err
    second = _payload(lines)
    assert first["run_id"] != second["run_id"]
    assert {k: v for k, v in first.items() if k != "run_id"} == {
        k: v for k, v in second.items() if k != "run_id"}
    (stats,) = _stats(err)  # the same backtest id: every cell is complete, none runs again
    assert (stats["cells_run"], stats["cells_complete_before"]) == (0, 5)


@pytest.mark.parametrize("argv", [
    ["backtest"],
    ["backtest", KR],
    ["backtest", KR, "--start", "2026-09-14"],
    [*KR_A, "--quant-only"],
    [*KR_A, "--historical"],
    [*KR_A, "--dev"],
    [*KR_A, "20260918"],
    [*KR_A, "--trace", "3"],
])
def test_backtest_usage_errors_are_rc2(tmp_path, capfd, argv):
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (2, [])
    assert "usage:" in err
    assert _written(tmp_path) == set()


_TODAY_14H = "2026-09-28T14:00:00+09:00"


def _rc3_cases():
    """(code, tickers, start, end, environ edits, clock ISO or None, detail or None)."""
    return [
        ("TICKER_INVALID", f"{KR},", "2026-09-14", "2026-09-18", {}, BT_CLOCK,
         "tickers '005930.KS,' have an empty item"),
        ("TICKER_INVALID", f"{KR},{KR}", "2026-09-14", "2026-09-18", {}, BT_CLOCK,
         "ticker '005930.KS' is listed twice"),
        ("ASSET_UNSUPPORTED", "005930.ks", "2026-09-14", "2026-09-18", {}, BT_CLOCK,
         "'005930.ks' matches neither the KR nor the US ticker rule"),
        ("TICKER_INVALID", "../x", "2026-09-14", "2026-09-18", {}, BT_CLOCK,
         "'../x' is not safe in a path"),
        # each item in argv order, before the environment
        ("ASSET_UNSUPPORTED", f"ACME,005930.ks,{KR},", "2026-09-14", "2026-09-18",
         {C.ENV_SWING_LIVE: "maybe"}, BT_CLOCK, None),
        ("LIVE_LEVEL_INVALID", KR, "2026-09-14", "2026-09-18",
         {C.ENV_SWING_LIVE: "maybe", C.ENV_RESULTS_DIR: ""}, BT_CLOCK, None),
        ("TEST_CLOCK_FORBIDDEN", KR, "2026-09-14", "2026-09-18",
         {C.ENV_SWING_LIVE: "entry", C.ENV_SWING_TEST_MODE: "1", C.ENV_SWING_TEST_NOW: BT_CLOCK},
         None, None),
        ("SWING_ROOT_UNSET", KR, "2026-13-01", "2026-09-18",
         {C.ENV_RESULTS_DIR: "", C.ENV_CACHE_DIR: ""}, BT_CLOCK, None),
        ("CACHE_ROOT_UNSET", KR, "2026-13-01", "2026-09-18", {C.ENV_CACHE_DIR: ""}, BT_CLOCK,
         None),
        ("PATH_COLLISION", KR, "2026-13-01", "2026-09-18",
         {C.ENV_SWING_RESULTS_DIR: "{results}"}, BT_CLOCK, None),
        ("CONFIG_INVALID", KR, "2026-13-01", "2026-09-18", {C.ENV_LLM_MAX_RETRIES: "abc"},
         BT_CLOCK, None),
        # build_swing_config reads the retry count before validate_swing_config checks paths
        ("CONFIG_INVALID", KR, "2026-13-01", "2026-09-18",
         {C.ENV_SWING_RESULTS_DIR: "{results}", C.ENV_LLM_MAX_RETRIES: "abc"}, BT_CLOCK, None),
        ("DATE_INVALID", KR, "2026-13-01", "2026-09-18", {}, BT_CLOCK,
         "'2026-13-01' is not YYYYMMDD or YYYY-MM-DD"),
        ("DATE_INVALID", KR, "1989-12-29", "2026-09-18", {}, BT_CLOCK,
         "1989-12-29 is before 1990-01-01"),
        ("DATE_INVALID", KR, "2026-09-18", "2026-09-14", {}, BT_CLOCK,
         "--start 2026-09-18 is after --end 2026-09-14"),
        ("DATE_INVALID", KR, "2026-09-14", "2026-09-29", {}, BT_CLOCK,
         "2026-09-29 is after today 2026-09-28 (Asia/Seoul)"),
        ("DATE_INVALID", KR, "2026-09-14", "2026-09-28", {}, _TODAY_14H,
         "historical as_of 2026-09-28T21:30:00+09:00 is after the clock "
         "2026-09-28T14:00:00+09:00"),
    ]


@pytest.mark.parametrize("code,tickers,start,end,edits,clock_iso,detail", _rc3_cases(),
                         ids=[f"{c[0]}-{i}" for i, c in enumerate(_rc3_cases())])
def test_backtest_rc3_codes_in_order(tmp_path, capfd, code, tickers, start, end, edits,
                                     clock_iso, detail):
    env = swing_environ(tmp_path)
    env.update({k: v.replace("{results}", env[C.ENV_RESULTS_DIR]) for k, v in edits.items()})
    argv = ["backtest", tickers, "--start", start, "--end", end]
    rc, lines, err = run(capfd, argv, env, fixed_clock(clock_iso) if clock_iso else None)
    assert (rc, lines) == (3, [])
    assert input_error_codes(err) == [code], err
    if detail is not None:
        assert err.splitlines()[-1] == f"SWING_INPUT_ERROR: {code} {detail}"
    assert _written(tmp_path) <= {"cache", "cache/swing", "cache/swing/yfinance"}


def test_backtest_ignores_the_env_book_and_live_level(tmp_path, capfd):
    env = swing_environ(tmp_path, book=book_json(), live="entry")
    rc, lines, err = run(capfd, KR_A, env, fixed_clock(BT_CLOCK))
    assert rc == 0, err
    payload = _payload(lines)
    assert payload["llm"] is False
    run_dir = run_dir_for(_swing_root(tmp_path), backtest_id_for(KR_A_REQUEST))
    assert _plan_ids(run_dir) == [KR_BT_QUANT_PLAN_IDS[d] for d in KR_A_DAYS]


def test_a_print_inside_a_cell_goes_to_stderr(tmp_path, capfd, monkeypatch):
    real = SwingTradingGraph.run_entry

    def noisy(self, *args, **kwargs):
        print("noise")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(SwingTradingGraph, "run_entry", noisy)
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert rc == 0, err
    assert len(lines) == 1 and lines[0].startswith(PREFIX)
    assert "noise\n" in err


def test_a_held_lock_and_a_breaker_are_rc1_without_a_traceback(tmp_path, capfd, monkeypatch):
    locked = tmp_path / "locked"
    backtest_id = backtest_id_for(KR_A_REQUEST)
    run_dir = run_dir_for(_swing_root(locked), backtest_id)
    run_dir.mkdir(parents=True)
    with open(run_dir / ".lock", "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, lines, err = run(capfd, KR_A, swing_environ(locked), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert f"[swing error] backtest: run {backtest_id} is in progress (lock held)\n" in err
    assert "Traceback" not in err and not (run_dir / "store.jsonl").exists()

    install_fake_llm(monkeypatch, roles_with({C.ROLE_SETUP: {"structured": "raise"}}))
    argv = ["backtest", KR, "--start", "2026-09-14", "--end", "2026-09-17", "--llm"]
    rc, lines, err = run(capfd, argv, swing_environ(tmp_path / "breaker"), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert "[swing error] backtest: LLM_ERROR circuit open after 3 cells\n" in err
    assert "Traceback" not in err

    def boom(self, *args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(SwingTradingGraph, "run_entry", boom)
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path / "boom"), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert "Traceback" in err and "RuntimeError: boom" in err
    assert "[swing error] backtest: 005930.KS 2026-09-14 RuntimeError\n" in err


def test_a_foreign_ledger_line_and_an_edited_manifest_through_the_runner(tmp_path, capfd):
    """Final review M4, M5: a well-formed ledger line of an unknown variant is named and ignored
    (it made the stdout model raise: rc 1 with a ValidationError); an edited manifest is rc 1
    with its one line and no traceback (it made summary.json describe another run)."""
    environ = swing_environ(tmp_path)
    rc, lines, err = run(capfd, KR_A, environ, fixed_clock(BT_CLOCK))
    assert rc == 0, err
    expected_cells = _payload(lines)["cells"]
    backtest_id = backtest_id_for(KR_A_REQUEST)
    run_dir = run_dir_for(_swing_root(tmp_path), backtest_id)
    (old,) = read_cells(run_dir / "cells.jsonl")
    with open(run_dir / "cells.jsonl", "a", encoding="utf-8") as fh:
        fh.write(C.canonical_json({**old, "variant": "zzz"}) + "\n")
    rc, lines, err = run(capfd, KR_A, environ, fixed_clock(BT_CLOCK))
    assert rc == 0, err
    assert _payload(lines)["cells"] == expected_cells
    assert (f"[swing error] backtest: cells.jsonl: 1 lines not of run {backtest_id} ignored "
            "(lines 3)\n") in err
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["cells"] == expected_cells

    manifest = run_dir / "manifest.json"
    body = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(json.dumps({**body, "tickers": ["TSLA"], "llm": True}), encoding="utf-8")
    before = (run_dir / "summary.json").read_bytes()
    rc, lines, err = run(capfd, KR_A, environ, fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert err == (f"[swing error] backtest: run {backtest_id} has a manifest.json that is not "
                   "its identity (edited or unreadable); delete it to start afresh\n")
    assert (run_dir / "summary.json").read_bytes() == before


def test_a_guard_violation_is_rc1_with_an_empty_stdout(tmp_path, capfd, monkeypatch):
    """Ruling R-33: a backtest line the output guard refuses ends the run at rc 1 with nothing
    on stdout and the guard's stderr line."""

    def refuse(lines, *, mode):
        raise output.GuardViolation(f"refused {mode}")

    monkeypatch.setattr(output, "guard_lines", refuse)
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert "swing: output guard refused the contract lines: refused backtest\n" in err
    assert "Traceback" not in err and C.STATS_PREFIX not in err


def test_the_timeout_handler_writes_its_marker_and_a_ledger_line(tmp_path, capfd, monkeypatch):
    ctx = runner.prepare_backtest(runner.parse_argv(KR_A), swing_environ(tmp_path),
                                  fixed_clock(BT_CLOCK))
    assert ctx.backtest_id == backtest_id_for(KR_A_REQUEST)
    assert ctx.run_dir == run_dir_for(_swing_root(tmp_path), ctx.backtest_id)
    assert not ctx.run_dir.exists()  # prepare writes nothing but <cache>/swing/yfinance
    ctx.run_dir.mkdir(parents=True)
    cells = ctx.run_dir / "cells.jsonl"
    cells.write_text("", encoding="utf-8")

    def fake_exit(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(runner.os, "_exit", fake_exit)
    alarm = runner._BacktestAlarm(ctx)
    alarm.arm(C.MODE_ENTRY, CellRef(date(2026, 9, 14), KR, "quant_only"))
    signal.alarm(0)
    capfd.readouterr()
    with pytest.raises(SystemExit) as exc:
        alarm.on_timeout()
    assert exc.value.code == 1
    assert capfd.readouterr().err == "SWING_TIMEOUT backtest exceeded 1200s\n"
    assert read_cells(cells) == [{
        "type": "cell", "v": 1, "backtest_id": ctx.backtest_id, "run_id": ctx.run_id,
        "date": "2026-09-14", "ticker": KR, "variant": "quant_only", "status": "CELL_TIMEOUT",
        "detail": "exceeded 1200s", "at": BT_CLOCK,
    }]

    alarm.arm(C.MODE_SETTLE, None)
    signal.alarm(0)
    with pytest.raises(SystemExit) as exc:
        alarm.on_timeout()
    assert exc.value.code == 1
    assert capfd.readouterr().err == "SWING_TIMEOUT backtest exceeded 900s\n"
    assert len(read_cells(cells)) == 1  # no cell armed: no ledger line


def test_a_timeout_during_the_dart_retry_names_dart(tmp_path, capfd, monkeypatch):
    """M2 (final fix wave): the timeout line names the DART retry when the sources report it as
    their phase (``BacktestSources.phase``); otherwise the line is unchanged."""
    ctx = runner.prepare_backtest(runner.parse_argv(KR_A), swing_environ(tmp_path),
                                  fixed_clock(BT_CLOCK))

    def fake_exit(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(runner.os, "_exit", fake_exit)
    for phase, expected in ((builder.DART_RETRY_PHASE,
                             "SWING_TIMEOUT backtest exceeded 900s (DART retry)\n"),
                            (None, "SWING_TIMEOUT backtest exceeded 900s\n")):
        alarm = runner._BacktestAlarm(ctx, phase=lambda phase=phase: phase)
        alarm.arm(C.MODE_SETTLE, None)
        signal.alarm(0)
        capfd.readouterr()
        with pytest.raises(SystemExit):
            alarm.on_timeout()
        assert capfd.readouterr().err == expected


class _DartSources(StubSources):
    """``StubSources`` whose first ``retry_failed`` reports a transport stop (``stop``) or
    fires the settle alarm while it retries (``alarm``)."""

    def __init__(self, fetchers, mode: str) -> None:
        super().__init__(fetchers)
        self.mode, self._phase = mode, None

    def phase(self):
        return self._phase

    def retry_failed(self):
        self.retries += 1
        if self.retries > 1:
            return None
        if self.mode == "stop":
            return builder.DartRetryStop(ticker=KR, detail="HTTP", failed=2)
        self._phase = builder.DART_RETRY_PHASE
        try:
            signal.raise_signal(signal.SIGALRM)  # the settle alarm fires inside the retry
        finally:
            self._phase = None
        return None


def test_a_stopped_dart_retry_is_named_and_the_run_goes_on(tmp_path, capfd, monkeypatch):
    """M2: a date whose DART retry stopped at a transport failure names it on the engine's
    ``[swing error] backtest:`` line; the run goes on (rc 0, the cells fail closed)."""
    monkeypatch.setattr(builder, "backtest_sources",
                        lambda: _DartSources(offline_fetchers(), "stop"))
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert rc == 0, err
    assert ("[swing error] backtest: 005930.KS 2026-09-14 DART HTTP: retries stopped for this "
            "date (2 failed lists kept until the next date)\n") in err
    assert err.count("[swing error]") == 1 and len(lines) == 1


def test_the_runner_names_dart_when_the_retry_times_out(tmp_path, capfd, monkeypatch):
    """M2: the runner hands the sources' phase to its alarm, so a settle alarm that fires while
    the DART memos are retried writes the DART timeout line (rc 1)."""

    def fake_exit(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(runner.os, "_exit", fake_exit)
    monkeypatch.setattr(builder, "backtest_sources",
                        lambda: _DartSources(offline_fetchers(), "alarm"))
    rc, lines, err = run(capfd, KR_A, swing_environ(tmp_path), fixed_clock(BT_CLOCK))
    assert (rc, lines) == (1, [])
    assert "SWING_TIMEOUT backtest exceeded 900s (DART retry)\n" in err


def _summary(**overrides: Any) -> dict:
    payload = schemas.build_backtest_summary(
        backtest_id="bt-" + "0" * 16, run_id=BT_RUN_ID, tickers=[KR, "ACME"],
        start=date(2026, 9, 14), end=date(2026, 9, 18), llm=False,
        cells={"quant_only": {"plans": 4, "ALREADY_IN_SWING": 1, "CONTAMINATED_PRE_CUTOFF": 0,
                              "CELL_TIMEOUT": 0}},
        summary_path="/srv/results/swing/backtest/bt-0000000000000000/summary.json",
        as_of=datetime.fromisoformat(BT_CLOCK),
    ).model_dump(mode="json")
    payload.update(overrides)
    return payload


def test_the_guard_refuses_a_bad_backtest_line():
    payload = _summary()
    lines = output.format_contract_lines(C.MODE_BACKTEST, payload=payload, report_path=None)
    assert lines == [C.BACKTEST_PREFIX + C.canonical_json(payload)]
    output.guard_lines(lines, mode=C.MODE_BACKTEST)
    text = "\n".join(lines) + "\n"
    assert contract_reader.read_stdout(text) == (None, None)
    assert contract_reader.read_trade_plan(text) is None
    for bad in (lines * 2, [PREFIX + '{"a":"é"}'], [PREFIX + "[1]"], [PREFIX + "NaN"],
                [C.canonical_json(payload)], [C.SETTLE_PREFIX + C.canonical_json(payload)]):
        with pytest.raises(output.GuardViolation):
            output.guard_lines(bad, mode=C.MODE_BACKTEST)


def test_backtest_summary_model_rejects_bad_payloads():
    good = _summary()
    assert good["tickers"] == [KR, "ACME"] and good["mode"] == "backtest"
    schemas.SwingBacktestSummary.model_validate(good)
    counts = {"plans": 1, "ALREADY_IN_SWING": 0, "CONTAMINATED_PRE_CUTOFF": 0, "CELL_TIMEOUT": 0}
    for bad in (
        {"tickers": ["ACME", KR]},
        {"tickers": [KR, KR]},
        {"tickers": []},
        {"tickers": ["005930.ks"]},
        {"start": "2026-09-19"},
        {"cells": {"quant_only": {**counts, "BOGUS": 0}}},
        {"cells": {"quant_only": {k: v for k, v in counts.items() if k != "plans"}}},
        {"cells": {"quant_only": {**counts, "plans": -1}}},
        {"cells": {"bogus": counts}},
        {"summary_path": "results/swing/backtest/bt-0000000000000000/summary.json"},
        {"backtest_id": "bt-xyz"},
        {"mode": "settle"},
        {"extra": 1},
    ):
        with pytest.raises(ValidationError):
            schemas.SwingBacktestSummary.model_validate(_summary(**bad))


def test_other_modes_parse_as_before(tmp_path, capfd):
    assert vars(runner.parse_argv(["entry", KR, "20260917", "--historical"])) == {
        "ticker": KR, "date": "20260917", "quant_only": False, "historical": True, "dev": False,
        "trace": 0, "mode": "entry"}
    assert vars(runner.parse_argv(["manage", KR, "swp-0002", "20260922"])) == {
        "ticker": KR, "position_id": "swp-0002", "date": "20260922", "dev": False, "trace": 0,
        "mode": "manage"}
    assert vars(runner.parse_argv(["settle", "2026-09-17"])) == {
        "date": "2026-09-17", "trace": 0, "mode": "settle"}
    assert vars(runner.parse_argv([*KR_A, "--llm", "--trace", "1"])) == {
        "tickers": KR, "start": "2026-09-14", "end": "2026-09-18", "llm": True, "trace": 1,
        "mode": "backtest"}
    assert C.RUN_MODES == ("entry", "manage", "settle", "backtest")
    assert C.MODES == ("entry", "manage")
    rc, lines, err = run(capfd, ["backtest", "-h"], swing_environ(tmp_path), fixed_clock())
    assert (rc, lines) == (2, [])
    assert "usage: swing_main.py backtest" in err and "--start" in err and "--llm" in err
    rc, lines, err = run(capfd, ["-h"], swing_environ(tmp_path), fixed_clock())
    assert (rc, lines) == (2, []) and "{entry,manage,settle,backtest}" in err
