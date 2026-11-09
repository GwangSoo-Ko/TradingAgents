"""P1 final review F1/F2/F3/F5: data defects end as degraded data codes, never a crash or a
market judgment (spec §3.2, §3.10, §8).

Every scenario runs end to end through ``SwingTradingGraph.run_entry`` (quant-only) or
``runner.main`` with in-memory fetchers, so the brief, the Pre-Gate, the report and the store
write are all exercised.
"""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tests.swing._book_samples import book_json
from tests.swing._fakes import (
    KR_INDEX,
    KR_TICKER,
    US_INDEX,
    US_TICKER,
    bars_from,
    kr_basic_payload,
    kr_breakout_fetchers,
    us_breakout_fetchers,
)
from tests.swing._runner_helpers import fixed_clock, payload_of, run, swing_environ
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.dataflows.swing_naver import parse_basic
from tradingagents.swing import contract as C, evaluate, setup as swing_setup
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingRunResult, SwingTradingGraph
from tradingagents.swing.quant import builder, gates
from tradingagents.swing.quant.brief import fmt_price, render_brief
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.store import SwingStore, store_path_for

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
QUANT_ONLY = C.RunFlags("off", quant_only=True)
RUN_ID = "0" * 32
NAN = float("nan")
BOOK = parse_book(book_json(), required=True, now=None).book


def _run(tmp_path: Path, fetchers, ticker: str = KR_TICKER) -> tuple[SwingRunResult, list[dict]]:
    env = {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")}
    cfg = build_swing_config(env, QUANT_ONLY)
    store = SwingStore(store_path_for(Path(cfg["swing_root"]), QUANT_ONLY))
    graph = SwingTradingGraph(cfg, store=store, ops_store=store, clock=lambda: NOW,
                              fetchers=fetchers)
    result = graph.run_entry(ticker, "2026-09-17", as_of=NOW, book=None, flags=QUANT_ONLY,
                             run_id=RUN_ID)
    return result, list(store.iter_records())


def _kr_with(stock: pd.DataFrame | None = None, index: pd.DataFrame | None = None, **overrides):
    frames = {
        KR_TICKER: kr_breakout_frame(with_future=True) if stock is None else stock,
        KR_INDEX: kr_index_frame(with_future=True) if index is None else index,
    }
    return kr_breakout_fetchers(bars=bars_from(frames), **overrides)


def _us_with(stock: pd.DataFrame | None = None, index: pd.DataFrame | None = None):
    frames = {
        US_TICKER: us_breakout_frame(partial_today=True) if stock is None else stock,
        US_INDEX: us_index_frame(partial_today=True) if index is None else index,
    }
    return us_breakout_fetchers(bars=bars_from(frames))


def _set(frame: pd.DataFrame, when: str | int, column: str, value: float) -> pd.DataFrame:
    out = frame.copy()
    if isinstance(when, int):
        out.iloc[when, out.columns.get_loc(column)] = value
    else:
        out.loc[pd.Timestamp(when), column] = value
    return out


def _assert_degraded_no_trade(result: SwingRunResult, records: list[dict], code: str) -> None:
    p = result.payload
    assert (p["action"], p["decided_by"]) == ("NO_TRADE", "PRE_GATE"), p["reason_codes"]
    assert code in p["reason_codes"], p["reason_codes"]
    assert p["degraded"] is True and p["shadow"] is None
    assert [r["claims_key"] for r in records] == [False]  # a re-run recomputes
    assert result.report_path.exists()


# -- F1: KR brief formatting never crashes on a NaN level ---------------------------------------


@pytest.mark.parametrize("value", [NAN, float("inf"), float("-inf")])
@pytest.mark.parametrize("market", [C.MARKET_KR, C.MARKET_US])
def test_fmt_price_renders_non_finite_as_not_available(value, market):
    assert fmt_price(value, market) == "n/a"
    assert fmt_price(None, market) == "—"
    assert fmt_price(Decimal("71200"), C.MARKET_KR) == "71,200"


def test_kr_young_listing_is_data_insufficient_at_rc0(tmp_path, capfd, monkeypatch):
    """200 confirmed sessions (hh250 is NaN): NO_TRADE[DATA_INSUFFICIENT], rc 0, a report."""
    young = kr_breakout_frame(with_future=True).iloc[-206:]
    monkeypatch.setattr(builder, "default_fetchers", lambda: _kr_with(stock=young))
    rc, lines, err = run(capfd, ["entry", "005930.KS", "20260917", "--quant-only"],
                         swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0, err
    assert lines[0] == "SWING_DECISION: NO_TRADE"
    payload = payload_of(lines)
    assert payload["reason_codes"] == ["DATA_INSUFFICIENT"]
    assert payload["decided_by"] == "PRE_GATE" and payload["shadow"] is None
    assert Path(lines[-1].split(": ", 1)[1]).exists()


@pytest.mark.parametrize("column", ["Open", "High", "Low", "Close"])
def test_kr_last_bar_nan_is_bar_nan(tmp_path, column):
    stock = _set(kr_breakout_frame(with_future=True), "2026-09-17", column, NAN)
    result, records = _run(tmp_path, _kr_with(stock=stock))
    _assert_degraded_no_trade(result, records, C.BAR_NAN)
    # An off-grid NaN O/H/L also fails the KR tick-history check: both are degraded data codes.
    assert set(result.payload["reason_codes"]) <= {C.BAR_NAN, C.PRICE_UNVERIFIED}
    digest = records[0]["brief_digest"]["signal_bar"]
    assert digest[{"Open": "o", "High": "h", "Low": "l", "Close": "c"}[column]] is None


def test_kr_one_nan_high_inside_the_history_is_not_a_crash(tmp_path):
    """A partial-NaN High ten sessions back: the brief renders, the plan is a degraded NO_TRADE."""
    stock = _set(kr_breakout_frame(with_future=True), -6 - 10, "High", NAN)
    result, records = _run(tmp_path, _kr_with(stock=stock))
    _assert_degraded_no_trade(result, records, C.DATA_UNAVAILABLE)
    assert C.NO_SETUP not in result.payload["reason_codes"]


def test_a_brief_rendering_error_becomes_quant_error(tmp_path, monkeypatch):
    calls = []

    def broken(q, **kwargs):
        calls.append(q.quant_error)
        raise ValueError("boom")

    monkeypatch.setattr(swing_setup, "render_brief", broken)
    result, records = _run(tmp_path, kr_breakout_fetchers())
    _assert_degraded_no_trade(result, records, C.QUANT_ERROR)
    assert result.payload["reason_codes"] == [C.QUANT_ERROR]
    assert calls == [None]
    state_log = json.loads(result.state_log_path.read_text(encoding="utf-8"))
    assert state_log["swing_quant"]["quant_error"] == "brief: ValueError: boom"
    assert set(state_log["swing_brief"]) == set(C.BRIEF_SECTIONS)
    assert all(text for text in state_log["swing_brief"].values())


# -- F2: a NaN signal bar never reaches the store as NaN ----------------------------------------


@pytest.mark.parametrize("column", ["Close", "High"])
def test_us_last_bar_nan_is_bar_nan_and_stored(tmp_path, column):
    stock = _set(us_breakout_frame(partial_today=True), "2026-09-16", column, NAN)
    result, records = _run(tmp_path, _us_with(stock=stock), ticker=US_TICKER)
    _assert_degraded_no_trade(result, records, C.BAR_NAN)
    digest = records[0]["brief_digest"]["signal_bar"]
    assert digest[{"Close": "c", "High": "h"}[column]] is None
    assert all(v is None or math.isfinite(v) for v in digest.values())


def test_corp_action_check_skips_missing_digest_fields():
    signal = (pd.Timestamp("2026-09-17").date(), Decimal(71200), Decimal(72300),
              Decimal(70100), Decimal(71200))
    digest = {"o": 71200.0, "h": None, "l": 70100.0, "c": None, "v": None}
    assert evaluate._corp_action(signal, digest, C.MARKET_KR) is False
    assert evaluate._corp_action(signal, {**digest, "o": 60000.0}, C.MARKET_KR) is True


# -- F3: KR realtime freshness fails closed without localTradedAt ------------------------------


def _quote_without_traded_at(empty: bool):
    payload = kr_basic_payload()
    if empty:
        payload["localTradedAt"] = ""
    else:
        del payload["localTradedAt"]
    return lambda ticker, as_of: parse_basic("005930", payload)


@pytest.mark.parametrize("empty", [False, True])
def test_kr_realtime_quote_without_traded_at_is_unverified(empty):
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=BOOK, position=None,
                    track_record="", executable=False, realtime=True,
                    fetchers=kr_breakout_fetchers(kr_quote=_quote_without_traded_at(empty)))
    assert q.kr.status_verified is False and q.kr.local_traded_at is None
    result = gates.pregate(q, BOOK, QUANT_ONLY)
    assert C.KR_STATUS_UNVERIFIED in result.codes and result.degraded is True


def test_kr_historical_quote_without_traded_at_is_still_static_status():
    """Historical runs never read localTradedAt (NOT_PIT); the static status still counts."""
    from tradingagents.swing.quant.sessions import historical_as_of

    q = build_quant(KR_TICKER, as_of=historical_as_of(NOW.date()), mode=C.MODE_ENTRY, book=None,
                    position=None, track_record="", executable=False, realtime=False,
                    fetchers=kr_breakout_fetchers(kr_quote=_quote_without_traded_at(False)))
    assert q.kr.status_verified is True
    assert C.KR_STATUS_UNVERIFIED not in gates.pregate(q, None, QUANT_ONLY).codes


def test_kr_missing_traded_at_with_a_stale_index_never_builds_a_menu(tmp_path):
    index = kr_index_frame(with_future=True)
    index = index.drop(pd.Timestamp("2026-09-17"))
    result, records = _run(
        tmp_path, _kr_with(index=index, kr_quote=_quote_without_traded_at(False))
    )
    _assert_degraded_no_trade(result, records, C.KR_STATUS_UNVERIFIED)
    assert records[0]["bracket_for_eval"] is None


# -- F5: unevaluable inputs are DATA_UNAVAILABLE (degraded), not NO_SETUP / ILLIQUID ------------


def test_us_last_bar_nan_adj_close_is_data_unavailable(tmp_path):
    stock = _set(us_breakout_frame(partial_today=True), "2026-09-16", "Adj Close", NAN)
    result, records = _run(tmp_path, _us_with(stock=stock), ticker=US_TICKER)
    _assert_degraded_no_trade(result, records, C.DATA_UNAVAILABLE)
    assert result.payload["reason_codes"] == [C.DATA_UNAVAILABLE]


def test_old_nan_index_close_is_data_unavailable(tmp_path):
    index = _set(us_index_frame(partial_today=True), 100, "Close", NAN)
    result, records = _run(tmp_path, _us_with(index=index), ticker=US_TICKER)
    _assert_degraded_no_trade(result, records, C.DATA_UNAVAILABLE)
    assert result.payload["reason_codes"] == [C.DATA_UNAVAILABLE]


def test_recent_nan_volume_is_data_unavailable_not_illiquid(tmp_path):
    stock = _set(us_breakout_frame(partial_today=True), -1 - 5, "Volume", NAN)
    result, records = _run(tmp_path, _us_with(stock=stock), ticker=US_TICKER)
    _assert_degraded_no_trade(result, records, C.DATA_UNAVAILABLE)
    assert C.ILLIQUID not in result.payload["reason_codes"]


def test_kr_prev_close_nan_is_a_data_code_not_quant_error(tmp_path):
    """N1: a NaN D-1 close is DATA_UNAVAILABLE + PRICE_UNVERIFIED (degraded), never QUANT_ERROR."""
    stock = _set(kr_breakout_frame(with_future=True), "2026-09-16", "Close", NAN)
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=_kr_with(stock=stock))
    assert q.quant_error is None
    assert q.data.unevaluable == ("prev_close", "liquidity")
    assert q.kr.crosscheck_detail == "YAHOO_CLOSE_NAN 2026-09-16"
    assert q.kr.price_verified is False
    assert q.limits == {"day1_upper": 92500, "day1_lower": 49900, "locked": False}
    result = gates.pregate(q, None, QUANT_ONLY)
    assert result.codes == ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED") and result.degraded is True
    assert "DATA_UNAVAILABLE: indicator inputs — not finite: prev_close, liquidity" in (
        render_brief(q)["data_status"]
    )
    run_result, records = _run(tmp_path, _kr_with(stock=stock))
    _assert_degraded_no_trade(run_result, records, C.DATA_UNAVAILABLE)
    assert run_result.payload["reason_codes"] == ["DATA_UNAVAILABLE", "PRICE_UNVERIFIED"]
    assert run_result.payload["decided_by"] == "PRE_GATE"
    assert records[0]["claims_key"] is False


@pytest.mark.parametrize(
    ("column", "codes"),
    [
        pytest.param("Open", ("PRICE_UNVERIFIED",), id="open"),
        pytest.param("High", ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED"), id="high"),
        pytest.param("Low", ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED"), id="low"),
        pytest.param("Close", ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED"), id="close"),
        pytest.param("Adj Close", ("DATA_UNAVAILABLE",), id="adjusted"),
        pytest.param("Volume", ("DATA_UNAVAILABLE",), id="volume"),
    ],
)
def test_kr_prev_bar_nan_is_never_quant_error(column, codes):
    """Every NaN D-1 input ends as a degraded data code (backlog N1, P1 F5 intent)."""
    stock = _set(kr_breakout_frame(with_future=True), "2026-09-16", column, NAN)
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=_kr_with(stock=stock))
    assert q.quant_error is None
    result = gates.pregate(q, None, QUANT_ONLY)
    assert result.codes == codes and result.degraded is True


@pytest.mark.parametrize("value", [float("inf"), float("-inf")], ids=["inf", "-inf"])
def test_kr_prev_close_infinite_is_a_data_code_not_quant_error(tmp_path, value):
    """Final review M8: N1 covers every non-finite D-1 close, not only NaN -- an infinite one
    is DATA_UNAVAILABLE + PRICE_UNVERIFIED (degraded, unclaimed), never QUANT_ERROR. Break:
    test only ``math.isnan`` -- ``ticks.D`` raises on the infinite close."""
    stock = _set(kr_breakout_frame(with_future=True), "2026-09-16", "Close", value)
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=_kr_with(stock=stock))
    assert q.quant_error is None, q.quant_error
    assert "prev_close" in q.data.unevaluable
    assert q.kr.crosscheck_detail == "YAHOO_CLOSE_NAN 2026-09-16"
    assert q.limits == {"day1_upper": 92500, "day1_lower": 49900, "locked": False}
    result = gates.pregate(q, None, QUANT_ONLY)
    assert result.codes == ("DATA_UNAVAILABLE", "PRICE_UNVERIFIED") and result.degraded is True
    run_result, records = _run(tmp_path, _kr_with(stock=stock))
    _assert_degraded_no_trade(run_result, records, C.DATA_UNAVAILABLE)
    assert records[0]["claims_key"] is False


@pytest.mark.parametrize("value", [float("inf"), float("-inf")], ids=["inf", "-inf"])
def test_kr_signal_close_infinite_is_never_quant_error(value):
    """Final review M8: an infinite D close is a degraded data code as well (the setup inputs
    are not finite), never QUANT_ERROR: no limits, no menu."""
    stock = _set(kr_breakout_frame(with_future=True), "2026-09-17", "Close", value)
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=_kr_with(stock=stock))
    assert q.quant_error is None, q.quant_error
    assert q.data.unevaluable == ("setup_inputs",) and q.menu is None
    assert q.limits == {"day1_upper": None, "day1_lower": None, "locked": False}
    result = gates.pregate(q, None, QUANT_ONLY)
    assert result.codes == ("DATA_UNAVAILABLE",) and result.degraded is True


@pytest.mark.parametrize("back", [5, 15])
def test_kr_zero_adj_close_in_the_return_window_stays_a_surge(back):
    """Final fix wave residual: a zero Adj Close ``back`` sessions before the signal makes that
    return +inf, which still fires the investment-warning proxy (ALERT_DESIGNATED) as in P1.
    Break: test ``math.isfinite`` for the returns -- the proxy turns None and no gate fires."""
    frame = kr_breakout_frame(with_future=True)
    dates = list(frame.index)
    when = dates[dates.index(pd.Timestamp("2026-09-17")) - back]
    stock = _set(frame, when.strftime("%Y-%m-%d"), "Adj Close", 0.0)
    q = build_quant(KR_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, fetchers=_kr_with(stock=stock))
    assert q.quant_error is None, q.quant_error
    assert q.surge_proxy is True
    assert C.ALERT_DESIGNATED in gates.pregate(q, None, QUANT_ONLY).codes


def test_unevaluable_inputs_are_named_in_the_brief():
    stock = _set(us_breakout_frame(partial_today=True), "2026-09-16", "Adj Close", NAN)
    q = build_quant(US_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, realtime=True,
                    fetchers=_us_with(stock=stock))
    assert q.quant_error is None
    assert q.data.unevaluable == ("relative_strength",)
    assert q.setups is None and q.menu is None
    brief = render_brief(q)
    assert "DATA_UNAVAILABLE: indicator inputs — not finite: relative_strength" in brief[
        "data_status"]


def test_pregate_non_finite_liquidity_is_a_data_code():
    q = build_quant(US_TICKER, as_of=NOW, mode=C.MODE_ENTRY, book=None, position=None,
                    track_record="", executable=False, realtime=True,
                    fetchers=us_breakout_fetchers())
    assert gates.pregate(q, None, QUANT_ONLY).codes == ()
    for liquidity in (None, {**q.liquidity, "adv20_value": NAN}):
        result = gates.pregate(dataclasses.replace(q, liquidity=liquidity), None, QUANT_ONLY)
        assert result.codes == (C.DATA_UNAVAILABLE,) and result.degraded is True
    low = dataclasses.replace(q, liquidity={**q.liquidity, "adv20_value": 1.0})
    assert gates.pregate(low, None, QUANT_ONLY).codes == (C.ILLIQUID,)
    flagged = dataclasses.replace(q, data=dataclasses.replace(q.data, unevaluable=("regime",)))
    result = gates.pregate(flagged, None, QUANT_ONLY)
    assert result.codes == (C.DATA_UNAVAILABLE,) and result.degraded is True
