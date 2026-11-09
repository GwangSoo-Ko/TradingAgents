"""In-process helpers for the swing backtest tests (spec §6.6; rulings R-68, R-72).

``run_bt`` runs ``backtest.run_swing_backtest`` on the in-memory fakes with a fixed clock and a
results/cache layout under ``tmp_path``; ``StubSources`` is the P4A-11 sources object (its
``fetchers()`` returns the given ``QuantFetchers`` unchanged and it records the engine's
``prefetch`` / ``retry_failed`` calls); the ``*_lines`` readers return a run's store records and
ledger lines in file order.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from tests.swing._fakes import offline_fetchers
from tradingagents.swing import contract as C
from tradingagents.swing.backtest import (
    CELLS_FILENAME,
    RUN_STORE_FILENAME,
    BacktestRequest,
    BacktestResult,
    CellRef,
    read_cells,
    run_swing_backtest,
)
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.quant.builder import QuantFetchers
from tradingagents.swing.store import SwingStore

BT_RUN_ID = "b7" * 16
BT_CLOCK = "2026-09-28T09:00:00+09:00"


class StubSources:
    """``backtest.BacktestSourcesLike`` over fixed fetchers: no memo, no request counters."""

    def __init__(self, fetchers: QuantFetchers) -> None:
        self._fetchers = fetchers
        self.prefetched: list[tuple[str, date, date]] = []
        self.retries = 0

    def fetchers(self) -> QuantFetchers:
        return self._fetchers

    def prefetch(self, ticker: str, *, first: date, last: date) -> None:
        self.prefetched.append((ticker, first, last))

    def retry_failed(self) -> None:
        self.retries += 1

    def stats(self) -> dict[str, int]:
        return {}


def bt_cfg(tmp_path: Path) -> dict:
    """The runner's swing config for results/cache under ``tmp_path`` (historical flags)."""
    environ = {C.ENV_RESULTS_DIR: str(tmp_path / "results"),
               C.ENV_CACHE_DIR: str(tmp_path / "cache")}
    return build_swing_config(environ, C.RunFlags(C.LIVE_OFF, historical=True))


def run_bt(
    tmp_path: Path,
    tickers: Sequence[str],
    start: str,
    end: str,
    *,
    llm: bool = False,
    clock_iso: str = BT_CLOCK,
    fetchers: QuantFetchers | None = None,
    sources: Any = None,
    run_id: str = BT_RUN_ID,
    trace: int = 0,
    arm: Callable[[str, CellRef | None], None] | None = None,
) -> BacktestResult:
    """One backtest run (tickers sorted, ISO dates) at the fixed clock ``clock_iso``."""
    request = BacktestRequest(tuple(sorted(tickers)), date.fromisoformat(start),
                              date.fromisoformat(end), llm)
    moment = datetime.fromisoformat(clock_iso)
    return run_swing_backtest(
        request,
        cfg=bt_cfg(tmp_path),
        clock=lambda: moment,
        run_id=run_id,
        sources=sources if sources is not None else StubSources(fetchers or offline_fetchers()),
        trace=trace,
        arm=arm,
    )


def _records(result: BacktestResult) -> list[dict]:
    return list(SwingStore(result.run_dir / RUN_STORE_FILENAME).iter_records())


def plan_lines(result: BacktestResult) -> list[dict]:
    """The run store's plan records in file order."""
    return [r for r in _records(result) if r.get("type") == C.RECORD_PLAN]


def outcome_lines(result: BacktestResult) -> list[dict]:
    """The run store's outcome records in file order."""
    return [r for r in _records(result) if r.get("type") == C.RECORD_OUTCOME]


def ledger_lines(result: BacktestResult) -> list[dict]:
    """The run's ``cells.jsonl`` records in file order."""
    return read_cells(result.run_dir / CELLS_FILENAME)
