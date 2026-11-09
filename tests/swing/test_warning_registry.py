"""Every warning code has a named occurrence-rule test (§5.5, §9 "모든 경고 코드에 발생 규칙
테스트가 있음").

``WARNING_RULE_TESTS`` maps every warning code to the tests that pin when it is raised (since
P3 no code is parked under a later phase: the MANAGE warnings have their rule tests in
``test_manage_rules.py``). The registry is
checked against ``contract.WARNING_CODES`` and against the test files themselves (the function
exists and its source names the code), so adding a warning without a rule test fails here.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pandas as pd

from tests.swing._book_samples import book_json
from tests.swing._fakes import KR_TICKER, kr_breakout_fetchers
from tests.swing_contract.golden import GOLDEN_NOW
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.builder import build_quant

TESTS_DIR = Path(__file__).resolve().parent
LATER_PHASES: tuple[str, ...] = ()
ENTRY_GRAPH_EVIDENCE = "test_entry_graph.py::test_evidence_miss_warns_degrades_and_still_enters"
ENTRY_GRAPH_TIERS = "test_entry_graph.py::test_forced_tier_reasons"

WARNING_RULE_TESTS: dict[str, tuple[str, ...] | str] = {
    C.EARNINGS_DATE_UNKNOWN: ("test_builder.py::test_earnings_unknown_warning",),
    C.SIGNAL_DAY_FLOW_MISSING: ("test_builder.py::test_source_failures_map_to_statuses",),
    C.FLOW_DATA_MISSING: ("test_builder.py::test_source_failures_map_to_statuses",),
    C.HISTORY_ADJUSTED: (
        "test_kr_signals.py::test_tick_history_check",
        "test_warning_registry.py::test_history_adjusted_warning_from_builder",
        "test_kr_bars_build.py::test_history_adjusted_from_a_confirmed_event",
    ),
    C.KR_STATUS_NOT_PIT: ("test_builder.py::test_historical_kr_uses_static_status_only",),
    C.AFTERMARKET_ABOVE_LIMIT: ("test_kr_signals.py::test_microstructure_warnings",),
    C.AFTERMARKET_BELOW_STOP: ("test_kr_signals.py::test_microstructure_warnings",),
    C.STATIC_VI_NEAR: ("test_kr_signals.py::test_microstructure_warnings",),
    C.WARN_DESIGNATION: ("test_builder.py::test_warn_designation_warning",),
    C.CAPABILITY_NOT_DECLARED: ("test_gates.py::test_non_executable_capabilities_warn_once",),
    C.CATALYST_ANALYST_MISS: (ENTRY_GRAPH_EVIDENCE,),
    C.SENTIMENT_ANALYST_MISS: (
        "test_sentiment_wrapper.py::test_free_text_fallback_is_a_miss",
        ENTRY_GRAPH_EVIDENCE,
    ),
    C.DEBATE_INCOMPLETE: (ENTRY_GRAPH_EVIDENCE,),
    C.TIER_REDUCED_REGIME: (
        "test_validator.py::test_reduced_tier_warnings",
        "test_gates.py::test_quant_tier",
    ),
    C.TIER_REDUCED_LONG_TERM: (
        "test_warning_registry.py::test_tier_reduced_long_term_rule",
        ENTRY_GRAPH_TIERS,
    ),
    C.TIER_REDUCED_CRITIC: (ENTRY_GRAPH_TIERS,),
    C.TIER_REDUCED_SETUP_C: (ENTRY_GRAPH_TIERS,),
    C.TIER_REDUCED_CATALYST: (ENTRY_GRAPH_TIERS,),
    C.TIER_REDUCED_EVIDENCE_MISS: (ENTRY_GRAPH_EVIDENCE,),
    C.TIER_REDUCED_EARNINGS_UNKNOWN: ("test_validator.py::test_reduced_tier_warnings",),
    C.TIER_REDUCED_WARN_DESIGNATION: ("test_gates.py::test_quant_tier",),
    C.TIER_REDUCED_PM: (ENTRY_GRAPH_TIERS,),
    C.EVENT_UNAVOIDABLE: ("test_manage_rules.py::test_event_unavoidable_warning_rule",),
    C.DISCLOSURES_UNVERIFIED: ("test_manage_rules.py::test_disclosures_unverified_warning_rule",),
    C.KR_STATUS_UNVERIFIED: ("test_manage_rules.py::test_kr_status_unverified_warning_rule",),
    C.NOTICES_UNVERIFIED: ("test_manage_rules.py::test_notices_unverified_warning_rule",),
    C.CALENDAR_TABLE_EXPIRING: ("test_sessions_bars.py::test_calendar_warnings",),
    C.CALENDAR_TABLE_EXPIRED: ("test_sessions_bars.py::test_calendar_warnings",),
    C.SENTIMENT_NOT_PIT: (
        "test_entry_graph.py::test_dev_and_historical_gates",
        "test_validator_llm.py::test_evidence_warning_rules",
    ),
}


def _registered_entries() -> list[tuple[str, str, str]]:
    return [
        (code, *ref.split("::"))
        for code, refs in WARNING_RULE_TESTS.items()
        if not isinstance(refs, str)
        for ref in refs
    ]


def _functions(filename: str) -> dict[str, str]:
    path = TESTS_DIR / filename
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    return {
        node.name: ast.get_source_segment(source, node) or ""
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }


def test_every_warning_is_registered():
    assert set(WARNING_RULE_TESTS) == set(C.WARNING_CODES)
    for code, refs in WARNING_RULE_TESTS.items():
        if isinstance(refs, str):
            assert refs in LATER_PHASES, code
        else:
            assert refs, code


def test_registered_tests_exist():
    missing = [f"{f}::{name}" for _, f, name in _registered_entries()
               if name not in _functions(f)]
    assert missing == []


def test_registered_tests_name_their_code():
    silent = []
    for code, refs in WARNING_RULE_TESTS.items():
        if isinstance(refs, str):
            continue
        sources = [_functions(f).get(name, "") for f, name in (r.split("::") for r in refs)]
        if not any(code in src for src in sources):
            silent.append(code)
    assert silent == []


def test_history_adjusted_warning_from_builder():
    """Naver not configured (today's rule): an off-tick bar older than the last 20 sessions
    keeps the price verified but warns."""
    base = kr_breakout_fetchers()

    def bars(symbol, *, as_of, market):
        served = base.bars(symbol, as_of=as_of, market=market)
        if symbol != KR_TICKER:
            return served
        frame = served.frame.copy()
        old = frame.index.get_loc(pd.Timestamp("2026-09-17")) - 40
        frame.iloc[old, frame.columns.get_loc("Close")] = 70050.0
        frame.iloc[old, frame.columns.get_loc("Adj Close")] = 70050.0
        return dataclasses.replace(served, frame=frame)

    book = parse_book(book_json(), required=True, now=GOLDEN_NOW).book
    clean = build_quant(KR_TICKER, as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=book, position=None,
                        track_record="", executable=False, fetchers=base)
    adjusted = build_quant(KR_TICKER, as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=book,
                           position=None, track_record="", executable=False,
                           fetchers=dataclasses.replace(base, bars=bars))
    assert C.HISTORY_ADJUSTED not in clean.warnings
    assert C.HISTORY_ADJUSTED in adjusted.warnings
    assert adjusted.kr.price_verified is True  # the recent 20 sessions are still on tick


def test_tier_reduced_long_term_rule():
    """A long-term holding of the ticker reduces the quant tier (§3.12) with its own warning."""
    flags = dict.fromkeys(gates.TIER_FLAG_KEYS, False)
    assert gates.quant_tier(flags) == (C.TIER_STANDARD, ())
    tier, warnings = gates.quant_tier({**flags, "long_term_holding": True})
    assert (tier, warnings) == (C.TIER_REDUCED, (C.TIER_REDUCED_LONG_TERM,))

    book = parse_book(book_json(long_term_tickers=[KR_TICKER]), required=True, now=GOLDEN_NOW).book
    q = build_quant(KR_TICKER, as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=book, position=None,
                    track_record="", executable=False, fetchers=kr_breakout_fetchers())
    assert q.long_term_holding is True
    result = gates.pregate(q, book, C.RunFlags("off", quant_only=True))
    assert result.passed is True
    assert result.flags["long_term_holding"] is True
    assert gates.quant_tier(result.flags) == (C.TIER_REDUCED, (C.TIER_REDUCED_LONG_TERM,))


def test_every_warning_has_a_rule_test():
    """P3 raises the MANAGE warnings (EVENT_UNAVOIDABLE and the three *_UNVERIFIED codes), so no
    code may still be parked under a later phase. Breaks if a warning loses its occurrence-rule
    test (the registry falls back to a phase string)."""
    assert LATER_PHASES == ()
    assert [code for code, refs in WARNING_RULE_TESTS.items() if isinstance(refs, str)] == []
    for code in (C.EVENT_UNAVOIDABLE, C.DISCLOSURES_UNVERIFIED, C.KR_STATUS_UNVERIFIED,
                 C.NOTICES_UNVERIFIED):
        assert all(ref.startswith("test_manage_rules.py::") for ref in WARNING_RULE_TESTS[code])
    assert "test_entry_graph.py::test_forced_tier_reasons" in WARNING_RULE_TESTS[
        C.TIER_REDUCED_LONG_TERM]
