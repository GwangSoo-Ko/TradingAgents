"""F1: the signal-day KR bar must lie inside the KRX daily band of the previous close (spec §3.2,
§3.8, §3.10; rulings R-12 … R-14, R-17, R-91; controller C-2, C-12).

The band is ``krx_daily_limits(Close(prev(D)))`` widened by ``RULES.kr_crosscheck_tol_ticks``
(1) ticks each way, and below by at least one tick of the base (C-12: the lower edge is
``min(tick_down^t(lower), lower - tick_size(base))``). ENTRY checks D's Open, High, Low and
Close, MANAGE D's Close only; a price outside it is ``PRICE_UNVERIFIED`` (crosscheck detail
``OUT_OF_BAND`` when nothing else failed). ENTRY gets a degraded, unclaimed NO_TRADE; after this
task a MANAGE night whose close is out of band is the verification-first ``REVIEW
[PRICE_UNVERIFIED]`` (C-3's forced rules are P4A-04).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from tests.swing._band_samples import all_four, bogus_bar_fetchers
from tests.swing._fakes import KR_INDEX, KR_TICKER, bars_from, kr_breakout_fetchers
from tests.swing._llm_states import (
    GOLDEN_NOW,
    KR_HIGH_OUT_OF_BAND_NO_TRADE_PLAN_ID,
    KR_MANAGE_BAND_REVIEW_PLAN_ID,
    KR_MANAGE_HOLD_PLAN_ID,
    KR_OUT_OF_BAND_NO_TRADE_PLAN_ID,
    OFF_FLAGS,
)
from tests.swing._manage_runs import ops_store, run_kr_manage, seed_kr_entry
from tests.swing._manage_samples import (
    N3,
    kr_manage_fetchers,
    kr_position_state,
    manage_snapshot,
    night_as_of,
)
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tests.swing.test_limits_published import F1_LOWER_CROSSING_RANGES
from tradingagents.dataflows.config import run_config
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import brief, gates, ticks
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.store import SwingStore, store_path_for

D = Decimal
QUANT_ONLY = C.RunFlags(C.LIVE_OFF, quant_only=True)
ALL = ("open", "high", "low", "close")
PU, LL, NS = C.PRICE_UNVERIFIED, C.LIMIT_LOCKED, C.NO_SETUP
# (base, lower, upper, lowest accepted, highest accepted, just below, just above), t = 1; the
# lowest accepted price is min(tick_down(lower), lower - tick_size(base)) (C-12)
BAND_EDGES = (
    (74800, 52400, 97200, 52300, 97300, 52200, 97400),
    (80000, 56000, 104000, 55900, 104100, 55800, 104200),
    (71200, 49900, 92500, 49800, 92600, 49750, 92700),
    (2000, 1400, 2600, 1395, 2605, 1394, 2610),
    (272000, 190500, 353500, 190000, 354000, 189900, 354500),
)
# C-12 pins, one base per range where the lower limit sits in a finer tick band than the base:
# (base, lower limit, the draft lower limit ceil_tick(0.7 x base), lower - tick_size(base), the
# next tick below it)
C12_BASES = (
    (20150, 14150, 14110, 14100, 14090),
    (201500, 141500, 141100, 141000, 140900),
    (2015, 1415, 1411, 1410, 1409),
)
# the F1 ENTRY matrix: 2026-09-17 realtime build, the D-bar edit -> (in_band, out_of_band,
# price_verified, crosscheck_detail, Pre-Gate codes, degraded)
ENTRY_MATRIX = (
    ({}, (True, (), True, "OK", (), False)),
    (all_four(40000), (False, ALL, False, "OUT_OF_BAND", (PU, LL, NS), True)),
    ({"High": 95000}, (False, ("high",), False, "OUT_OF_BAND", (PU, NS), True)),
    ({"Low": 40000}, (False, ("low",), False, "OUT_OF_BAND", (PU, NS), True)),
    ({"Open": 95000, "High": 95000}, (False, ("open", "high"), False, "OUT_OF_BAND", (PU, NS),
                                      True)),
    (all_four(772000), (False, ALL, False, "OUT_OF_BAND", (PU, C.ALERT_DESIGNATED, LL, NS),
                        True)),
    (all_four(92500), (True, (), True, "OK", (LL, NS), False)),
    (all_four(92600), (True, (), True, "OK", (LL, NS), False)),
    (all_four(92700), (False, ALL, False, "OUT_OF_BAND", (PU, LL, NS), True)),
)


def _entry(fetchers: QuantFetchers, as_of=GOLDEN_NOW) -> QuantSnapshot:
    return build_quant(KR_TICKER, as_of=as_of, mode=C.MODE_ENTRY, book=None, position=None,
                       track_record="", executable=False, fetchers=fetchers, realtime=True)


def _band(q: QuantSnapshot) -> tuple:
    return (q.kr.in_band, q.kr.out_of_band, q.kr.price_verified, q.kr.crosscheck_detail)


def _manage_records(root: Path) -> list[dict]:
    return [r for r in ops_store(root).iter_records()
            if r.get("type") == "plan" and r["key"]["mode"] == C.MODE_MANAGE]


def test_in_daily_band_edges():
    for base, lower, upper, lo, hi, below, above in BAND_EDGES:
        assert ticks.krx_daily_limits(D(base)) == (D(lower), D(upper))
        assert ticks.in_daily_band(lo, base, 1) and ticks.in_daily_band(hi, base, 1), base
        assert not ticks.in_daily_band(below, base, 1), base
        assert not ticks.in_daily_band(above, base, 1), base
    assert ticks.in_daily_band(1, 1, 1) and ticks.in_daily_band(2, 1, 1)  # no tick below 1
    assert not ticks.in_daily_band(3, 1, 1) and not ticks.in_daily_band(0.5, 1, 1)
    # t = 0 keeps the base tick below (C-12) and no tick above; t = 2 reaches past it below
    assert ticks.in_daily_band(52300, 74800, 0) and not ticks.in_daily_band(52200, 74800, 0)
    assert ticks.in_daily_band(97200, 74800, 0) and not ticks.in_daily_band(97300, 74800, 0)
    assert ticks.in_daily_band(52200, 74800, 2) and not ticks.in_daily_band(52100, 74800, 2)
    for bad in (float("nan"), float("inf"), float("-inf"), 0, -5, 0.5, "abc"):
        assert ticks.in_daily_band(bad, 74800, 1) is False, bad


@pytest.mark.parametrize(("base", "lower", "draft", "lowest", "below"), C12_BASES,
                         ids=("20150", "201500", "2015"))
def test_both_formulas_limit_down_closes_are_in_band(base, lower, draft, lowest, below):
    """C-12: where the lower limit sits in a finer tick band than the base, the draft formula's
    limit-down close lies 2-4 lower ticks under ours and below the old t-tick edge
    ``tick_down(lower)``; the base tick keeps both formulas' limit-down closes in band."""
    assert ticks.krx_daily_limits(D(base))[0] == D(lower)
    assert ticks.ceil_tick(D(base) * D("0.7"), C.MARKET_KR) == D(draft)
    assert ticks.tick_down(D(lower), C.MARKET_KR) > D(draft)  # the t-tick edge alone refuses it
    for close in (lower, draft, lowest):
        assert ticks.in_daily_band(close, base, 1), close
    assert not ticks.in_daily_band(below, base, 1)


ENTRY_MATRIX_IDS = ("golden", "all-40000", "high-95000", "low-40000", "open-high-95000",
                    "all-772000", "all-92500", "all-92600", "all-92700")


@pytest.mark.parametrize(("edit", "expected"), ENTRY_MATRIX, ids=ENTRY_MATRIX_IDS)
def test_entry_band_matrix(edit, expected):
    q = _entry(bogus_bar_fetchers("2026-09-17", edit))
    gate = gates.pregate(q, None, OFF_FLAGS)
    assert (*_band(q), gate.codes, gate.degraded) == expected


def _quant_only_graph(tmp_path: Path, fetchers: QuantFetchers) -> tuple[SwingTradingGraph, dict]:
    env = {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")}
    cfg = build_swing_config(env, QUANT_ONLY)
    store = SwingStore(store_path_for(Path(cfg["swing_root"]), QUANT_ONLY))
    return SwingTradingGraph(cfg, store=store, ops_store=store, clock=lambda: GOLDEN_NOW,
                             fetchers=fetchers), cfg


@pytest.mark.parametrize(("edit", "codes", "plan_id"), [
    (all_four(40000), ["PRICE_UNVERIFIED", "LIMIT_LOCKED", "NO_SETUP"],
     KR_OUT_OF_BAND_NO_TRADE_PLAN_ID),
    ({"High": 95000}, ["PRICE_UNVERIFIED", "NO_SETUP"], KR_HIGH_OUT_OF_BAND_NO_TRADE_PLAN_ID),
], ids=("all-four-40000", "high-95000"))
def test_entry_out_of_band_bar_is_a_degraded_unclaimed_no_trade(tmp_path, edit, codes, plan_id):
    graph, cfg = _quant_only_graph(tmp_path, bogus_bar_fetchers("2026-09-17", edit))
    with run_config(cfg):
        result = graph.run_entry(KR_TICKER, "2026-09-17", as_of=GOLDEN_NOW, book=None,
                                 flags=QUANT_ONLY, run_id="c" * 32)
    p = result.payload
    assert (p["action"], p["decided_by"], p["reason_codes"], p["degraded"]) == (
        "NO_TRADE", "PRE_GATE", codes, True)
    assert p["plan_id"] == plan_id
    assert [r["claims_key"] for r in graph.store.iter_records()] == [False]


def test_brief_names_the_out_of_band_prices():
    lines = brief.render_brief(_entry(bogus_bar_fetchers("2026-09-17", all_four(40000))))[
        "data_status"].splitlines()
    cross = "UNVERIFIED: KR delayed cross-check — OUT_OF_BAND (5 pairs)"
    band = ("UNVERIFIED: KR signal-bar price band — open, high, low, close outside the KRX "
            "daily limits of the previous close")
    assert lines[lines.index(cross) + 1] == band
    golden = brief.render_brief(_entry(kr_breakout_fetchers()))["data_status"]
    assert "KR delayed cross-check: verified (5 pairs; signal-day flow row present)" in golden
    assert "signal-bar price band" not in golden


def test_manage_checks_the_close_only():
    fetchers = bogus_bar_fetchers(N3, {"High": 97400})
    assert _band(manage_snapshot(N3, fetchers=fetchers)) == (True, (), True, "OK")
    q = _entry(fetchers, as_of=night_as_of(N3))
    assert _band(q) == (False, ("high",), False, "OUT_OF_BAND")
    assert gates.pregate(q, None, OFF_FLAGS).codes == ("PRICE_UNVERIFIED", "NO_SETUP")


def test_band_edges_of_the_first_and_non_finite_sessions():
    stock = kr_breakout_frame(with_future=True)
    one_row = stock[stock.index == "2026-09-17"]
    q = _entry(kr_breakout_fetchers(bars=bars_from({KR_TICKER: one_row,
                                                    KR_INDEX: kr_index_frame(with_future=True)})))
    assert _band(q) == (True, (), False, "TOO_FEW_PAIRS") and q.quant_error is None
    assert gates.pregate(q, None, OFF_FLAGS).codes == ("DATA_INSUFFICIENT", "PRICE_UNVERIFIED")
    q = _entry(bogus_bar_fetchers("2026-09-16", {"Close": float("nan")}))
    assert _band(q) == (None, (), False, "YAHOO_CLOSE_NAN 2026-09-16")
    assert q.data.unevaluable == ("prev_close", "relative_strength", "liquidity")
    assert gates.pregate(q, None, OFF_FLAGS).codes == ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED")


@pytest.mark.parametrize("x", (1, 40000, 52200, 97400, 772000, 52300, 52400))
def test_manage_out_of_band_close_is_a_review(tmp_path, monkeypatch, x):
    """Out of band (base 74,800: accepted [52,300, 97,300]) -> REVIEW; the in-band edge 52,300
    and the lower limit 52,400 itself stay a verified, claimed STOP_BREACHED EXIT."""
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=bogus_bar_fetchers(
        N3, all_four(x), volume=1_000_000)).payload
    claims = [r["claims_key"] for r in _manage_records(tmp_path)]
    if x in (52300, 52400):
        assert (p["action"], p["reason_codes"], p["forced_by"], p["degraded"], claims) == (
            "EXIT", ["STOP_BREACHED"], "STOP_BREACHED", False, [True])
        return
    assert (p["action"], p["reason_codes"], p["forced_by"], p["degraded"]) == (
        "REVIEW", ["PRICE_UNVERIFIED"], None, True)
    assert p["plan_id"] == KR_MANAGE_BAND_REVIEW_PLAN_ID
    assert claims == [False]


def test_a_band_review_reruns_with_true_bars(tmp_path, monkeypatch):
    seed_kr_entry(monkeypatch, tmp_path)
    first = run_kr_manage(tmp_path, N3, fetchers=bogus_bar_fetchers(N3, all_four(40000),
                                                                     volume=1_000_000))
    assert first.payload["action"] == "REVIEW"
    again = run_kr_manage(tmp_path, N3, fetchers=kr_manage_fetchers(), run_id="b" * 32)
    p = again.payload
    assert (p["action"], p["reason_codes"], p["plan_id"], again.replayed) == (
        "HOLD", ["NO_CHANGE"], KR_MANAGE_HOLD_PLAN_ID, False)
    assert [r["claims_key"] for r in _manage_records(tmp_path)] == [False, True]


def test_kr_facts_state_round_trip_reads_old_states():
    q = _entry(bogus_bar_fetchers("2026-09-17", all_four(40000)))
    state = q.to_state()
    assert QuantSnapshot.from_state(state).kr.out_of_band == ALL
    old = {**state, "kr": {k: v for k, v in state["kr"].items()
                           if k not in ("in_band", "out_of_band")}}
    kr = QuantSnapshot.from_state(old).kr
    assert (kr.in_band, kr.out_of_band) == (None, ())


def test_a_non_positive_signal_bar_price_is_a_quant_error():
    """Spec §3.2: a D-bar price of 0 fails the existing tick check before the band test, so
    the build is a ``QUANT_ERROR`` in ENTRY and MANAGE alike (as before P4A: no forced rule
    runs); a NaN price is ``BAR_NAN`` with ``PRICE_UNVERIFIED`` (the tick history fails)."""
    q = _entry(bogus_bar_fetchers("2026-09-17", {"Open": 0}))
    assert q.quant_error.startswith("ValueError: price must be > 0")
    assert gates.pregate(q, None, OFF_FLAGS).codes == (C.QUANT_ERROR,)
    m = manage_snapshot(N3, fetchers=bogus_bar_fetchers(N3, {"Close": 0}))
    assert m.quant_error.startswith("ValueError: price must be > 0")
    pre = gates.manage_precheck(m, kr_position_state(N3)).to_state()
    assert (pre["verified"], pre["codes"], pre["forced_by"]) == (False, [C.QUANT_ERROR], None)
    nan = _entry(bogus_bar_fetchers("2026-09-17", {"Open": float("nan")}))
    assert (nan.quant_error, nan.kr.crosscheck_detail) == (None, "RECENT_OFF_TICK")
    assert gates.pregate(nan, None, OFF_FLAGS).codes == (C.BAR_NAN, PU)


def test_f1_lower_crossing_ranges_are_where_the_naive_lower_limit_needs_the_base_tick():
    """Spec §3.2, C-12: over every on-tick base 1,000 … 700,000 the draft lower limit
    ``ceil_tick(0.7 x base)`` is inside the F1 band; it lies below the t-tick edge
    ``tick_down(lower)`` alone exactly at the 306 bases of the three ranges the published KRX
    pairs must cover (``test_limits_published``), where the base tick holds it. The draft upper
    limit ``floor_tick(1.3 x base)`` is always in band."""
    below_t_edge, count, base = [], 0, D(1000)
    while base <= 700000:
        count += 1
        draft = ticks.ceil_tick(base * D("0.7"), C.MARKET_KR)
        assert ticks.in_daily_band(draft, base, 1), base
        if draft < ticks.tick_down(ticks.krx_daily_limits(base)[0], C.MARKET_KR):
            below_t_edge.append(int(base))
        assert ticks.in_daily_band(ticks.floor_tick(base * D("1.3"), C.MARKET_KR), base, 1)
        base = ticks.tick_up(base, C.MARKET_KR)
    assert (count, len(below_t_edge)) == (6001, 306)
    assert all(any(lo <= b <= hi for lo, hi in F1_LOWER_CROSSING_RANGES) for b in below_t_edge)
    inside = [[b for b in below_t_edge if lo <= b <= hi] for lo, hi in F1_LOWER_CROSSING_RANGES]
    assert [(min(bases), max(bases)) for bases in inside] == list(F1_LOWER_CROSSING_RANGES)
