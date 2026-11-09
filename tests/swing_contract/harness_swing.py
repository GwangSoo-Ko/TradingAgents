"""Test side of the swing subprocess harness: environment, runs, and reading stdout.

``run_swing(tmp_path, argv, ...)`` runs the real ``swing_main.py`` the way alpha-pulse does
(by path, ``sys.path[0]`` = repo root, a fresh process) through ``_bootstrap_swing.py`` with
an environment built from scratch: HOME/TMPDIR/cwd and the two TRADINGAGENTS_* roots under
the run directory, ``TZ=Asia/Seoul``, and by default the env test clock
(``TRADINGAGENTS_SWING_TEST_MODE=1`` + ``TRADINGAGENTS_SWING_TEST_NOW``, live level off).
``swing_spec`` carries the scenario keys; one with ``swing_llm`` or ``fixed_clock`` runs in the
bootstrap's library mode (``_bootstrap_swing.py``). P4A adds the backtest line and readers of a
backtest's run directory (``backtest_dir``, ``backtest_records``).
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.alphapulse_contract import contract_reader
from tests.swing._book_samples import book_json
from tests.swing._fake_llm import ENTER_ROLES
from tests.swing._llm_states import KR_ENTER_PLAN_ID
from tests.swing_contract import _fake_swing_data
from tradingagents.swing import contract as C

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]
BOOTSTRAP = PACKAGE_DIR / "_bootstrap_swing.py"
FIXTURES = PACKAGE_DIR / "fixtures"
FIXED_NOW = "2026-09-17T23:00:00+09:00"
EXAMPLE_BOOK = "<example>"            # run_swing(book=...) sentinel: the §5.8 example book

DECISION_LINE_RE = re.compile(r"^SWING_DECISION: (ENTER|NO_TRADE|REVIEW|HOLD|TIGHTEN_STOP|"
                              r"TAKE_PARTIAL|EXIT)$")
PLAN_LINE_RE = re.compile(r"^SWING_PLAN_JSON: \{.*\}$")
MANAGE_LINE_RE = re.compile(r"^SWING_MANAGE_JSON: \{.*\}$")
SETTLE_LINE_RE = re.compile(r"^SWING_SETTLE_JSON: \{.*\}$")
BACKTEST_LINE_RE = re.compile(r"^SWING_BACKTEST_JSON: \{.*\}$")
REPORT_LINE_RE = re.compile(r"^SWING_REPORT_SAVED: (?P<path>/.+/reports/(?P<t>[A-Za-z0-9._^=+-]+)_"
                            r"(?P<stamp>\d{8}_\d{6})_(?P<mode>entry|manage)/complete_report\.md)$")
_JSON_PREFIXES = (C.PLAN_PREFIX, C.MANAGE_PREFIX, C.SETTLE_PREFIX, C.BACKTEST_PREFIX)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


@dataclass
class SwingProc:
    argv: list[str]
    rc: int
    stdout: str
    stderr: str
    run_dir: Path
    env: dict[str, str]
    captures: dict

    @property
    def lines(self) -> list[str]:
        return contract_reader.lines(self.stdout)

    @property
    def payload(self) -> dict | None:
        """The strict-JSON object of the PLAN/MANAGE/SETTLE/BACKTEST line, else None."""
        for line in self.lines:
            for prefix in _JSON_PREFIXES:
                if line.startswith(prefix):
                    value = json.loads(line[len(prefix):], parse_constant=_refuse_constant)
                    return value if isinstance(value, dict) else None
        return None

    @property
    def report_path(self) -> Path | None:
        for line in self.lines:
            m = REPORT_LINE_RE.match(line)
            if m:
                return Path(m["path"])
        return None

    def input_error_codes(self) -> list[str]:
        return [line[len(C.INPUT_ERROR_PREFIX):].split(" ", 1)[0]
                for line in self.stderr.splitlines() if line.startswith(C.INPUT_ERROR_PREFIX)]


def swing_env(run_dir: Path, *, now: str | None = FIXED_NOW, live: str = "",
              book: str | None = None, extra: Mapping[str, str | None] | None = None
              ) -> dict[str, str]:
    """The subprocess environment, from scratch (nothing inherited from the caller)."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(run_dir / "home"),
        "TMPDIR": str(run_dir / "tmp"),
        "LANG": "C.UTF-8",
        "TZ": "Asia/Seoul",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ANTHROPIC_API_KEY": "placeholder",
        C.ENV_RESULTS_DIR: str(run_dir / "results"),
        C.ENV_CACHE_DIR: str(run_dir / "cache"),
        C.ENV_SWING_LIVE: live,
        C.ENV_SWING_BOOK: book or "",
    }
    if now is not None:
        env[C.ENV_SWING_TEST_MODE] = "1"
        env[C.ENV_SWING_TEST_NOW] = now
    for name, value in (extra or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


def _fresh_dir(parent: Path, name: str) -> Path:
    for n in range(1000):
        candidate = parent / (name if n == 0 else f"{name}-{n}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"no free run directory under {parent}")


def run_swing(tmp_path: Path, argv: list[str], *, run_dir: Path | None = None,
              now: str | None = FIXED_NOW, live: str = "", book: str | None = EXAMPLE_BOOK,
              extra: Mapping[str, str | None] | None = None, dotenv: str | None = None,
              patches: Mapping[str, Any] | None = None,
              swing_spec: Mapping[str, Any] | None = None, timeout: float = 300) -> SwingProc:
    """Run ``swing_main.py argv`` in a fresh subprocess and collect rc, stdout and stderr.

    ``swing_spec`` is written to ``<run_dir>/swing_spec.json`` (the bootstrap merges it into the
    spec): ``swing_data``, ``probe_yfinance_cache``, ``swing_llm`` (``{"roles": {...},
    "delay_s": {role: seconds}}``) and ``fixed_clock`` (ISO, for a live level other than off
    with ``now=None``). A spec with ``swing_llm`` or ``fixed_clock`` runs in library mode.
    """
    run_dir = Path(run_dir) if run_dir is not None else _fresh_dir(tmp_path, "swing_run")
    for sub in ("home", "tmp", "cwd"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    if dotenv is not None:
        (run_dir / "cwd" / ".env").write_text(dotenv, encoding="utf-8")
    if swing_spec is not None:
        (run_dir / _fake_swing_data.SPEC_FILENAME).write_text(json.dumps(swing_spec),
                                                               encoding="utf-8")
    book_text = book_json() if book == EXAMPLE_BOOK else book
    env = swing_env(run_dir, now=now, live=live, book=book_text, extra=extra)
    spec = {"argv": list(argv), "patches": dict(patches) if patches else None}
    (run_dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    proc = subprocess.run([sys.executable, str(BOOTSTRAP), str(run_dir)],
                          cwd=str(run_dir / "cwd"), env=env, capture_output=True,
                          timeout=timeout, check=False)
    captures_path = run_dir / "captures.json"
    captures = (json.loads(captures_path.read_text(encoding="utf-8"))
                if captures_path.exists() else {})
    return SwingProc(argv=list(argv), rc=proc.returncode, stdout=proc.stdout.decode("utf-8"),
                     stderr=proc.stderr.decode("utf-8", errors="replace"), run_dir=run_dir,
                     env=env, captures=captures)


# --- P3: MANAGE scenarios (rulings R-49, R-51) -------------------------------------------------

DART_KEY = "test-key-123"
KR_ENTRY = ["entry", "005930.KS", "20260917"]
ENTER_SPEC = {"swing_data": {"dart_b_status": "013"},
              "swing_llm": {"roles": copy.deepcopy(ENTER_ROLES)},  # a copy, never an alias (K26)
              "fixed_clock": FIXED_NOW}


def manage_spec(night: str, **swing_data: Any) -> dict:
    """The ``swing_spec`` of a manage run on ``night``: the P1 B-list status and a Naver basic
    that is that night's after-market quote (``localTradedAt`` 20:00 KST, ruling R-65), with
    ``swing_data`` merged over them (its ``kr_basic`` fields over the fresh one; ``None`` is no
    override)."""
    basic = {"localTradedAt": f"{night}T20:00:00+09:00",
             **(swing_data.pop("kr_basic", None) or {})}
    return {"swing_data": {"dart_b_status": "013", **swing_data, "kr_basic": basic}}


def assert_home_and_roots_untouched(proc: SwingProc) -> None:
    """I4/I8: a run that fetched data wrote nothing under its HOME (no ``py-yfinance`` cache)
    and nothing beside the two swing trees."""
    assert sorted((proc.run_dir / "home").rglob("*")) == []
    for root in ("cache", "results"):
        assert [p.name for p in (proc.run_dir / root).iterdir()] == ["swing"], root


def store_file(run_dir: Path, name: str = "swing_store.jsonl") -> Path:
    return Path(run_dir) / "results" / "swing" / "store" / name


def backtest_dir(run_dir: Path, backtest_id: str) -> Path:
    """The directory of backtest ``backtest_id`` under ``run_dir``'s swing root (§6.6)."""
    return Path(run_dir) / "results" / "swing" / C.MODE_BACKTEST / backtest_id


def backtest_records(run_dir: Path, backtest_id: str, record_type: str = C.RECORD_PLAN
                     ) -> list[dict]:
    """The records of ``record_type`` in a backtest's run store, in file order ([] if absent)."""
    path = backtest_dir(run_dir, backtest_id) / "store.jsonl"
    if not path.exists():
        return []
    records = [json.loads(row) for row in path.read_text(encoding="utf-8").split("\n")
               if row.strip()]
    return [r for r in records if r.get("type") == record_type]


def store_lines(run_dir: Path, name: str = "swing_store.jsonl") -> list[str]:
    """A store's lines split on ``"\\n"`` only, as ``SwingStore`` reads them ([] if absent)."""
    path = store_file(run_dir, name)
    if not path.exists():
        return []
    return [row for row in path.read_text(encoding="utf-8").split("\n") if row.strip()]


def seed_store(run_dir: Path, lines: Sequence[str]) -> Path:
    """Write ``lines`` as ``run_dir``'s operational store (a claim copied from another run)."""
    path = store_file(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def claim_kr_enter(tmp_path: Path, run_dir: Path, *, live: str = C.LIVE_ENTRY) -> SwingProc:
    """Claim the real KR ENTER (``KR_ENTER_PLAN_ID``) in ``run_dir`` with one library-mode
    ``entry`` run (LIVE=entry, the fixed clock 2026-09-17 23:00 KST, the fixture data)."""
    proc = run_swing(tmp_path, KR_ENTRY, run_dir=run_dir, now=None, live=live,
                     extra={"DART_API_KEY": DART_KEY}, swing_spec=ENTER_SPEC)
    assert proc.rc == 0, proc.stderr[-4000:]
    assert (proc.payload or {}).get("plan_id") == KR_ENTER_PLAN_ID, proc.lines
    return proc


def shape_mismatches(actual: Any, golden: Any, path: str = "$") -> list[str]:
    """Where ``actual`` leaves the shape of ``golden`` (ruling R-49): the same keys at every
    level, a list where the golden has one (each element against the golden's first), the same
    JSON type at every leaf (int, float, str, bool); ``null`` on either side matches anything."""
    if actual is None or golden is None:
        return []
    if isinstance(golden, dict):
        if not isinstance(actual, dict):
            return [f"{path}: expected an object"]
        out = [f"{path}: keys differ {sorted(set(actual) ^ set(golden))}"] if (
            set(actual) != set(golden)) else []
        for key in sorted(set(actual) & set(golden)):
            out += shape_mismatches(actual[key], golden[key], f"{path}.{key}")
        return out
    if isinstance(golden, list):
        if not isinstance(actual, list):
            return [f"{path}: expected an array"]
        if not golden:
            return []
        return [m for i, item in enumerate(actual)
                for m in shape_mismatches(item, golden[0], f"{path}[{i}]")]
    if type(actual) is not type(golden):
        return [f"{path}: {type(actual).__name__} where the golden has {type(golden).__name__}"]
    return []
