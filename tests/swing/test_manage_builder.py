"""The quant builder in manage mode (spec §3.14, rulings R-16, R-18, R-24, R-31)."""

from __future__ import annotations

import copy
import json

from tests.swing._fakes import FetchLog, dart_list_payload, kr_breakout_fetchers
from tests.swing._llm_states import BOOK, GOLDEN_NOW, KR_ENTER_PLAN_ID
from tests.swing._manage_samples import (
    KR_LOWER_LIMIT_N3,
    N3,
    N3_MANAGE_FACTS,
    US_NOISY_CLOSE,
    kr_enter_plan,
    kr_manage_fetchers,
    kr_position_state,
    locked_limit_down_fetchers,
    manage_snapshot,
    us_manage_snapshot,
    us_noisy_close_fetchers,
)
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.swing import contract as C
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.types import QuantSnapshot

MANAGE_KR_SOURCES = {**dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK), "news": C.SRC_NOT_USED}
MANAGE_FETCHES = ["benchmark", "bars", "bars", "kr_quote", "kr_flow", "kr_notices",
                  "dart_disclosures", "dart_filings"]


def _b_list(*items: tuple[str, str, str]) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(list(items)))),
                    detail="", pages_fetched=1)


def test_manage_snapshot_facts_on_the_n3_night():
    log = FetchLog(calls=[])
    q = manage_snapshot(fetchers=kr_manage_fetchers(log))
    assert q.signal_date == N3 and q.quant_error is None
    assert q.manage == N3_MANAGE_FACTS
    assert q.sources == MANAGE_KR_SOURCES and q.news_text == "" and q.warnings == ()
    assert (q.data.stale, q.data.bar_nan, q.data.expected_last_session) == (False, False, N3)
    assert q.kr.local_traded_at == "2026-09-22T20:00:00+09:00"  # the night's own quote (R-65)
    assert (q.kr.price_verified, q.kr.trade_stop_name, q.kr.tradable_status) == (
        True, "TRADING", "tradable")
    assert q.company_name == "삼성전자" and q.menu is None and q.setups is None
    assert q.brief_digest["signal_bar"] == {"o": 74900.0, "h": 77500.0, "l": 74500.0,
                                            "c": 77200.0, "v": 700000}
    assert q.market_ref["last_close"] == 77200
    assert log.names() == MANAGE_FETCHES


def test_manage_snapshot_round_trips_through_json():
    """Ruling R-18: the manage facts are JSON-native (lists, never tuples)."""
    q = manage_snapshot()
    state = json.loads(C.canonical_json(q.to_state()))
    assert state["manage"] == N3_MANAGE_FACTS
    assert QuantSnapshot.from_state(state) == q


def test_entry_snapshot_only_gains_the_raw_status_fields():
    log = FetchLog(calls=[])
    q = build_quant("005930.KS", as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=BOOK.book,
                    position=None, track_record="", executable=False,
                    fetchers=kr_breakout_fetchers(log))
    assert q.manage is None
    assert (q.kr.trade_stop_name, q.kr.tradable_status) == ("TRADING", "tradable")
    assert "kr_news" in log.names() and q.sources["news"] == C.SRC_OK
    state = q.to_state()
    del state["manage"], state["kr"]["trade_stop_name"], state["kr"]["tradable_status"]
    old = QuantSnapshot.from_state(state)  # a P2 state log still reads back
    assert (old.manage, old.kr.trade_stop_name, old.kr.tradable_status) == (None, None, None)


def test_a_quote_without_local_traded_at_uses_the_index_session():
    q = manage_snapshot(fetchers=kr_manage_fetchers(drop_basic=("localTradedAt",)))
    assert q.kr.status_verified is False
    assert q.data.expected_last_session == N3 and q.data.stale is False


def test_a_bad_entry_plan_is_quant_error_before_any_fetch():
    plan = copy.deepcopy(kr_enter_plan())
    plan["sizing"]["risk_per_share"] = 2420
    log = FetchLog(calls=[])
    q = manage_snapshot(position=kr_position_state(plan=plan), fetchers=kr_manage_fetchers(log))
    assert q.quant_error == (
        f"ValueError: entry plan {KR_ENTER_PLAN_ID}: R - (limit - stop) = 220 != c_ceil 219")
    assert q.manage is None and log.names() == []
    assert q.sources == dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED)


def test_manage_reads_no_news_and_no_us_identity():
    q = us_manage_snapshot()
    assert q.signal_date == "2026-09-16"
    assert q.sources == {**dict.fromkeys(C.SOURCE_KEYS, C.SRC_OUT_OF_SCOPE), "bars": C.SRC_OK,
                         "index_bars": C.SRC_OK, "earnings": C.SRC_OK, "news": C.SRC_NOT_USED}
    assert q.company_name is None and q.instrument_quote_type is None and q.news_text == ""
    assert q.manage["sessions_held"] == 1 and q.manage["close"] == 120.0
    assert (q.manage["c_ceil"], q.manage["risk_per_share"]) == (0.13, 3.78)
    assert (q.manage["open_r"], q.manage["to_target_r"]) == (-0.9471, 3.0423)
    assert q.manage["events"][0]["reaction_date"] == "2026-10-30"
    assert q.manage["event_candidate"] is None


def test_a_filing_after_the_entry_reaches_the_manage_snapshot():
    """Rulings R-19/R-20: a DART B filing posted after the entry run reaches the manage facts."""
    landmine = kr_manage_fetchers(dart_disclosures=lambda t, a: _b_list(("20260921", "유상증자결정", "")))
    q = manage_snapshot(fetchers=landmine)
    assert q.manage is not None and q.kr.landmine_recent == ("유상증자결정",)
    split = kr_manage_fetchers(dart_disclosures=lambda t, a: _b_list(("20260921", "주식분할결정", "")))
    q = manage_snapshot(fetchers=split)
    assert q.manage is not None and q.kr.corp_action_recent == ("주식분할결정",)


def test_an_unreadable_i_list_is_earnings_unknown():
    def down(ticker, as_of):
        raise RuntimeError("dart down")

    q = manage_snapshot(fetchers=kr_manage_fetchers(dart_filings=down))
    assert q.earnings_unknown is True and C.EARNINGS_DATE_UNKNOWN in q.warnings
    assert q.sources["earnings"] == C.SRC_UNAVAILABLE and q.sources["dart"] == C.SRC_UNAVAILABLE
    assert q.manage["events"] == [] and q.manage["event_candidate"] is None


def test_a_float32_us_close_is_snapped_to_the_tick():
    """Ruling R-26: Yahoo's float32 US close is put on the tick grid before any compare."""
    assert US_NOISY_CLOSE != 119.8
    q = us_manage_snapshot(fetchers=us_noisy_close_fetchers(), current_stop=119.8)
    assert (q.manage["close"], q.market_ref["last_close"]) == (119.8, 119.8)


def test_a_locked_limit_down_bar_verifies_only_with_volume():
    """spec:1286 / ruling R-19: a limit-down lock that traded verifies; a zero-volume bar
    (a halt) does not, so the precheck reviews it instead of forcing (P3-06)."""
    traded = manage_snapshot(fetchers=locked_limit_down_fetchers(500000))
    assert (traded.manage["close"], traded.kr.price_verified) == (float(KR_LOWER_LIMIT_N3), True)
    frozen = manage_snapshot(fetchers=locked_limit_down_fetchers(0))
    assert (frozen.kr.price_verified, frozen.zero_volume_last_bar) == (False, True)


def test_an_odd_average_fill_is_computed_as_is():
    """Ruling R-30: an off-tick avg_fill_price is taken as the book states it."""
    q = manage_snapshot(position=kr_position_state(avg_fill_price=72550))
    assert (q.manage["open_r"], q.manage["mfe_r"], q.manage["mae_r"]) == (1.8317, 1.9558, -0.1939)
