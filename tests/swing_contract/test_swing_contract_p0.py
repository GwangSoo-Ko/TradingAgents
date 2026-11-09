"""P0 subprocess contract: what alpha-pulse sees from the real ``swing_main.py`` (spec §5.7, §10 P0).

Each test runs ``python swing_main.py ...`` in a fresh process (``harness_swing.run_swing``)
and asserts only on rc, stdout, stderr and files. Every docstring names the break it catches.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.alphapulse_contract import contract_reader
from tests.swing._book_samples import book_json
from tests.swing._fake_llm import NO_SETUP_PASS_ROLES
from tests.swing._llm_states import KR_MANAGE_HOLD_PLAN_ID, KR_PM_PASS_PLAN_ID
from tests.swing._manage_samples import (
    KR_POSITION_PYDANTIC_SHA_N3,
    KR_POSITION_SHA_N3,
    manage_book_json,
)
from tests.swing_contract.harness_swing import (
    DECISION_LINE_RE,
    EXAMPLE_BOOK,
    FIXED_NOW,
    FIXTURES,
    MANAGE_LINE_RE,
    PLAN_LINE_RE,
    REPO_ROOT,
    REPORT_LINE_RE,
    SETTLE_LINE_RE,
    claim_kr_enter,
    manage_spec,
    run_swing,
    seed_store,
    shape_mismatches,
    store_lines,
)
from tradingagents.swing import contract as C

ENTRY = ["entry", "005930.KS", "20260917"]
# P3: manage needs its stored ENTER -- the real KR ENTER, claimed once and copied (ruling R-51)
MANAGE = ["manage", "005930.KS", "swp-0002", "20260922"]
MANAGE_NOW = "2026-09-22T23:00:00+09:00"
# P2: standard entry runs the LLM workflow -- on the fixture data with a DART key and the
# no_setup, then a CIO NO_TRADE script, in the bootstrap's library mode (`swing_llm`).
DART_KEY = "test-key-123"
QUANT_ONLY_ENTRY = ["entry", "005930.KS", "20260917", "--quant-only"]
DATA_SPEC = {"swing_data": {"dart_b_status": "013"}}
# runpy mode, the env test clock (manage builds no model), the night's own Naver basic (R-65)
MANAGE_SPEC = manage_spec("2026-09-22")
NO_SETUP_SPEC = {"swing_data": {"dart_b_status": "013"},
                 "swing_llm": {"roles": NO_SETUP_PASS_ROLES}}


def _golden(stem: str) -> dict:
    return json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))


def _without(payload: dict, *keys: str) -> dict:
    return {k: v for k, v in payload.items() if k not in keys}


def _files_under(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) if root.exists() else []


def _entry_run(tmp_path: Path, argv: list[str] = ENTRY, **kw: Any):
    """A standard entry on the hermetic LLM path (library mode): the fixture data, a DART key
    and the no_setup, then a CIO NO_TRADE script."""
    extra = {"DART_API_KEY": DART_KEY, **kw.pop("extra", {})}
    return run_swing(tmp_path, argv, swing_spec=NO_SETUP_SPEC, extra=extra, **kw)


def test_entry_prints_exactly_three_contract_lines(tmp_path):
    """Breaks if a standard entry run prints anything but the three contract lines (a stray
    print, the long-term decision line, a missing report line), if the JSON is not strict JSON,
    or if standard entry stops running the LLM workflow (the P0 REVIEW(PIPELINE_NOT_READY)
    answer, or any plan but the CIO NO_TRADE one)."""
    proc = _entry_run(tmp_path)
    assert proc.rc == 0, proc.stderr
    assert len(proc.lines) == 3 and proc.stdout.endswith("\n")
    assert DECISION_LINE_RE.match(proc.lines[0]) and proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert PLAN_LINE_RE.match(proc.lines[1])
    assert REPORT_LINE_RE.match(proc.lines[2])
    payload = proc.payload
    assert (payload["reason_codes"], payload["decided_by"], payload["degraded"]) == (
        ["PM_REGIME"], "PM", False)
    assert payload["plan_id"] == KR_PM_PASS_PLAN_ID
    assert proc.lines[1] == C.PLAN_PREFIX + C.canonical_json(payload)
    report = proc.report_path
    assert report.is_file()
    assert report.read_text(encoding="utf-8").splitlines()[0] == (
        "# Swing Trading Report: 삼성전자 (005930.KS) — entry 2026-09-17")
    assert report.is_relative_to((proc.run_dir / "results" / "swing").resolve())


def _manage_run(tmp_path: Path, run_dir: Path, **kw: Any):
    """The N3 manage of swp-0002 over the stored ENTER (claimed in ``run_dir`` first)."""
    extra = {"DART_API_KEY": DART_KEY, **kw.pop("extra", {})}
    return run_swing(tmp_path, MANAGE, run_dir=run_dir, now=MANAGE_NOW, book=manage_book_json(),
                     swing_spec=MANAGE_SPEC, extra=extra, **kw)


def test_manage_prints_exactly_three_lines_and_sha(tmp_path):
    """Breaks if manage stops answering over its stored ENTER (rc 3, or another decision than
    the N3 HOLD), prints anything but the three contract lines, or hashes the position from
    pydantic values (72500.0) instead of the raw book JSON (72500)."""
    run_dir = tmp_path / "manage"
    claim_kr_enter(tmp_path, run_dir)
    proc = _manage_run(tmp_path, run_dir)
    assert proc.rc == 0, proc.stderr
    assert len(proc.lines) == 3
    assert proc.lines[0] == "SWING_DECISION: HOLD" and MANAGE_LINE_RE.match(proc.lines[1])
    m = REPORT_LINE_RE.match(proc.lines[2])
    assert m and m["mode"] == "manage" and m["t"] == "005930.KS"
    assert proc.payload["position_snapshot_sha"] == KR_POSITION_SHA_N3
    assert proc.payload["position_snapshot_sha"] != KR_POSITION_PYDANTIC_SHA_N3
    assert proc.payload["plan_id"] == KR_MANAGE_HOLD_PLAN_ID
    assert shape_mismatches(proc.payload, _golden("manage_hold_kr")) == []


def test_settle_prints_one_line(tmp_path):
    """Breaks if settle prints a report line, more than one line, or non-zero counts in P0."""
    proc = run_swing(tmp_path, ["settle"], book=None)
    assert proc.rc == 0, proc.stderr
    assert len(proc.lines) == 1 and SETTLE_LINE_RE.match(proc.lines[0])
    payload = proc.payload
    assert [payload[k] for k in ("settled", "still_pending", "voided", "errors")] == [0, 0, 0, 0]
    assert _without(payload, "run_id", "code_version") == _without(_golden("settle_zero"),
                                                                   "run_id", "code_version")


def test_basic_and_iso_dates_agree(tmp_path):
    """Breaks if YYYYMMDD and YYYY-MM-DD produce different plans or a non-ISO trade_date
    (alpha-pulse compares trade_date after ISO normalization)."""
    basic = _entry_run(tmp_path, ["entry", "005930.KS", "20260917"])
    iso = _entry_run(tmp_path, ["entry", "005930.KS", "2026-09-17"])
    assert basic.rc == iso.rc == 0
    assert basic.payload["plan_id"] == iso.payload["plan_id"]
    assert basic.payload["trade_date"] == iso.payload["trade_date"] == "2026-09-17"


def _rc3_cases():
    return [
        ("TICKER_INVALID", ["entry", "../x", "20260917"], {}),
        ("ASSET_UNSUPPORTED", ["entry", "7203.T", "20260917"], {}),
        ("DATE_INVALID", ["entry", "005930.KS", "20260918"], {}),
        ("DATE_OUT_OF_REALTIME_RANGE", ["entry", "005930.KS", "20260915"], {}),
        ("BOOK_MISSING", ENTRY, {"book": None}),
        ("BOOK_STALE", ENTRY, {"book": book_json(as_of="2026-09-17T22:00:00+09:00")}),
        ("BOOK_INVALID", ENTRY, {"book": '{"cash":1}'}),
        ("LIVE_LEVEL_INVALID", ENTRY, {"live": "on"}),
        ("TEST_CLOCK_FORBIDDEN", ENTRY, {"live": "entry"}),
        ("SWING_ROOT_UNSET", ENTRY, {"extra": {C.ENV_RESULTS_DIR: None}}),
        ("CACHE_ROOT_UNSET", ENTRY, {"extra": {C.ENV_CACHE_DIR: None}}),
        ("PATH_COLLISION", ENTRY, {"extra": {C.ENV_SWING_RESULTS_DIR: "<results>"}}),
        ("CONFIG_INVALID", ENTRY, {"extra": {C.ENV_LLM_MAX_RETRIES: "abc"}}),
    ]


@pytest.mark.parametrize("code,argv,kwargs", _rc3_cases(), ids=[c[0] for c in _rc3_cases()])
def test_rc3_cases_have_empty_stdout(tmp_path, code, argv, kwargs):
    """Breaks if an input problem prints anything on stdout (alpha-pulse would parse it), exits
    with another rc, or names another code; also if it writes under the results root."""
    run_dir = tmp_path / "run"
    extra = {k: (str(run_dir / "results") if v == "<results>" else v)
             for k, v in kwargs.get("extra", {}).items()}
    proc = run_swing(tmp_path, argv, run_dir=run_dir, **{**kwargs, "extra": extra})
    assert proc.rc == 3, proc.stderr
    assert proc.stdout == ""
    assert proc.input_error_codes() == [code], proc.stderr
    assert _files_under(run_dir / "results") == []


def test_usage_error_is_rc2(tmp_path):
    """Breaks if a usage error exits with another rc or prints usage on stdout."""
    proc = run_swing(tmp_path, [])
    assert proc.rc == 2 and proc.stdout == "" and "usage:" in proc.stderr


# §7.3 "읽지 않음(무력화)": every neutralized long-term name with an adversarial value (the typed
# ones type-invalid, so default_config's overlay raises if the blanking ever stops). "<run>" is
# replaced by the run directory, so a value that took effect would leave a file there.
NEUTRALIZED_HOSTILE = {
    "TRADINGAGENTS_POSITION_CONTEXT": "{not json",
    "TRADINGAGENTS_MEMORY_LOG_PATH": "<run>/lt_memory/trading_memory.md",
    "TRADINGAGENTS_CHECKPOINT_ENABLED": "treu",
    "TRADINGAGENTS_LLM_PROVIDER": "openai",
    "TRADINGAGENTS_DEEP_THINK_LLM": "gpt-hostile",
    "TRADINGAGENTS_QUICK_THINK_LLM": "gpt-hostile",
    "TRADINGAGENTS_ANTHROPIC_EFFORT": "ludicrous",
    "TRADINGAGENTS_ANTHROPIC_MAX_TOKENS": "abc",
    "TRADINGAGENTS_ANTHROPIC_THINKING": "{",
    "TRADINGAGENTS_GOOGLE_THINKING_LEVEL": "ultra",
    "TRADINGAGENTS_OPENAI_REASONING_EFFORT": "max!",
    "TRADINGAGENTS_OUTPUT_LANGUAGE": "Klingon",
    "TRADINGAGENTS_TEMPERATURE": "x",
    "TRADINGAGENTS_MAX_TOKENS": "abc",
    "TRADINGAGENTS_LLM_BACKEND_URL": "http://127.0.0.1:9/v1",
    "TRADINGAGENTS_BENCHMARK_TICKER": "../../etc",
    "TRADINGAGENTS_MAX_DEBATE_ROUNDS": "abc",
    "TRADINGAGENTS_MAX_RISK_ROUNDS": "-1",
    "TRADINGAGENTS_AV_PRICE_CROSSCHECK": "maybe",
}


def _fingerprint(proc) -> tuple:
    """What no long-term setting may change: rc, the decision line, the plan (minus run_id),
    the report path and every file written, all relative to the run directory (a state log's
    file name carries the run id's first 8 hex digits: masked)."""
    report = proc.report_path
    run8 = str((proc.payload or {}).get("run_id") or "")[:8]
    files = [f.replace(run8, "<run_id>") if run8 else f
             for f in _files_under(proc.run_dir) if f != "cwd/.env"]
    return (proc.rc, proc.lines[:1], _without(proc.payload or {}, "run_id"),
            report.relative_to(proc.run_dir).as_posix() if report else None, files)


def _sweep_run(tmp_path: Path, leg: tuple, run_dir: Path, *, extra: dict | None = None,
               dotenv: str | None = None):
    """One run of the hostile-settings sweep: ``leg`` is (argv, spec, now, book, seeded store
    lines); the MANAGE leg first copies the claimed ENTER into the run directory."""
    argv, spec, now, book, seed = leg
    if seed:
        seed_store(run_dir, seed)
    return run_swing(tmp_path, argv, run_dir=run_dir, now=now, book=book, swing_spec=spec,
                     dotenv=dotenv, extra={"DART_API_KEY": DART_KEY, **(extra or {})})


def test_dotenv_and_env_cannot_change_swing(tmp_path):
    """Breaks if swing_main stops blanking TRADINGAGENTS_* before importing the package
    (type-invalid long-term values then raise inside default_config: rc 1), if any §7.3
    neutralized name, from the environment or from .env, changes swing's plan, report path,
    store location or files, or if .env-provided swing roots, book, live level or retries
    reach swing (it reads only the pre-import snapshot). The ENTRY leg runs `--quant-only` on
    the fixture data (the whole deterministic path); the standard-entry LLM block has its own
    three-run test, `test_hostile_long_term_settings_cannot_change_the_llm_block`. The MANAGE
    leg runs over the real KR ENTER, claimed once and copied into every run directory."""
    seed = store_lines(claim_kr_enter(tmp_path, tmp_path / "manage-seed").run_dir)
    legs = ((QUANT_ONLY_ENTRY, DATA_SPEC, FIXED_NOW, EXAMPLE_BOOK, []),
            (MANAGE, MANAGE_SPEC, MANAGE_NOW, manage_book_json(), seed))
    jobs = [(i, name, value, channel)
            for i, (name, value) in enumerate(NEUTRALIZED_HOSTILE.items())
            for channel in ("env", "dotenv")]
    workers = min(8, os.cpu_count() or 1)
    for leg in legs:
        argv = leg[0]
        base = _fingerprint(_sweep_run(tmp_path, leg, tmp_path / f"base-{argv[0]}"))
        assert base[0] == 0 and base[3] is not None, base

        def one(job, leg=leg, argv=argv):
            # each run writes only its own run directory, so the runs are independent (M15)
            i, name, value, channel = job
            run_dir = tmp_path / f"{argv[0]}-{channel}-{i}"
            value_here = value.replace("<run>", str(run_dir))
            if channel == "env":
                return _sweep_run(tmp_path, leg, run_dir, extra={name: value_here})
            return _sweep_run(tmp_path, leg, run_dir, dotenv=f"{name}={value_here}\n")

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            procs = list(pool.map(one, jobs))
        for (_, name, _, channel), proc in zip(jobs, procs, strict=True):
            assert _fingerprint(proc) == base, (argv[0], channel, name, proc.stderr)

        # .env swing roots, book, live level and retries: the snapshot has the real ones (or none).
        run_dir = tmp_path / f"{argv[0]}-dotenv-roots"
        dotenv = "".join(f"{k}={v}\n" for k, v in {
            C.ENV_RESULTS_DIR: run_dir / "dotenv_results",
            C.ENV_SWING_RESULTS_DIR: run_dir / "dotenv_swing",
            C.ENV_SWING_LIVE: "full",
            C.ENV_LLM_MAX_RETRIES: "abc",
            **NEUTRALIZED_HOSTILE,
        }.items()).replace("<run>", str(run_dir))
        dotenv += f"{C.ENV_SWING_BOOK}='{book_json(long_term_tickers=['005930.KS'])}'\n"
        proc = _sweep_run(tmp_path, leg, run_dir, dotenv=dotenv)
        assert _fingerprint(proc) == base, (argv[0], proc.stderr)

    # A root or book that only .env provides is still absent: the same rc 3 as without the .env.
    for missing, code in ((C.ENV_RESULTS_DIR, C.SWING_ROOT_UNSET),
                          (C.ENV_SWING_BOOK, C.BOOK_MISSING)):
        provided = {C.ENV_RESULTS_DIR: tmp_path / "dotenv_results",
                    C.ENV_SWING_BOOK: f"'{book_json()}'"}[missing]
        for dotenv in (None, f"{missing}={provided}\n"):
            proc = run_swing(tmp_path, ENTRY, extra={missing: None}, dotenv=dotenv)
            assert (proc.rc, proc.stdout) == (3, ""), (missing, dotenv, proc.stderr)
            assert proc.input_error_codes() == [code], (missing, dotenv, proc.stderr)
        assert not (tmp_path / "dotenv_results").exists()


def test_import_failure_is_rc3(tmp_path):
    """Breaks if an import-time failure of the package becomes a traceback with rc 1 (or
    prints on stdout) instead of rc 3 IMPORT_FAILED."""
    clone = tmp_path / "fakeclone"
    (clone / "tradingagents").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "swing_main.py", clone / "swing_main.py")
    (clone / "tradingagents" / "__init__.py").write_text('raise RuntimeError("boom")\n',
                                                        encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "LANG": "C.UTF-8"}
    proc = subprocess.run([sys.executable, str(clone / "swing_main.py"), "entry", "005930.KS"],
                          cwd=str(clone), env=env, capture_output=True, timeout=120, check=False)
    assert proc.returncode == 3
    assert proc.stdout == b""
    assert "SWING_INPUT_ERROR: IMPORT_FAILED RuntimeError: boom" in proc.stderr.decode()


def test_timeout_exits_rc1_with_marker_and_record(tmp_path):
    """Breaks if the run alarm is not armed, if the timeout path prints on stdout or exits
    with another rc, or if it does not append its one audit line to the existing store."""
    run_dir = tmp_path / "run"
    store_file = run_dir / "results" / "swing" / "store" / "swing_store.jsonl"
    store_file.parent.mkdir(parents=True)
    store_file.write_text('{"type":"plan","v":1}\n', encoding="utf-8")
    proc = run_swing(tmp_path, ENTRY, run_dir=run_dir,
                     patches={"timeout_s": 1, "slow_execute_s": 5}, timeout=60)
    assert proc.rc == 1
    assert proc.stdout == ""
    assert C.TIMEOUT_MARKER in proc.stderr
    lines = [line for line in store_file.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 2
    record = json.loads(lines[1])
    assert record["type"] == "timeout" and record["mode"] == "entry"
    assert record["ticker"] == "005930.KS" and record["at"] == "2026-09-17T23:00:00+09:00"


def test_home_stays_empty(tmp_path):
    """Breaks if a non-dev run writes anything under HOME (production HOME is not persisted)."""
    proc = _entry_run(tmp_path)
    assert proc.rc == 0, proc.stderr
    assert _files_under(proc.run_dir / "home") == []


def test_long_term_reader_reads_nothing(tmp_path):
    """Breaks if any swing stdout becomes readable by the long-term main.py reader (a bare
    decision word, a ``Report saved:`` line, a ``TRADE_PLAN_JSON:`` line)."""
    manage_dir = tmp_path / "manage"
    claim_kr_enter(tmp_path, manage_dir)
    for argv in (ENTRY, MANAGE, ["settle"]):
        if argv is ENTRY:
            proc = _entry_run(tmp_path)
        elif argv is MANAGE:
            proc = _manage_run(tmp_path, manage_dir)
        else:
            proc = run_swing(tmp_path, argv)
        assert proc.rc == 0, proc.stderr
        assert contract_reader.read_stdout(proc.stdout) == (None, None), argv
        assert contract_reader.read_trade_plan(proc.stdout) is None, argv


def test_no_network_attempts(tmp_path):
    """Breaks if the standard entry path (the quant sources, the reused sentiment node's Naver
    discussion, Reddit and StockTwits, the model) opens a network connection or asks for a URL
    the fake layer does not route."""
    proc = _entry_run(tmp_path)
    assert proc.rc == 0, proc.stderr
    assert proc.captures["network"]["blocked"] == []
    assert proc.captures["network"]["unrouted"] == []
    assert proc.captures["exit"] == {"kind": "SystemExit", "code": 0}


def _llm_block(proc) -> tuple:
    """A standard entry's LLM block as the factory fake saw it: every client construction
    (provider, model, kwargs) and the message contents of every Setup Analyst request."""
    constructions = [(c["provider"], c["model"], c["kwargs"])
                     for c in proc.captures["llm_constructions"]]
    setup = [[m["content"] for m in c["messages"]]
             for c in proc.captures["llm_calls"] if c["role"] == C.ROLE_SETUP]
    return constructions, setup


def test_hostile_long_term_settings_cannot_change_the_llm_block(tmp_path):
    """Breaks if a long-term TRADINGAGENTS_* LLM setting (provider, models, effort, max tokens,
    thinking, output language, temperature, backend URL) reaches swing's config, or if library
    mode imports `tradingagents` before the settings are blanked -- the constructions, the
    Setup Analyst's prompt, the plan or the written files of a standard entry differ from the
    base run (or the type-invalid values crash the import: rc 3)."""
    base = _entry_run(tmp_path, run_dir=tmp_path / "base")
    assert base.rc == 0, base.stderr[-4000:]
    assert base.captures["bootstrap_mode"] == "library"
    constructions, setup = _llm_block(base)
    assert [c[:2] for c in constructions][:1] == [("anthropic", "claude-sonnet-5-5")]
    assert len(setup) == 1 and setup[0]
    env_dir, dotenv_dir = tmp_path / "env", tmp_path / "dotenv"
    in_env = _entry_run(tmp_path, run_dir=env_dir, extra={
        name: value.replace("<run>", str(env_dir)) for name, value in NEUTRALIZED_HOSTILE.items()})
    dotenv = "".join(f"{name}={value}\n" for name, value in NEUTRALIZED_HOSTILE.items())
    in_dotenv = _entry_run(tmp_path, run_dir=dotenv_dir,
                           dotenv=dotenv.replace("<run>", str(dotenv_dir)))
    for proc in (in_env, in_dotenv):
        assert _fingerprint(proc) == _fingerprint(base), proc.stderr[-4000:]
        assert _llm_block(proc) == (constructions, setup)
