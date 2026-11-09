"""Swing isolation (spec §7.1 I2-I4, I6, I8; §7.2(2)-(3)).

Static: no non-swing file imports swing; swing never calls set_config, never reads
os.environ, never imports stockstats; dataflows/swing_* never import the swing package; the
package layout survives a wheel build. Dynamic: a standard entry run (in-memory data, the
scripted model) that claims an ENTER, a manage run of that position and settle leave the process
config, the long-term files and HOME untouched; so does a backtest (P4A, §6.6), which writes only
under ``<swing_root>/backtest/``.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from pathlib import Path

import tradingagents.dataflows.config as config_module
from tests.alphapulse_contract import _deploy_helpers as dh
from tests.swing._backtest_samples import StubSources
from tests.swing._book_samples import book_json
from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import offline_fetchers
from tests.swing._kr_bars_fakes import chart_rows_from, list_rows_from, minute_bars_from
from tests.swing._llm_states import KR_BT_QUANT_PLAN_IDS
from tests.swing._manage_runs import seed_kr_entry
from tests.swing._manage_samples import fresh_kr_quote, manage_book_json
from tests.swing._runner_helpers import fixed_clock, run, swing_environ
from tests.swing._sources import REPO_ROOT, SWING_SOURCES, is_swing_module, module_name
from tests.swing._synthetic import kr_breakout_frame
from tradingagents.dataflows import swing_naver
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.swing import contract as C
from tradingagents.swing.quant import builder

SMOKE_SCRIPT = REPO_ROOT / "scripts" / "smoke_swing_anthropic.py"   # the one allowed outsider (I2)


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def imported_modules(source: str, package: str) -> list[tuple[str, int]]:
    """Absolute module names a source imports (relative imports resolved against
    ``package``, ``from x import y`` also as ``x.y``) plus string targets of
    ``importlib.import_module`` / ``__import__``."""
    found: list[tuple[str, int]] = []
    base = package.split(".") if package else []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                root = base[:len(base) - (node.level - 1)] if node.level > 1 else base
                module = ".".join([*root, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            found.append((module, node.lineno))
            found += [(f"{module}.{alias.name}", node.lineno) for alias in node.names]
        elif (isinstance(node, ast.Call) and node.args
              and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
              and ((isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                   or (isinstance(node.func, ast.Name)
                       and node.func.id in ("import_module", "__import__")))):
            found.append((node.args[0].value, node.lineno))
    return found


def _package_of(path: Path) -> str:
    name = module_name(REPO_ROOT, path)
    return name if path.name == "__init__.py" else name.rpartition(".")[0]


def _swing_imports(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    return [f"{_rel(path)}:{line} imports {mod}"
            for mod, line in imported_modules(source, _package_of(path)) if is_swing_module(mod)]


def _non_swing_files() -> list[Path]:
    swing = set(SWING_SOURCES)
    files = [p for pkg in ("tradingagents", "cli", "scripts")
             for p in (REPO_ROOT / pkg).rglob("*.py") if "__pycache__" not in p.parts]
    return sorted(p for p in [*files, REPO_ROOT / "main.py"]
                  if p not in swing and p != SMOKE_SCRIPT)


def test_import_checker_resolves_relative_and_dynamic_imports():
    src = ("from ..swing import runner\nfrom . import swing_bars\n"
           "import importlib\nimportlib.import_module('tradingagents.swing.config')\n")
    mods = [m for m, _ in imported_modules(src, "tradingagents.dataflows")]
    assert "tradingagents.swing.runner" in mods
    assert "tradingagents.dataflows.swing_bars" in mods
    assert "tradingagents.swing.config" in mods
    assert [m for m, _ in imported_modules("from .x import y\n", "tradingagents.graph")] == [
        "tradingagents.graph.x", "tradingagents.graph.x.y"]


def test_no_non_swing_file_imports_swing():
    files = _non_swing_files()
    assert REPO_ROOT / "main.py" in files and len(files) > 50
    offenders = [hit for path in files for hit in _swing_imports(path)]
    assert offenders == []


def test_main_py_import_closure_has_no_swing_module():
    fork_imports = dh.main_py_fork_imports(REPO_ROOT)
    assert fork_imports, "main.py no longer imports the fork?"
    assert [i for i in fork_imports if is_swing_module(i["module"])] == []


def test_router_does_not_reference_swing():
    text = (REPO_ROOT / "tradingagents" / "dataflows" / "router.py").read_text(encoding="utf-8")
    assert "swing" not in text.lower()


def _calls_named(tree: ast.AST, name: str) -> list[int]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == name) or (
                    isinstance(func, ast.Attribute) and func.attr == name):
                hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(a.name == name for a in node.names):
            hits.append(node.lineno)
    return hits


def test_swing_never_calls_set_config():
    assert SWING_SOURCES, "no swing sources found"
    offenders = [f"{_rel(p)}:{line}" for p in SWING_SOURCES
                 for line in _calls_named(ast.parse(p.read_text(encoding="utf-8")), "set_config")]
    assert offenders == []


def os_environ_uses(source: str) -> list[int]:
    """Lines that touch the process environment: os.environ / os.environb / os.getenv /
    os.putenv / os.unsetenv, or ``from os import environ|getenv|...``."""
    names = {"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv"}
    hits = []
    for node in ast.walk(ast.parse(source)):
        attribute_use = (isinstance(node, ast.Attribute) and node.attr in names
                         and isinstance(node.value, ast.Name) and node.value.id == "os")
        from_import = (isinstance(node, ast.ImportFrom) and node.module == "os"
                       and any(a.name in names for a in node.names))
        if attribute_use or from_import:
            hits.append(node.lineno)
    return hits


def test_swing_modules_do_not_read_os_environ():
    assert os_environ_uses('import os\nx = os.environ["TRADINGAGENTS_X"]\n') == [2]
    assert os_environ_uses("from os import getenv\n") == [1]
    assert os_environ_uses("def f(environ):\n    return environ.get('X')\n") == []
    offenders = [f"{_rel(p)}:{line}" for p in SWING_SOURCES
                 for line in os_environ_uses(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_dataflows_swing_modules_do_not_import_swing():
    dataflows = [p for p in SWING_SOURCES if p.parent.name == "dataflows"]
    offenders = [hit for p in dataflows for hit in _swing_imports(p)
                 if " imports tradingagents.swing" in hit]
    assert offenders == []
    probe = imported_modules("from tradingagents.swing import contract\n",
                             "tradingagents.dataflows")
    assert any(m == "tradingagents.swing" for m, _ in probe)      # the checker bites


def test_swing_does_not_import_stockstats():
    offenders = [f"{_rel(p)}:{line}" for p in SWING_SOURCES
                 for mod, line in imported_modules(p.read_text(encoding="utf-8"), _package_of(p))
                 if mod.split(".")[0] == "stockstats"]
    assert offenders == []


def test_every_swing_directory_has_init_and_only_py_files():
    root = REPO_ROOT / "tradingagents" / "swing"
    dirs = [root, *(p for p in root.rglob("*") if p.is_dir() and "__pycache__" not in p.parts)]
    assert [_rel(d) for d in dirs if not (d / "__init__.py").is_file()] == []
    strays = [_rel(p) for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts
              and p.suffix != ".py" and p.name != ".DS_Store"]
    assert strays == []


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _snapshot(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def test_entry_manage_and_settle_leave_long_term_state_untouched(tmp_path, capfd, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(builder, "default_fetchers",
                        lambda: offline_fetchers(kr_quote=fresh_kr_quote()))
    install_fake_llm(monkeypatch, ENTER_ROLES)  # P2: standard entry runs the LLM workflow
    lt_results, lt_cache = tmp_path / "lt_results", tmp_path / "lt_cache"
    env = {C.ENV_RESULTS_DIR: str(lt_results), C.ENV_CACHE_DIR: str(lt_cache),
           C.ENV_SWING_LIVE: C.LIVE_ENTRY}
    process_config = copy.deepcopy(config_module._config)
    memory_log = Path(DEFAULT_CONFIG["memory_log_path"])
    memory_before = _digest(memory_log)
    before = _snapshot(tmp_path)
    for argv, book, clock in (
        (["entry", "005930.KS", "20260917"], book_json(), "2026-09-17T23:00:00+09:00"),
        (["manage", "005930.KS", "swp-0002", "20260922"], manage_book_json(),
         "2026-09-22T23:00:00+09:00"),
        (["settle"], book_json(), "2026-09-22T23:00:00+09:00"),
    ):
        rc, out, err = run(capfd, argv, {**env, C.ENV_SWING_BOOK: book}, fixed_clock(clock))
        assert rc == 0, err
        assert not any(C.KR_STATUS_UNVERIFIED in line for line in out), out
    assert config_module._config == process_config
    assert config_module._run_config.get() is None
    assert _digest(memory_log) == memory_before
    for gone in (lt_results / "reports", lt_results / "005930.KS", lt_results / "247540.KQ",
                 lt_cache / "checkpoints", lt_cache / "opendart_corpcode.zip"):
        assert not gone.exists(), gone
    assert list(tmp_path.rglob("*-YFin-data.csv")) == []
    new = sorted(set(_snapshot(tmp_path)) - set(before))
    assert new and all(n.startswith("lt_results/swing/") for n in new), new
    assert list(home.rglob("*")) == []


def _naver_bar_getters(monkeypatch, frame) -> None:
    """The three P4B-2 Naver getters answer from ``frame`` (the list serves rows after D)."""
    rows = list_rows_from(frame)

    def daily_list(ticker, *, before=None, timeout, max_retries, get=None):
        older = [r for r in rows if before is None or r.session < before]
        page = older[-swing_naver.DAILY_LIST_PAGE_SIZE:]
        return swing_naver.DailyListPage(rows=tuple(page), has_next=len(older) > len(page))

    def minute_bars(ticker, *, start, end, timeout, max_retries, get=None):
        return minute_bars_from(frame, [r.session for r in rows if start <= r.session <= end])

    def chart(ticker, *, start, end, timeout, max_retries, get=None):
        return [c for c in chart_rows_from(frame) if start <= c.session <= end]

    monkeypatch.setattr(swing_naver, "get_kr_daily_list", daily_list)
    monkeypatch.setattr(swing_naver, "get_kr_minute_bars", minute_bars)
    monkeypatch.setattr(swing_naver, "get_kr_adjusted_chart", chart)


def test_operational_runs_write_the_kr_bar_store_only_under_the_swing_cache(tmp_path, capfd,
                                                                           monkeypatch):
    """Design §3, §5.9: with Naver configured (the real default_fetchers closures over scripted
    getters), an operational realtime entry, manage and settle write exactly one file outside
    <results>/swing: <cache>/swing/kr_bars/005930.KS.json."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _naver_bar_getters(monkeypatch, kr_breakout_frame(with_future=True))
    real = builder.default_fetchers()
    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers(
        kr_quote=fresh_kr_quote(), kr_daily=real.kr_daily, kr_daily_store=real.kr_daily_store))
    install_fake_llm(monkeypatch, ENTER_ROLES)
    lt_results, lt_cache = tmp_path / "lt_results", tmp_path / "lt_cache"
    env = {C.ENV_RESULTS_DIR: str(lt_results), C.ENV_CACHE_DIR: str(lt_cache),
           C.ENV_SWING_LIVE: C.LIVE_ENTRY}
    before = _snapshot(tmp_path)
    for argv, book, clock in (
        (["entry", "005930.KS", "20260917"], book_json(), "2026-09-17T23:00:00+09:00"),
        (["manage", "005930.KS", "swp-0002", "20260922"], manage_book_json(),
         "2026-09-22T23:00:00+09:00"),
        (["settle"], book_json(), "2026-09-22T23:00:00+09:00"),
    ):
        rc, out, err = run(capfd, argv, {**env, C.ENV_SWING_BOOK: book}, fixed_clock(clock))
        assert rc == 0, err
    new = sorted(set(_snapshot(tmp_path)) - set(before))
    assert [n for n in new if not n.startswith("lt_results/swing/")] == \
        ["lt_cache/swing/kr_bars/005930.KS.json"]
    stored = swing_naver.load_kr_bar_store(lt_cache / "swing", "005930.KS")
    assert stored is not None and stored["v"] == 1 and stored["regular_bars"]
    assert list(home.rglob("*")) == []


def test_backtest_leaves_long_term_state_untouched(tmp_path, capfd, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(builder, "backtest_sources", lambda: StubSources(offline_fetchers()))
    lt_results, lt_cache = tmp_path / "lt_results", tmp_path / "lt_cache"
    env = {C.ENV_RESULTS_DIR: str(lt_results), C.ENV_CACHE_DIR: str(lt_cache)}
    process_config = copy.deepcopy(config_module._config)
    memory_log = Path(DEFAULT_CONFIG["memory_log_path"])
    memory_before = _digest(memory_log)
    before = _snapshot(tmp_path)
    argv = ["backtest", "005930.KS,ACME", "--start", "2026-09-14", "--end", "2026-09-17"]
    rc, out, err = run(capfd, argv, env, fixed_clock("2026-09-28T09:00:00+09:00"))
    assert rc == 0, err
    assert len(out) == 1 and out[0].startswith(C.BACKTEST_PREFIX)
    assert config_module._config == process_config
    assert config_module._run_config.get() is None
    assert _digest(memory_log) == memory_before
    for gone in (lt_results / "reports", lt_results / "005930.KS", lt_results / "ACME",
                 lt_cache / "checkpoints", lt_cache / "opendart_corpcode.zip"):
        assert not gone.exists(), gone
    assert list(tmp_path.rglob("*-YFin-data.csv")) == []
    new = sorted(set(_snapshot(tmp_path)) - set(before))
    assert new and all(n.startswith("lt_results/swing/backtest/") for n in new), new
    assert list(home.rglob("*")) == []


def _stamped(root: Path) -> dict[str, tuple[str, int]]:
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(),
                                             p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_a_backtest_beside_a_claimed_operational_store_never_touches_it(tmp_path, capfd,
                                                                       monkeypatch):
    """A backtest in the results root of a live operational store (a claimed KR ENTER, its
    lock and its report) neither writes nor reads it: every operational file keeps its
    bytes and mtime, nothing new lands outside ``backtest/``, and the cells' plan ids are
    a fresh directory's (an ENTER read as a pending book would block them)."""
    seed_kr_entry(monkeypatch, tmp_path)
    monkeypatch.setattr(builder, "backtest_sources", lambda: StubSources(offline_fetchers()))
    swing_root = tmp_path / "results" / "swing"
    before = _stamped(swing_root)
    assert "store/swing_store.jsonl" in before
    argv = ["backtest", "005930.KS", "--start", "2026-09-14", "--end", "2026-09-17"]
    clock = fixed_clock("2026-09-28T09:00:00+09:00")
    rc, out, err = run(capfd, argv, swing_environ(tmp_path), clock)
    assert rc == 0, err
    after = _stamped(swing_root)
    assert {name: after.get(name) for name in before} == before
    assert all(name.startswith("backtest/") for name in set(after) - set(before))
    (run_dir,) = (swing_root / "backtest").iterdir()
    records = [json.loads(row) for row in (run_dir / "store.jsonl").read_text(
        encoding="utf-8").split("\n") if row.strip()]
    days = ("2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17")
    assert [r["plan"]["plan_id"] for r in records if r["type"] == "plan"] == [
        KR_BT_QUANT_PLAN_IDS[d] for d in days]
