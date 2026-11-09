"""US historical ENTRY expects the last confirmed index session (spec §3.2, §6.6; ruling R-30,
critic C23).

The US weekday rule knows the NYSE holidays of 2026-2027 only, so a historical ENTRY on an older
date expected a session on a holiday (Labor Day 2025-09-01) and failed DATA_STALE. A historical
US ENTRY now expects the last session of the confirmed index frame at ``as_of``; US MANAGE and
every realtime build keep the weekday rule. Break: apply the index rule to MANAGE or realtime,
or drop it from historical ENTRY.
"""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from tests.swing._fakes import US_INDEX, US_TICKER, bars_from, us_breakout_fetchers
from tests.swing._llm_states import GOLDEN_NOW
from tests.swing._manage_samples import us_position_state
from tests.swing._synthetic import us_breakout_frame, us_index_frame
from tradingagents.swing import contract as C
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.quant.types import QuantSnapshot

LABOR_DAY_2025 = pd.Timestamp("2025-09-01")
ACME_NO_LABOR = us_breakout_frame(partial_today=True).drop(LABOR_DAY_2025)
SPY_NO_LABOR = us_index_frame(partial_today=True).drop(LABOR_DAY_2025)
HISTORICAL = C.RunFlags(C.LIVE_OFF, historical=True)


def _no_labor_day() -> QuantFetchers:
    return us_breakout_fetchers(bars=bars_from({US_TICKER: ACME_NO_LABOR,
                                                US_INDEX: SPY_NO_LABOR}))


def _entry(fetchers: QuantFetchers, as_of: datetime, *, realtime: bool = False) -> QuantSnapshot:
    return build_quant(US_TICKER, as_of=as_of, mode=C.MODE_ENTRY, book=None, position=None,
                       track_record="", executable=False, fetchers=fetchers, realtime=realtime)


def test_historical_us_entry_expects_the_index_session():
    q = _entry(_no_labor_day(), historical_as_of(date(2025, 9, 2)))
    assert (q.data.expected_last_session, q.data.stale, q.signal_date) == (
        "2025-08-29", False, "2025-08-29")
    assert gates.pregate(q, None, HISTORICAL).codes == (C.DATA_INSUFFICIENT,)
    # the fake SPY trades on Labor Day 2026, so the index rule expects that session (the
    # weekday rule with the NYSE table said 2026-09-04)
    q = _entry(us_breakout_fetchers(), historical_as_of(date(2026, 9, 8)))
    assert (q.data.expected_last_session, q.data.stale) == ("2026-09-07", False)


def test_us_manage_keeps_the_weekday_rule():
    q = build_quant(US_TICKER, as_of=datetime.fromisoformat("2025-09-02T23:00:00+09:00"),
                    mode=C.MODE_MANAGE, book=None, position=us_position_state(),
                    track_record="", executable=False, fetchers=_no_labor_day(), realtime=True)
    assert q.quant_error is None
    assert (q.data.expected_last_session, q.data.stale) == ("2025-09-01", True)


def test_2026_historical_cells_are_unchanged():
    q = _entry(us_breakout_fetchers(), historical_as_of(date(2026, 9, 17)))
    assert (q.data.expected_last_session, q.data.stale) == ("2026-09-16", False)
    q = _entry(us_breakout_fetchers(), GOLDEN_NOW, realtime=True)
    assert (q.data.expected_last_session, q.data.stale) == ("2026-09-16", False)
