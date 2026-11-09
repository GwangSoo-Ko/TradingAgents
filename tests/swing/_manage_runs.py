"""Store-backed MANAGE runs (P3-10, ruling R-51): claim the real KR ENTER through
``SwingTradingGraph.run_entry`` (LIVE=entry, the scripted model), or append the synthetic US
ENTER, then run ``SwingTradingGraph.run_manage`` for one night with the swing roots under a test
directory -- the same calls the runner makes after its entry-plan lookup.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import kr_breakout_fetchers, us_breakout_fetchers
from tests.swing._llm_states import BOOK, GOLDEN_NOW, KR_ENTER_PLAN_ID, OFF_FLAGS
from tests.swing._manage_samples import (
    KR_POSITION_ID,
    KR_TICKER,
    N3,
    US_ENTER_PLAN_ID,
    US_POSITION_ID,
    US_TICKER,
    kr_manage_fetchers,
    manage_book_json,
    night_as_of,
    us_book_json,
    us_enter_plan,
)
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingRunResult, SwingTradingGraph
from tradingagents.swing.quant.builder import QuantFetchers
from tradingagents.swing.store import (
    StoreKey,
    SwingStore,
    operational_store_path,
    plan_record,
    store_path_for,
)

SEED_RUN_ID = "5eed" * 8
MANAGE_RUN_ID = "3a9e" * 8
# SWING_STATS.llm of a fresh manage run: the manage cap, no request (rulings R-17, R-33)
MANAGE_LLM_STATS = {"requests": 0, "misses": [], "cap": 6, "by_role": {}, "input_tokens": 0,
                    "output_tokens": 0}


def swing_env(root: Path) -> dict[str, str]:
    """The swing roots of one test directory (results and cache under ``root``)."""
    return {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}


def ops_store(root: Path) -> SwingStore:
    return SwingStore(operational_store_path(root / "results" / "swing"))


def seed_kr_entry(monkeypatch: Any, root: Path, *, live: str = C.LIVE_ENTRY,
                  roles: dict = ENTER_ROLES, plan_id: str = KR_ENTER_PLAN_ID) -> dict:
    """Claim the KR ENTER of 2026-09-17 in ``root``'s operational store (the real one unless
    ``roles`` script another night, then ``plan_id`` names it); its record."""
    install_fake_llm(monkeypatch, roles)
    flags = C.RunFlags(live)
    store = ops_store(root)
    graph = SwingTradingGraph(build_swing_config(swing_env(root), flags), store=store,
                              ops_store=store, clock=lambda: GOLDEN_NOW,
                              fetchers=kr_breakout_fetchers())
    result = graph.run_entry(KR_TICKER, "2026-09-17", as_of=GOLDEN_NOW, book=BOOK, flags=flags,
                             run_id=SEED_RUN_ID)
    assert result.payload["plan_id"] == plan_id, result.payload["plan_id"]
    return store.entry_plan(plan_id)


def seed_us_enter(root: Path) -> dict:
    """Append the synthetic US ENTER (ruling R-09) as a claimed standard ENTER; its record."""
    payload = us_enter_plan()
    store = ops_store(root)
    record = plan_record(
        key=StoreKey(US_TICKER, payload["signal_date"], C.MODE_ENTRY, C.VARIANT_STANDARD),
        payload=payload, claims_key=True, run_id=SEED_RUN_ID,
        created_at=datetime.fromisoformat("2026-09-15T23:00:00+09:00"),
        report_path=root / "seed" / "complete_report.md", eval_source=C.EVAL_ENTER)
    assert store.append_plan(record) is True
    return store.entry_plan(US_ENTER_PLAN_ID)


def manage_graph(root: Path, *, flags: C.RunFlags = OFF_FLAGS, clock_iso: str,
                 fetchers: QuantFetchers | None = None) -> SwingTradingGraph:
    """The graph the runner builds for a manage request in ``root`` (store by ``flags``)."""
    cfg = build_swing_config(swing_env(root), flags)
    swing_root = Path(cfg["swing_root"])
    moment = datetime.fromisoformat(clock_iso)
    return SwingTradingGraph(cfg, store=SwingStore(store_path_for(swing_root, flags)),
                             ops_store=SwingStore(operational_store_path(swing_root)),
                             clock=lambda: moment, fetchers=fetchers or kr_manage_fetchers())


def run_kr_manage(root: Path, night: str = N3, *, flags: C.RunFlags = OFF_FLAGS,
                  fetchers: QuantFetchers | None = None, book_json: str | None = None,
                  clock_iso: str | None = None, trade_date: str | None = None,
                  run_id: str = MANAGE_RUN_ID, graph: SwingTradingGraph | None = None,
                  ) -> SwingRunResult:
    """One KR manage run of ``swp-0002`` on ``night`` after the runner's lookup (one view)."""
    clock_iso = clock_iso or night_as_of(night).isoformat()
    graph = graph or manage_graph(root, flags=flags, clock_iso=clock_iso, fetchers=fetchers)
    view = ops_store(root).view()
    return graph.run_manage(
        KR_TICKER, trade_date or night, KR_POSITION_ID, as_of=datetime.fromisoformat(clock_iso),
        book=parse_book(book_json or manage_book_json(night), required=True, now=None),
        flags=flags, run_id=run_id, entry_record=view.entry_plan(KR_ENTER_PLAN_ID), ops_view=view)


def run_us_manage(root: Path, *, run_id: str = MANAGE_RUN_ID) -> SwingRunResult:
    """The ACME manage run at 2026-09-17 23:00 KST after ``seed_us_enter``."""
    clock_iso = "2026-09-17T23:00:00+09:00"
    graph = manage_graph(root, clock_iso=clock_iso, fetchers=us_breakout_fetchers())
    view = ops_store(root).view()
    return graph.run_manage(
        US_TICKER, "2026-09-17", US_POSITION_ID, as_of=datetime.fromisoformat(clock_iso),
        book=parse_book(us_book_json(), required=True, now=None), flags=OFF_FLAGS, run_id=run_id,
        entry_record=view.entry_plan(US_ENTER_PLAN_ID), ops_view=view)
