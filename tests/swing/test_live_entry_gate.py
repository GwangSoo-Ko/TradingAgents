"""Execution-gate codes 1-5 empty ⟺ executable (spec:2103; LE P13, ruling R-44)."""

from __future__ import annotations

import itertools
from datetime import date

import pytest

from tests.swing._llm_states import GOLDEN_NOW
from tradingagents.swing import contract as C
from tradingagents.swing.rules import RULES
from tradingagents.swing.validator import execution_gate_codes

CASES = list(itertools.product(C.LIVE_LEVELS, (False, True), (False, True), (False, True),
                               C.MARKETS))


@pytest.mark.parametrize("live,quant_only,historical,dev,market", CASES)
def test_gate_codes_1_to_5_empty_iff_executable(live, quant_only, historical, dev, market):
    flags = C.RunFlags(live, quant_only=quant_only, historical=historical, dev=dev)
    codes = execution_gate_codes(flags, market, as_of=GOLDEN_NOW, signal_date=date(2026, 9, 17))
    assert ([c for c in codes if c != C.TOO_LATE] == []) == C.is_executable(
        flags, market, RULES.live_markets)


def test_the_case_grid_is_complete():
    assert len(CASES) == 48 and sum(
        C.is_executable(C.RunFlags(lv, quant_only=q, historical=h, dev=d), m, RULES.live_markets)
        for lv, q, h, d, m in CASES) == 2
