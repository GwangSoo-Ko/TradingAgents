"""Stored-plan samples for the bar-walk evaluator and settle tests (P1-19/P1-20/P1-22), and
the store parse counter of the F7 tests (P2-01).

The KR bracket is the quant-only B1 of the KR breakout scenario exactly as the validator
emits it (``tests/swing/test_validator.py::GOLDEN_SHADOW``) minus ``pm_decision``; the digest
is the builder's ``brief_digest`` of the 2026-09-17 signal bar of ``kr_breakout_frame()``
(``tests/swing/test_builder.py::test_kr_breakout_snapshot``).
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from tests.swing_contract.golden import GOLDEN_NOW, GOLDEN_RUN_ID
from tradingagents.swing import contract as C
from tradingagents.swing.store import StoreKey, SwingStore, plan_record

KR_PLAN_ID = "sw1-00000000000000a1"
US_PLAN_ID = "sw1-00000000000000b1"
REPORT_PATH = "/swing-tests/reports/005930.KS_20260917_230000_entry/complete_report.md"

KR_SHADOW_BRACKET: dict[str, Any] = {
    "bracket_id": "B1",
    "setup": "BREAKOUT",
    "entry": {
        "kind": "BUY_STOP_LIMIT",
        "trigger_price": 72400,
        "limit_price": 73000,
        "cancel_if_open_above": 73000,
        "cancel_if_open_at_or_below": 70800,
        "valid_sessions": 1,
        "arm_rule": "AFTER_OFFICIAL_OPEN",
    },
    "stop": {"price": 70800, "basis": "ATR_1_0", "atr_multiple": 1.0,
             "execution": "MARKET_ON_TOUCH_REGULAR"},
    "target": {"price": 80300, "basis": "HORIZON_CAP"},
    "exit_rules": {
        "time_stop_sessions": 5,
        "time_exit_execution": "CLOSING_AUCTION",
        "exit_before": None,
        "exit_before_reason": None,
        "invalidation_close_below": 71700,
        "min_hold_sessions": 2,
    },
    "sizing": {
        "tier": "standard",
        "risk_bps_of_sleeve": 50,
        "max_position_bps_of_sleeve": 2000,
        "max_adv_participation_bps": 100,
        "risk_per_share": 2419,
        "cost_bps_roundtrip": 30,
    },
    "rr_net": 2.92,
}

KR_SIGNAL_DIGEST: dict[str, Any] = {
    "signal_bar": {"o": 71200.0, "h": 72300.0, "l": 70100.0, "c": 71200.0, "v": 580000},
    "atr14": 2200.0,
    "regime_gate": "OPEN",
    "setups": ["BREAKOUT"],
    "rs_state": "NEUTRAL",
}

US_SHADOW_BRACKET: dict[str, Any] = {
    "bracket_id": "B1",
    "setup": "BREAKOUT",
    "entry": {
        "kind": "BUY_STOP_LIMIT",
        "trigger_price": 121.11,
        "limit_price": 121.77,
        "cancel_if_open_above": 121.77,
        "cancel_if_open_at_or_below": 119.57,
        "valid_sessions": 1,
        "arm_rule": "AFTER_OFFICIAL_OPEN",
    },
    "stop": {"price": 119.57, "basis": "ATR_1_0", "atr_multiple": 1.0,
             "execution": "MARKET_ON_TOUCH_REGULAR"},
    "target": {"price": 129.14, "basis": "HORIZON_CAP"},
    "exit_rules": {
        "time_stop_sessions": 5,
        "time_exit_execution": "CLOSING_AUCTION",
        "exit_before": None,
        "exit_before_reason": None,
        "invalidation_close_below": 120.55,
        "min_hold_sessions": 2,
    },
    "sizing": {
        "tier": "standard",
        "risk_bps_of_sleeve": 50,
        "max_position_bps_of_sleeve": 2000,
        "max_adv_participation_bps": 100,
        "risk_per_share": 2.33,
        "cost_bps_roundtrip": 10,
    },
    "rr_net": 3.1,
}

US_SIGNAL_DIGEST: dict[str, Any] = {
    "signal_bar": {"o": 120.0, "h": 121.1, "l": 118.9, "c": 120.0, "v": 2500000},
    "atr14": 2.2,
    "regime_gate": "OPEN",
    "setups": ["BREAKOUT"],
    "rs_state": "STRONG",
}

# simulate_plan(kr_shadow_record(), kr_breakout_frame(with_future=True),
#               kr_index_frame(with_future=True), as_of=2026-09-25 21:30 KST).to_state()
KR_TARGET_GOLDEN: dict[str, Any] = {
    "status": "SETTLED",
    "exit_class": "TARGET",
    "fill_date": "2026-09-18",
    "fill_price": 72500,
    "exit_date": "2026-09-23",
    "exit_price": 80300,
    "planned_r": 3.1339,
    "realized_r": 3.9505,
    "mae_r": -0.1732,
    "mfe_r": 3.1339,
    "sessions_held": 4,
    "bench_ret": 0.0008,
    "alpha": 0.1068,
    "ambiguous": False,
    "conservative_r": 3.1339,
    "detail": "",
}


def _merged(base: Mapping[str, Any], overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    out = copy.deepcopy(dict(base))
    for key, value in (overrides or {}).items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


def shadow_record(
    *,
    ticker: str,
    signal_date: str,
    trade_date: str,
    plan_id: str,
    bracket: Mapping[str, Any],
    digest: Mapping[str, Any] | None,
    variant: str = C.VARIANT_QUANT_ONLY,
) -> dict[str, Any]:
    """A claiming SHADOW plan record shaped exactly like ``SwingTradingGraph.run_entry`` writes."""
    key = StoreKey(ticker, signal_date, C.MODE_ENTRY, variant)
    payload = {
        "plan_id": plan_id,
        "ticker": ticker,
        "market": C.market_of(ticker),
        "trade_date": trade_date,
        "signal_date": signal_date,
        "action": C.ACTION_NO_TRADE,
    }
    return plan_record(
        key=key,
        payload=payload,
        claims_key=True,
        run_id=GOLDEN_RUN_ID,
        created_at=GOLDEN_NOW,
        report_path=REPORT_PATH,
        bracket_for_eval=copy.deepcopy(dict(bracket)),
        eval_source=C.EVAL_SHADOW,
        brief_digest=None if digest is None else copy.deepcopy(dict(digest)),
    )


def kr_shadow_record(
    *,
    bracket_overrides: Mapping[str, Any] | None = None,
    digest: Mapping[str, Any] | None = KR_SIGNAL_DIGEST,
    ticker: str = "005930.KS",
    plan_id: str = KR_PLAN_ID,
) -> dict[str, Any]:
    return shadow_record(
        ticker=ticker,
        signal_date="2026-09-17",
        trade_date="2026-09-17",
        plan_id=plan_id,
        bracket=_merged(KR_SHADOW_BRACKET, bracket_overrides),
        digest=digest,
    )


def us_shadow_record(*, bracket_overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return shadow_record(
        ticker="ACME",
        signal_date="2026-09-16",
        trade_date="2026-09-17",
        plan_id=US_PLAN_ID,
        bracket=_merged(US_SHADOW_BRACKET, bracket_overrides),
        digest=US_SIGNAL_DIGEST,
    )


@dataclass
class ParseCount:
    """Records ``SwingStore._parse`` yielded since ``count_store_parses`` installed the wrap."""

    records: int = 0


def count_store_parses(monkeypatch: pytest.MonkeyPatch) -> ParseCount:
    """Wrap ``SwingStore._parse`` class-wide; the returned counter counts every record it yields.

    Every store read (``iter_records``, ``view``, the tail re-check under the lock) goes through
    ``_parse``, so the count is the number of store lines parsed (F7: once per line per run).
    """
    count = ParseCount()
    real = SwingStore._parse

    def counting(self: SwingStore, lines: Iterable[str]) -> Iterator[dict]:
        for record in real(self, lines):
            count.records += 1
            yield record

    monkeypatch.setattr(SwingStore, "_parse", counting)
    return count
