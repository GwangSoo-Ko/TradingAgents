"""P1-14: quant builder with injected fetchers (spec §3.1–§3.13)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance

from tests.swing import _fakes
from tests.swing._book_samples import book_json
from tests.swing._fakes import FetchLog, kr_breakout_fetchers, us_breakout_fetchers
from tests.swing._synthetic import (
    append_rows,
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.dataflows import swing_bars, swing_dart, swing_naver, swing_yahoo
from tradingagents.dataflows.config import run_config
from tradingagents.dataflows.errors import VendorOutOfScopeError
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.dataflows.swing_naver import NoticeList, parse_notices, parse_trend
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.quant import builder, gates, sessions
from tradingagents.swing.quant.brief import render_brief
from tradingagents.swing.quant.builder import build_quant, peek_signal_date, source_call
from tradingagents.swing.quant.types import QuantSnapshot

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
BOOK = parse_book(book_json(), required=True, now=None).book


def _kr(**overrides) -> QuantSnapshot:
    return build_quant(
        "005930.KS",
        as_of=overrides.pop("as_of", GOLDEN_NOW),
        mode=C.MODE_ENTRY,
        book=overrides.pop("book", BOOK),
        position=None,
        track_record="T",
        executable=overrides.pop("executable", False),
        realtime=overrides.pop("realtime", True),
        fetchers=kr_breakout_fetchers(overrides.pop("log", None), **overrides),
    )


def test_a_volume_profile_error_is_not_a_quant_error(monkeypatch):
    def broken(frame):
        raise ValueError("boom")

    monkeypatch.setattr(builder.indicators, "volume_profile", broken)
    q = _kr()
    assert q.quant_error is None and q.volume_profile is None
    assert "pre-signal volume vs ADV20 shares: n/a" in render_brief(q)["trend_rs"].splitlines()


def test_kr_breakout_snapshot():
    q = _kr()
    assert q.quant_error is None
    assert q.sources == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)
    assert q.signal_date == "2026-09-17"
    assert q.data.stale is False and q.data.bar_nan is False and q.data.history_sessions == 300
    assert q.data.expected_last_session == "2026-09-17"
    assert q.levels["atr14"] == 2200.0
    assert q.volume_profile["prior_vs_adv20"] == [1.0] * 5
    assert q.volume_profile["up_down_ratio"] is None
    assert q.regime["gate"] == C.GATE_OPEN and q.rs["state"] == C.RS_NEUTRAL
    assert [s["kind"] for s in q.setups] == [C.SETUP_BREAKOUT]
    assert [b["bracket_id"] for b in q.menu] == ["B1", "B2"]
    assert [(b["stop"], b["target"], b["rr_net"]) for b in q.menu] == [
        (70800, 80300, 2.92),
        (69700, 80300, 2.01),
    ]
    assert q.market_ref == {
        "last_close": 71200,
        "atr14": 2200.0,
        "adv20_shares": 580000,
        "adv20_value": 41296000000.0,
        "tick_size": 100.0,
        "day1_upper": 92500,
        "day1_lower": 49900,
        "after_market_price": 71400,
        "price_basis": "NOMINAL",
    }
    assert q.warnings == ()
    assert q.earnings_unknown is False and q.event_too_close is False
    assert q.exit_before_by_ts == {"5": {"exit_before": None, "reason": None}}
    assert q.entry_kinds == ("BUY_STOP_LIMIT", "LIMIT")
    assert q.company_name == "삼성전자"
    assert q.kr.price_verified is True and q.kr.crosscheck_pairs == 5
    assert q.limits == {"day1_upper": 92500, "day1_lower": 49900, "locked": False}
    assert q.brief_digest == {
        "signal_bar": {"o": 71200.0, "h": 72300.0, "l": 70100.0, "c": 71200.0, "v": 580000},
        "atr14": 2200.0,
        "regime_gate": "OPEN",
        "setups": ["BREAKOUT"],
        "rs_state": "NEUTRAL",
    }
    assert q.news_text.startswith("- 2026-09-17 15:30 KST | 연합뉴스 | 삼성전자, 신규 라인 가동")
    assert gates.pregate(q, BOOK, C.RunFlags("off", quant_only=True)).passed is True


def test_us_breakout_snapshot():
    q = build_quant(
        "ACME",
        as_of=GOLDEN_NOW,
        mode=C.MODE_ENTRY,
        book=BOOK,
        position=None,
        track_record="T",
        executable=False,
        fetchers=us_breakout_fetchers(),
    )
    assert q.signal_date == "2026-09-16"
    assert q.sources == {
        "bars": "OK",
        "index_bars": "OK",
        "kr_quote": "OUT_OF_SCOPE",
        "kr_flow": "OUT_OF_SCOPE",
        "kr_notices": "OUT_OF_SCOPE",
        "dart": "OUT_OF_SCOPE",
        "news": "OK",
        "earnings": "OK",
    }
    assert q.kr is None and q.instrument_quote_type == "EQUITY" and q.company_name == "Acme Corp"
    assert [(b["bracket_id"], b["stop"], b["target"], b["risk_per_share"]) for b in q.menu] == [
        ("B1", 119.57, 129.14, 2.33),
        ("B2", 118.47, 129.14, 3.43),
        ("B3", 118.46, 129.14, 3.44),
    ]
    assert q.market_ref["last_close"] == 120.0 and q.market_ref["atr14"] == 2.2
    assert q.market_ref["tick_size"] == 0.01
    assert q.market_ref["day1_upper"] is None and q.market_ref["day1_lower"] is None
    assert q.events[0]["reaction_date"] == "2026-10-30" and q.earnings_unknown is False
    assert q.exit_before_by_ts == {"5": {"exit_before": None, "reason": None}}


def test_source_failures_map_to_statuses():
    def boom(*args, **kwargs):
        raise RuntimeError("down")

    q = _kr(kr_notices=boom)
    assert q.sources["kr_notices"] == C.SRC_UNAVAILABLE
    q = _kr(kr_notices=lambda t, a: NoticeList(notices=(), complete=False, pages_fetched=3))
    assert q.sources["kr_notices"] == C.SRC_PARTIAL
    q = _kr(
        dart_disclosures=lambda t, a: DartList(
            status="PARTIAL", filings=(), detail="", pages_fetched=5
        )
    )
    assert q.sources["dart"] == C.SRC_PARTIAL and q.sources["earnings"] == C.SRC_OK
    q = _kr(kr_flow=boom)
    assert q.sources["kr_flow"] == C.SRC_UNAVAILABLE
    assert C.FLOW_DATA_MISSING in q.warnings
    stock = kr_breakout_frame(with_future=True)

    def flow_without_d(ticker, as_of):
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(_fakes.kr_trend_payload(stock, bizdate=bizdate, include_d=False), as_of)

    q = _kr(kr_flow=flow_without_d)
    assert q.warnings == (C.SIGNAL_DAY_FLOW_MISSING,)
    assert q.kr.price_verified is True and q.kr.crosscheck_pairs == 4


def test_d_row_placeholder_close_pair_keeps_kr_flow_and_price_check():
    """2026-11-09 22:30 KST, the first realtime lane: every trend payload's D row had flows and
    a ``"-"`` close pair, the whole source was dropped as UNAVAILABLE and every KR entry went
    PRICE_UNVERIFIED on a 0-pair cross-check. Now the D row gives no pair, nothing else."""
    stock = kr_breakout_frame(with_future=True)

    def flow_d_placeholder(ticker, as_of):
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        payload = _fakes.kr_trend_payload(stock, bizdate=bizdate)
        payload[0] = {**payload[0], "closePrice": "-", "compareToPreviousClosePrice": "-"}
        return parse_trend(payload, as_of)

    q = _kr(kr_flow=flow_d_placeholder)
    assert q.sources["kr_flow"] == C.SRC_OK
    assert q.warnings == ()
    assert q.kr.price_verified is True and q.kr.crosscheck_pairs == 4
    assert q.kr.flow is not None and q.kr.flow["d_row_present"] is True
    assert gates.pregate(q, BOOK, C.RunFlags("off", quant_only=True)).passed is True


def test_budget_exhaustion_marks_remaining_sources_unavailable():
    log = FetchLog()

    def monotonic() -> float:
        return 1000.0 if log.names().count("bars") >= 2 else 0.0

    q = _kr(log=log, monotonic=monotonic)
    assert q.sources["bars"] == C.SRC_OK and q.sources["index_bars"] == C.SRC_OK
    assert all(
        q.sources[k] == C.SRC_UNAVAILABLE for k in C.SOURCE_KEYS if k not in ("bars", "index_bars")
    )
    assert log.names() == ["benchmark", "bars", "bars"]
    assert q.source_detail == {  # P1-26: every source past the deadline says why
        k: "budget" for k in C.SOURCE_KEYS if k not in ("bars", "index_bars")
    }
    assert source_call(lambda: 1, deadline=10.0, monotonic=lambda: 11.0) == (
        C.SRC_UNAVAILABLE,
        None,
        "budget",
    )


def test_source_call_statuses():
    def out_of_scope():
        raise VendorOutOfScopeError("AAPL")

    def broken():
        raise ValueError("bad")

    assert source_call(lambda x: x + 1, 1, deadline=10.0, monotonic=lambda: 0.0) == (
        C.SRC_OK,
        2,
        "",
    )
    assert source_call(out_of_scope, deadline=10.0, monotonic=lambda: 0.0) == (
        C.SRC_OUT_OF_SCOPE,
        None,
        "out_of_scope",
    )
    assert source_call(broken, deadline=10.0, monotonic=lambda: 0.0) == (
        C.SRC_UNAVAILABLE,
        None,
        "ValueError",
    )


def test_historical_kr_uses_static_status_only():
    q = _kr(as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST), realtime=False, book=None)
    assert q.sources["kr_quote"] == C.SRC_NOT_PIT
    assert q.warnings == (C.KR_STATUS_NOT_PIT,)
    assert q.kr.status_verified is True and q.kr.unsupported_instrument is False
    assert q.kr.after_market_price is None and q.kr.halted is None and q.kr.local_traded_at is None
    assert q.market_ref["after_market_price"] is None
    assert q.data.expected_last_session == "2026-09-17"
    assert (
        gates.pregate(q, None, C.RunFlags("off", quant_only=True, historical=True)).passed is True
    )


def test_missing_bars_fall_back_to_weekday_signal():
    def no_bars(symbol, *, as_of, market):
        raise RuntimeError("yahoo down")

    q = _kr(bars=no_bars)
    assert q.data.stock_ok is False and q.data.index_ok is False
    assert q.sources["bars"] == q.sources["index_bars"] == C.SRC_UNAVAILABLE
    assert q.signal_date == "2026-09-17"
    assert q.setups is None and q.menu is None and q.levels is None and q.market_ref is None
    assert gates.pregate(q, BOOK, C.RunFlags("off", quant_only=True)).codes[0] == C.DATA_UNAVAILABLE


def test_internal_error_is_quant_error(monkeypatch):
    def broken(*args, **kwargs):
        raise ZeroDivisionError("boom")

    monkeypatch.setattr(builder.setups, "detect_setups", broken)
    q = _kr()
    assert q.quant_error == "ZeroDivisionError: boom"
    assert q.sources["bars"] == C.SRC_OK and q.levels is not None
    assert C.QUANT_ERROR in gates.pregate(q, BOOK, C.RunFlags("off", quant_only=True)).codes


def test_peek_signal_date():
    assert (
        peek_signal_date("005930.KS", as_of=GOLDEN_NOW, fetchers=kr_breakout_fetchers())
        == "2026-09-17"
    )

    def no_bars(symbol, *, as_of, market):
        raise RuntimeError("down")

    assert (
        peek_signal_date("005930.KS", as_of=GOLDEN_NOW, fetchers=kr_breakout_fetchers(bars=no_bars))
        == "2026-09-17"
    )
    assert (
        peek_signal_date("ACME", as_of=GOLDEN_NOW, fetchers=us_breakout_fetchers()) == "2026-09-16"
    )
    log = FetchLog()
    peek_signal_date("005930.KS", as_of=GOLDEN_NOW, fetchers=kr_breakout_fetchers(log))
    assert log.names() == ["bars"]


def test_executable_uses_book_entry_kinds():
    book = parse_book(
        book_json(
            capabilities={
                "entry_kinds": ["BUY_STOP_LIMIT"],
                "intraday_stop": True,
                "exit_at_close": True,
            }
        ),
        required=True,
        now=None,
    ).book
    assert _kr(book=book, executable=True).entry_kinds == ("BUY_STOP_LIMIT",)
    assert _kr(book=book, executable=False).entry_kinds == ("BUY_STOP_LIMIT", "LIMIT")


def test_warn_designation_warning():
    notices = parse_notices(
        _fakes.kr_disclosure_payload([("2026-09-10T17:00:00", "투자주의종목 지정")])
    )
    q = _kr(
        kr_notices=lambda t, a: NoticeList(notices=tuple(notices), complete=True, pages_fetched=1)
    )
    assert C.WARN_DESIGNATION in q.warnings and q.kr.warn_designation is True
    assert q.kr.notices[0]["class"] == "WARN"
    result = gates.pregate(q, BOOK, C.RunFlags("off", quant_only=True))
    assert result.passed is True and result.flags["warn_designation"] is True


def test_earnings_unknown_warning():
    def boom(*args, **kwargs):
        raise RuntimeError("yahoo down")

    q = build_quant(
        "ACME",
        as_of=GOLDEN_NOW,
        mode=C.MODE_ENTRY,
        book=BOOK,
        position=None,
        track_record="T",
        executable=False,
        fetchers=us_breakout_fetchers(us_earnings=boom),
    )
    assert q.sources["earnings"] == C.SRC_UNAVAILABLE and q.earnings_unknown is True
    assert C.EARNINGS_DATE_UNKNOWN in q.warnings
    old = DartList(
        status="OK",
        filings=tuple(
            parse_list(
                _fakes.dart_list_payload(
                    [("20260410", "연결재무제표기준영업(잠정)실적(공정공시)", "")]
                )
            )
        ),
        detail="",
        pages_fetched=1,
    )
    q = _kr(dart_filings=lambda t, a: old)
    assert q.earnings_unknown is True and C.EARNINGS_DATE_UNKNOWN in q.warnings


def test_us_last_close_is_snapped_to_the_tick_grid():
    frame = us_breakout_frame(partial_today=True)
    frame.loc[frame.index[-2], "Close"] = 120.00000457763672  # float32 noise on the signal bar
    q = build_quant(
        "ACME",
        as_of=GOLDEN_NOW,
        mode=C.MODE_ENTRY,
        book=BOOK,
        position=None,
        track_record="T",
        executable=False,
        fetchers=us_breakout_fetchers(
            bars=_fakes.bars_from({"ACME": frame, "SPY": us_index_frame(partial_today=True)})
        ),
    )
    assert q.quant_error is None and q.market_ref["last_close"] == 120.0


def test_default_fetchers_pass_rules_values(monkeypatch, tmp_path):
    calls: dict[str, tuple] = {}

    def recorder(name):
        def fn(*args, **kwargs):
            calls[name] = (args, kwargs)
            return name

        return fn

    monkeypatch.setattr(builder, "get_news", SimpleNamespace(func=recorder("get_news")))
    for module, attr in (
        (swing_bars, "load_swing_bars"),
        (swing_naver, "get_kr_quote_status"),
        (swing_naver, "get_kr_investor_flow"),
        (swing_naver, "get_kr_exchange_notices"),
        (swing_naver, "fetch_kr_news"),
        (swing_dart, "get_disclosures"),
        (swing_dart, "get_exchange_filings"),
        (swing_yahoo, "get_us_earnings"),
    ):
        monkeypatch.setattr(module, attr, recorder(attr))
    f = builder.default_fetchers()
    with run_config({"data_cache_dir": str(tmp_path)}):
        f.bars("005930.KS", as_of=GOLDEN_NOW, market="KR")
        f.kr_quote("005930.KS", GOLDEN_NOW)
        f.kr_flow("005930.KS", GOLDEN_NOW)
        f.kr_notices("005930.KS", GOLDEN_NOW)
        f.kr_news("005930.KS", GOLDEN_NOW - timedelta(days=7), GOLDEN_NOW)
        f.dart_disclosures("005930.KS", GOLDEN_NOW)
        f.dart_filings("005930.KS", GOLDEN_NOW)
        f.us_earnings("ACME", GOLDEN_NOW)
        f.us_news("ACME", date(2026, 9, 10), date(2026, 9, 17))
        assert f.benchmark("005930.KS") == "^KS11" and f.benchmark("ACME") == "SPY"
    assert calls["load_swing_bars"][1] == {
        "as_of": GOLDEN_NOW,
        "cache_dir": Path(tmp_path),
        "valid_after": datetime(2026, 9, 17, 16, 30, tzinfo=KST),
    }
    for name in ("get_kr_quote_status", "get_kr_investor_flow"):
        assert calls[name][1] == {"timeout": 6.0, "max_retries": 2}
    assert calls["get_kr_exchange_notices"][1] == {
        "window_days": 30,
        "max_pages": 3,
        "timeout": 6.0,
        "max_retries": 2,
    }
    assert calls["fetch_kr_news"][1] == {"max_pages": 5, "timeout": 6.0, "max_retries": 2}
    dart_kw = {
        "cache_dir": Path(tmp_path),
        "timeout": 6.0,
        "max_retries": 2,
        "page_count": 100,
        "max_pages": 5,
    }
    assert calls["get_disclosures"][1] == {"days": 60, **dart_kw}
    assert calls["get_exchange_filings"][1] == {"days": 730, **dart_kw}
    assert calls["get_us_earnings"] == (("ACME", GOLDEN_NOW), {})
    assert calls["get_news"] == (("ACME", "2026-09-10", "2026-09-17"), {})


def _us(**overrides) -> QuantSnapshot:
    return build_quant(
        "ACME",
        as_of=overrides.pop("as_of", GOLDEN_NOW),
        mode=C.MODE_ENTRY,
        book=overrides.pop("book", BOOK),
        position=None,
        track_record="T",
        executable=False,
        realtime=overrides.pop("realtime", True),
        fetchers=us_breakout_fetchers(**overrides),
    )


def _drop_session(frame, day: str):
    return frame.drop(index=pd.Timestamp(day))


def _future_rows(start_after: date, n: int, base: float, spread: float) -> list[tuple]:
    """``n`` weekday rows after ``start_after`` (zig-zag closes), like P1-06's helper."""
    rows, d = [], start_after
    for k in range(n):
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        close = base + (spread if k % 2 else -spread) + spread * 0.2 * k
        rows.append((d, close, close + spread, close - spread, close, 650_000.0))
    return rows


def test_future_rows_never_leak():
    """§3.3: thirty future bars on the stock and the index leave the t snapshot byte-identical."""
    stock, index = kr_breakout_frame(), kr_index_frame()
    last = stock.index[-1].date()
    far_stock = append_rows(stock, _future_rows(last, 30, float(stock["Close"].iloc[-1]), 900.0))
    far_index = append_rows(index, _future_rows(last, 30, float(index["Close"].iloc[-1]), 5.0))
    assert len(far_stock) == len(far_index) == 330
    cut = _kr(bars=_fakes.bars_from({"005930.KS": stock, "^KS11": index}))
    full = _kr(bars=_fakes.bars_from({"005930.KS": far_stock, "^KS11": far_index}))
    assert full.to_state() == cut.to_state()


def test_missing_expected_session_is_data_stale():
    """§3.10 DATA_STALE from real bars: the expected session is missing from the stock or the index."""
    flags = C.RunFlags("off", quant_only=True)
    stock, index = kr_breakout_frame(with_future=True), kr_index_frame(with_future=True)
    cases = (
        # Naver says the 09-17 session traded (localTradedAt 2026-09-17 20:00), Yahoo lags a day.
        {"005930.KS": _drop_session(stock, "2026-09-17"), "^KS11": index},
        # The stock bar is there, the index bar is not.
        {"005930.KS": stock, "^KS11": _drop_session(index, "2026-09-17")},
    )
    for frames in cases:
        q = _kr(bars=_fakes.bars_from(frames))
        assert q.data.expected_last_session == "2026-09-17"
        assert q.data.stale is True and q.data.bar_nan is False
        assert q.setups is None and q.menu is None
        result = gates.pregate(q, BOOK, flags)
        assert result.codes == (C.DATA_STALE,) and result.degraded is True
    spy = _drop_session(us_index_frame(partial_today=True), "2026-09-16")
    q = _us(bars=_fakes.bars_from({"ACME": us_breakout_frame(partial_today=True), "SPY": spy}))
    assert q.data.expected_last_session == "2026-09-16" and q.data.stale is True
    result = gates.pregate(q, BOOK, flags)
    assert result.codes == (C.DATA_STALE,) and result.degraded is True


def test_partially_nan_last_bar_is_bar_nan():
    """§3.10 BAR_NAN from real bars: NaN in O/H/L/C/V of the last stock or index bar."""
    flags = C.RunFlags("off", quant_only=True)
    for target, column in (("005930.KS", "Volume"), ("005930.KS", "Close"), ("005930.KS", "Open"), ("^KS11", "Close"), ("^KS11", "Volume")):
        frames = {"005930.KS": kr_breakout_frame(), "^KS11": kr_index_frame()}
        frame = frames[target].copy()
        frame.loc[pd.Timestamp("2026-09-17"), column] = float("nan")
        frames[target] = frame
        q = _kr(bars=_fakes.bars_from(frames))
        assert q.quant_error is None, (target, column)
        assert q.data.bar_nan is True and q.data.stale is False, (target, column)
        assert q.setups is None and q.menu is None, (target, column)
        result = gates.pregate(q, BOOK, flags)
        assert C.BAR_NAN in result.codes and result.degraded is True, (target, column)


def test_historical_dart_halt_is_trading_halted():
    """§3.5/§6.6: a historical run judges halts from PIT sources; an I-filed halt counts."""
    i_filings = DartList(
        status="OK",
        filings=tuple(
            parse_list(
                _fakes.dart_list_payload(
                    [
                        ("20260917", "주권매매거래정지(풍문또는보도)", ""),
                        *_fakes.KR_I_FILINGS,
                    ]
                )
            )
        ),
        detail="",
        pages_fetched=1,
    )
    q = _kr(
        as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST),
        realtime=False,
        book=None,
        dart_filings=lambda t, a: i_filings,
    )
    assert q.kr.halted is None and q.kr.halt_notice is True
    flags = C.RunFlags("off", quant_only=True, historical=True)
    assert C.TRADING_HALTED in gates.pregate(q, None, flags).codes


def test_historical_us_news_is_not_pit():
    """§3.1: a historical US run labels the news NOT_PIT; the Pre-Gate still passes."""
    q = _us(as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST), realtime=False, book=None)
    assert q.sources["news"] == C.SRC_NOT_PIT
    assert q.sources["bars"] == q.sources["index_bars"] == q.sources["earnings"] == C.SRC_OK
    assert q.signal_date == "2026-09-16" and [s["kind"] for s in q.setups] == [C.SETUP_BREAKOUT]
    flags = C.RunFlags("off", quant_only=True, historical=True)
    assert gates.pregate(q, None, flags).passed is True


def test_non_realtime_us_news_window_ends_on_the_et_date_before_as_of():
    """F1 (final fix wave), §3.1/§6.6: a historical or backtest build's as_of (d 21:30 KST =
    d 08:30 ET) falls before the US d session, the plan's entry session, so its date-granular
    news window ends on the ET date before as_of's ET date with the same width; realtime keeps
    as_of's ET date."""
    windows: list[tuple[date, date]] = []

    def us_news(ticker, start, end):
        windows.append((start, end))
        return "(no news)"

    _us(as_of=datetime(2026, 9, 17, 21, 30, tzinfo=KST), realtime=False, book=None,
        us_news=us_news)
    assert windows == [(date(2026, 9, 9), date(2026, 9, 16))]
    windows.clear()
    _us(us_news=us_news)  # realtime: GOLDEN_NOW is 2026-09-17 10:00 ET
    assert windows == [(date(2026, 9, 10), date(2026, 9, 17))]


def test_historical_us_news_never_reads_the_entry_session(monkeypatch):
    """F1 (final fix wave): through the real ``get_news`` path, an article stamped after as_of on
    as_of's ET date (inside the entry session) never reaches a historical build's news_text."""

    def article(title: str, when: str) -> dict:
        return {"content": {"title": title, "summary": "", "provider": {"displayName": "Wire"},
                            "canonicalUrl": {"url": ""}, "pubDate": when}}

    served = [
        article("ACME jumps 9% in the entry session", "2026-09-17T13:31:00Z"),  # 09:31 ET
        article("ACME after-hours guidance", "2026-09-17T23:00:00Z"),  # 19:00 ET
        article("ACME signal-session note", "2026-09-16T19:00:00Z"),  # 15:00 ET on 09-16
    ]

    class FakeTicker:
        def __init__(self, symbol, *args, **kwargs):
            self.symbol = symbol

        def get_news(self, count=10, tab="news"):
            return [dict(a) for a in served]

    monkeypatch.setattr(yfinance, "Ticker", FakeTicker)
    as_of = sessions.historical_as_of(date(2026, 9, 17))
    assert as_of.astimezone(sessions.ET).isoformat() == "2026-09-17T08:30:00-04:00"
    with run_config({}):
        q = _us(as_of=as_of, realtime=False, book=None,
                us_news=builder.default_fetchers().us_news)
    assert q.sources["news"] == C.SRC_NOT_PIT
    text = q.news_text
    assert "ACME signal-session note" in text
    assert "entry session" not in text and "after-hours" not in text


def test_recent_off_tick_is_labelled_in_the_brief():
    """P1-C4: an off-tick bar in the last 20 sessions leaves the cross-check unverified and says why."""
    stock = kr_breakout_frame(with_future=True)
    stock.loc[pd.Timestamp("2026-09-15"), "High"] = 72350.0  # off the 100-won tick grid
    q = _kr(bars=_fakes.bars_from({"005930.KS": stock, "^KS11": kr_index_frame(with_future=True)}))
    assert q.kr.price_verified is False
    assert q.kr.crosscheck_detail == "RECENT_OFF_TICK"
    data_status = render_brief(q)["data_status"]
    assert "RECENT_OFF_TICK" in data_status and "— OK (" not in data_status


def _dart(kind: str, status: str = "UNAVAILABLE") -> DartList:
    return DartList(status=status, filings=(), detail=kind, pages_fetched=1)


def test_source_detail_names_the_dart_failure_kind():
    """P1-26 / §3.1: RATE_LIMITED vs KEY_ERROR vs OTHER reach SWING_STATS, not the payload."""
    assert _kr().source_detail == {}
    for kind in ("RATE_LIMITED", "KEY_ERROR", "OTHER", "NO_CORP_CODE"):
        q = _kr(dart_disclosures=lambda t, a, kind=kind: _dart(kind))
        assert q.sources["dart"] == C.SRC_UNAVAILABLE and q.sources["earnings"] == C.SRC_OK
        assert q.source_detail == {"dart": kind}
    q = _kr(dart_disclosures=lambda t, a: _dart("RATE_LIMITED"),
            dart_filings=lambda t, a: _dart("KEY_ERROR"))
    assert q.source_detail == {"dart": "B:RATE_LIMITED,I:KEY_ERROR", "earnings": "KEY_ERROR"}
    q = _kr(dart_disclosures=lambda t, a: _dart("RATE_LIMITED"),
            dart_filings=lambda t, a: _dart("RATE_LIMITED"))
    assert q.source_detail == {"dart": "RATE_LIMITED", "earnings": "RATE_LIMITED"}
    q = _kr(dart_disclosures=lambda t, a: _dart("", status="PARTIAL"))
    assert q.sources["dart"] == C.SRC_PARTIAL and q.source_detail == {"dart": "PARTIAL"}

    def boom(*args, **kwargs):
        raise RuntimeError("https://opendart.fss.or.kr/api/list.json?crtfc_key=secret")

    q = _kr(dart_disclosures=boom, kr_notices=boom)
    assert q.source_detail == {"kr_notices": "RuntimeError", "dart": "RuntimeError"}
    assert "secret" not in repr(q.source_detail)


def test_source_detail_us_and_state_round_trip():
    def boom(*args, **kwargs):
        raise RuntimeError("down")

    q = build_quant(
        "ACME", as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=BOOK, position=None, track_record="T",
        executable=False,
        fetchers=us_breakout_fetchers(
            us_earnings=boom, us_news=lambda t, s, e: "NO_DATA_AVAILABLE: none"
        ),
    )
    assert q.source_detail == {"earnings": "RuntimeError", "news": "no_data"}
    assert QuantSnapshot.from_state(q.to_state()) == q
    old_state = q.to_state()
    del old_state["source_detail"]
    del old_state["data"]["unevaluable"]
    restored = QuantSnapshot.from_state(old_state)
    assert restored.source_detail == {} and restored.data.unevaluable == ()


def test_default_live_bars_skip_the_same_day_cache(monkeypatch, tmp_path):
    """F6: settle's outage probe asks Yahoo now — a bar cache written before the call is stale."""
    calls = []

    def recorder(symbol, **kwargs):
        calls.append((symbol, kwargs))
        return "bars"

    monkeypatch.setattr(swing_bars, "load_swing_bars", recorder)
    f = builder.default_fetchers()
    before = datetime.now(timezone.utc)
    with run_config({"data_cache_dir": str(tmp_path)}):
        assert f.live_bars("^KS11", as_of=GOLDEN_NOW, market="KR") == "bars"
    [(symbol, kwargs)] = calls
    assert symbol == "^KS11" and kwargs["as_of"] == GOLDEN_NOW
    assert kwargs["cache_dir"] == Path(tmp_path)
    assert kwargs["valid_after"] >= before  # _read_cache refuses a cache fetched before it
    assert kr_breakout_fetchers().live_bars is None  # the fakes probe through bars
