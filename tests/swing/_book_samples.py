"""The §5.8 example book (2026-09-17 Thu night, the KR batch), shared by swing tests."""

from __future__ import annotations

import copy
import json
from typing import Any

EXAMPLE_BOOK: dict[str, Any] = {
    "schema_version": 1,
    "as_of": "2026-09-17T22:58:00+09:00",
    "sleeve": {"max_positions": 5, "open_risk_bps": 120, "max_heat_bps": 300,
               "sub_ledger_enforced": True},
    "capabilities": {"entry_kinds": ["BUY_STOP_LIMIT", "LIMIT"], "intraday_stop": True,
                     "exit_at_close": True},
    "long_term_tickers": ["000660.KS"],
    "positions": [{
        "position_id": "swp-0001", "ticker": "247540.KQ", "entry_plan_id": "sw1-3f2a0c9d11e4b7a2",
        "fill_date": "2026-09-14", "avg_fill_price": 118800, "current_stop": 112100,
        "remaining_pct_of_initial": 100, "partial_taken": False, "sessions_held": 4,
        "exit_before": None, "status": "OPEN",
    }],
    "working_entries": [],
}


def book_dict(**overrides: Any) -> dict[str, Any]:
    """A deep copy of EXAMPLE_BOOK; a dict override merges into a dict value, others replace."""
    book = copy.deepcopy(EXAMPLE_BOOK)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(book.get(key), dict):
            book[key] = {**book[key], **copy.deepcopy(value)}
        else:
            book[key] = copy.deepcopy(value)
    return book


def position(**overrides: Any) -> dict[str, Any]:
    """The example position with field overrides."""
    return {**copy.deepcopy(EXAMPLE_BOOK["positions"][0]), **overrides}


def book_json(**overrides: Any) -> str:
    """``json.dumps`` of ``book_dict(**overrides)`` (default separators, ensure_ascii=False)."""
    return json.dumps(book_dict(**overrides), ensure_ascii=False)
