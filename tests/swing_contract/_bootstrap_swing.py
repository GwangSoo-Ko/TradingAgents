"""Swing harness subprocess entry: install the guards, then run swing the way alpha-pulse does.

    <python> tests/swing_contract/_bootstrap_swing.py <run_dir>

``<run_dir>/spec.json`` is ``{"argv": [...], "patches": {"timeout_s": int,
"slow_execute_s": float, "slow_cell_s": float (optional, P4A)} | null}``; ``slow_cell_s`` delays
every backtest cell (``SwingTradingGraph.run_entry``). ``<run_dir>/swing_spec.json``
(optional) adds the scenario keys ``swing_data`` and ``probe_yfinance_cache`` (P1) and
``swing_llm`` / ``fixed_clock`` (P2).
Sockets and curl_cffi are refused and recorded by the alpha-pulse harness guards (imported,
never modified). Nothing is written to stdout here: stdout is the contract. Captures go to
``<run_dir>/captures.json`` (absent after a timeout: ``os._exit`` skips it).

Two ways to run (``captures.bootstrap_mode``):

* ``runpy`` (every spec without ``swing_llm`` / ``fixed_clock``): like alpha-pulse's
  ``<venv>/bin/python <clone>/swing_main.py ...`` -- ``sys.path[0]`` is the repo root and
  ``swing_main.py`` runs unmodified through ``runpy.run_path(..., run_name="__main__")``.
  With ``patches`` set, the runner is imported first and its alarm is shortened and
  ``execute`` slowed down; that import happens before swing_main's own snapshot, so a patched
  runpy run must not also test ``.env`` handling.
* ``library`` (a spec with ``swing_llm`` or ``fixed_clock``): swing_main's ``_main`` order with
  the fakes in between -- the caller environment is copied first (``CALLER_ENV``, before
  anything imports ``tradingagents``, whose ``__init__`` loads ``cwd/.env``), then swing_main's
  own ``_neutralize_long_term_settings()``, then the import, then the alpha-pulse harness's
  LLM fake (``install_factory_fake`` patches only modules that are already imported), then
  ``runner.main(argv, environ=CALLER_ENV, clock=<fixed_clock or None>)``. A ``LIVE=entry``
  scenario passes its clock this way: the runner refuses the env test clock with a live level
  other than off (``TEST_CLOCK_FORBIDDEN``).
"""

from __future__ import annotations

import json
import os
import runpy
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LIBRARY_MODE_KEYS = ("swing_llm", "fixed_clock")
CALLER_ENV: dict[str, str] = {}


def _apply_patches(patches: dict) -> None:
    from tradingagents.swing import runner

    timeout_s = int(patches["timeout_s"])
    slow_s = float(patches["slow_execute_s"])
    real_execute = runner.execute

    def slow_execute(ctx):
        time.sleep(slow_s)
        return real_execute(ctx)

    runner._timeout_seconds = lambda mode: timeout_s
    runner.execute = slow_execute
    cell_s = float(patches.get("slow_cell_s") or 0)
    if cell_s:  # P4A: a backtest cell that outlives its alarm
        from tradingagents.swing.graph import SwingTradingGraph

        real_run_entry = SwingTradingGraph.run_entry

        def slow_run_entry(self, *args, **kwargs):
            time.sleep(cell_s)
            return real_run_entry(self, *args, **kwargs)

        SwingTradingGraph.run_entry = slow_run_entry


def _install_swing_llm(spec: dict) -> None:
    """The alpha-pulse harness LLM, attributed to swing roles (only after the runner import)."""
    from tests.alphapulse_contract import _fake_llm, _runtime as rt
    from tradingagents.swing import contract as C

    _fake_llm.install_sdk_fakes()
    rt.CAPTURES["factory_patched_in"] = _fake_llm.install_factory_fake()
    rt.NODE_ROLES.update(C.SWING_NODE_ROLES)
    rt.SPEC["roles"] = spec["swing_llm"]["roles"]
    delay_s = spec["swing_llm"].get("delay_s") or {}
    delays = {str(role): float(seconds) for role, seconds in delay_s.items()}
    if not delays:
        return
    real_generate = _fake_llm.HarnessChatModel._generate

    def delayed_generate(self, messages, stop=None, run_manager=None, **kwargs):
        role = rt.role_for_node(rt.current_node()[0])
        if role in delays:
            time.sleep(delays[role])
        return real_generate(self, messages, stop=stop, run_manager=run_manager, **kwargs)

    _fake_llm.HarnessChatModel._generate = delayed_generate


def _fixed_clock(iso: str) -> Callable[[], datetime]:
    moment = datetime.fromisoformat(iso)

    def clock() -> datetime:
        return moment

    return clock


def _run_library_mode(swing_main: Path, spec: dict) -> None:
    """swing_main._main's order (snapshot, neutralize, import, run) with the fakes in between."""
    swing_globals = runpy.run_path(str(swing_main), run_name="swing_main_harness")
    swing_globals["_neutralize_long_term_settings"]()  # blank every TRADINGAGENTS_*
    try:
        from tradingagents.swing import runner  # .env loads now, blanked
    except Exception as exc:  # the answer swing_main gives an import-time failure
        print(f"SWING_INPUT_ERROR: IMPORT_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(3)
    if "swing_llm" in spec:  # a fixed_clock-only spec installs no LLM fake
        _install_swing_llm(spec)
    if spec.get("patches"):
        _apply_patches(spec["patches"])
    clock = _fixed_clock(spec["fixed_clock"]) if spec.get("fixed_clock") else None
    sys.exit(runner.main(list(spec["argv"]), environ=CALLER_ENV, clock=clock))


def main() -> None:
    CALLER_ENV.update(os.environ)  # FIRST: before anything imports tradingagents (loads .env)
    run_dir = Path(sys.argv[1]).resolve()
    spec = json.loads((run_dir / "spec.json").read_text(encoding="utf-8"))
    sys.path[0] = str(REPO_ROOT)        # what `python <clone>/swing_main.py` gets

    from tests.alphapulse_contract import _fake_data, _runtime as rt
    from tests.swing_contract import _fake_swing_data

    spec = _fake_swing_data.merged_spec(spec, run_dir)  # keys from <run_dir>/swing_spec.json
    library = any(key in spec for key in LIBRARY_MODE_KEYS)

    rt.init(spec, run_dir)
    rt.CAPTURES["python"] = {"version": sys.version, "executable": sys.executable}
    rt.CAPTURES["bootstrap_mode"] = "library" if library else "runpy"
    _fake_data.install_socket_guard()
    _fake_data.install_curl_guard()
    if "swing_data" in spec:  # yfinance, Naver/DART HTTP and Reddit/StockTwits urllib fakes
        _fake_swing_data.install(spec, REPO_ROOT / "tests" / "swing_contract" / "fixtures")
    swing_main = REPO_ROOT / "swing_main.py"
    try:
        if library:
            sys.argv = [str(swing_main), *spec["argv"]]
            rt.CAPTURES["argv"] = list(sys.argv)
            _run_library_mode(swing_main, spec)
        else:
            if spec.get("patches"):
                _apply_patches(spec["patches"])
            sys.argv = [str(swing_main), *spec["argv"]]
            rt.CAPTURES["argv"] = list(sys.argv)
            runpy.run_path(str(swing_main), run_name="__main__")
    except SystemExit as exc:
        rt.CAPTURES["exit"] = {"kind": "SystemExit", "code": rt.json_safe(exc.code)}
        raise
    except BaseException as exc:
        rt.CAPTURES["exit"] = {"kind": "exception", "type": type(exc).__name__,
                               "message": str(exc)}
        raise
    else:
        rt.CAPTURES["exit"] = {"kind": "returned"}
    finally:
        if spec.get("probe_yfinance_cache"):  # after main returned: where did the cache go?
            _fake_swing_data.probe_yfinance_cache()
        rt.flush()


if __name__ == "__main__":
    main()
