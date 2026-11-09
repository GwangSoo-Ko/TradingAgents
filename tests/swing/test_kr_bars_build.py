"""P4B2-08: ENTRY and MANAGE on the Naver-verified frames (design §5.2, §5.5, §5.7, §5.12).

The Naver fakes (``tests/swing/_kr_bars_fakes.py``) are built from the frame each test names:
the true frame (Naver corrects a bad Yahoo cell) or the served one (Naver agrees with it).
Plain ``kr_breakout_fetchers`` keep ``kr_daily=None`` (today's Yahoo-only rules, P-3).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tests.swing._fakes import (
    KR_INDEX,
    KR_TICKER,
    KST,
    US_TICKER,
    FetchLog,
    bars_from,
    kr_breakout_fetchers,
    kr_trend_payload,
    us_breakout_fetchers,
)
from tests.swing._kr_bars_fakes import bundle_from, edit_frame, kr_daily_fetcher, split_frame
from tests.swing._llm_states import BOOK as PARSED_BOOK, GOLDEN_NOW, OFF_FLAGS, RUN_ID, quant_state
from tests.swing._manage_runs import ops_store, run_kr_manage, seed_kr_entry, swing_env
from tests.swing._manage_samples import (
    N3,
    fresh_kr_quote,
    kr_manage_fetchers,
    manage_initial_state,
    manage_snapshot,
    night_as_of,
)
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tests.swing.conftest import rated_report_files
from tradingagents.dataflows.swing_naver import parse_trend
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import brief, kr_bars, kr_signals, sessions
from tradingagents.swing.quant.brief import render_brief
from tradingagents.swing.quant.builder import QuantFetchers, build_quant, peek_signal_date
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.setup import make_manage_quant_node
from tradingagents.swing.store import SwingStore, store_path_for

D = date(2026, 9, 17)
HIST_AS_OF = sessions.historical_as_of(D)  # 2026-09-17 21:30 KST
SPLIT = date(2026, 8, 5)
WIDE_0915 = {date(2026, 9, 15): (72_900, 70_100, 71_200)}  # list H/L/C with after-hours prints
PLAIN_ENTRY_FILES = ["1_quant/brief.md", "1_quant/pregate.md", "5_decision/plan.md",
                     "complete_report.md"]


def _kr(**overrides: Any) -> QuantSnapshot:
    """``test_builder._kr`` plus ``persist_kr_bars``; ``kr_daily=`` reaches the fetchers."""
    return build_quant(
        KR_TICKER,
        as_of=overrides.pop("as_of", GOLDEN_NOW),
        mode=C.MODE_ENTRY,
        book=overrides.pop("book", PARSED_BOOK.book),
        position=None,
        track_record="T",
        executable=False,
        realtime=overrides.pop("realtime", True),
        persist_kr_bars=overrides.pop("persist_kr_bars", False),
        fetchers=kr_breakout_fetchers(overrides.pop("log", None), **overrides),
    )


def _bars(stock: pd.DataFrame) -> Callable[..., Any]:
    return bars_from({KR_TICKER: stock, KR_INDEX: kr_index_frame(with_future=True)})


def _flow(frame: pd.DataFrame) -> Callable[[str, datetime], list]:
    """A Naver trend from ``frame`` (``kr_breakout_fetchers`` builds it from its own frame)."""

    def kr_flow(ticker: str, as_of: datetime) -> list:
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(kr_trend_payload(frame, bizdate=bizdate), as_of)

    return kr_flow


def _raises(exc_type: type[Exception]) -> Callable[..., Any]:
    def fetch(*args: Any, **kwargs: Any) -> Any:
        raise exc_type("fake outage")

    return fetch


def _store_log() -> tuple[list[tuple[str, dict]], Callable[[str, dict], None]]:
    calls: list[tuple[str, dict]] = []

    def store(ticker: str, payload: dict) -> None:
        calls.append((ticker, payload))

    return calls, store


def _store_payload(frame: pd.DataFrame, *, as_of: datetime, signal_date: date) -> dict:
    """What a realtime build of ``frame`` hands ``kr_daily_store`` (verify is pure)."""
    confirmed = sessions.confirmed_frame(frame, C.MARKET_KR, as_of)
    result = kr_bars.verify(confirmed, bundle_from(frame, signal_date=signal_date),
                            signal_date=signal_date, as_of=as_of, realtime=True)
    assert result.path == kr_bars.BARS_PATH_VERIFIED and result.store_payload is not None
    return result.store_payload


def _yahoo_scaled(raw: pd.DataFrame, day: date, factor: float) -> pd.DataFrame:
    """``raw`` as Yahoo serves it: the rows before ``day`` back-adjusted by ``factor``."""
    out = raw.copy()
    rows = out.index < pd.Timestamp(day)
    for column in ("Open", "High", "Low", "Close", "Adj Close"):
        out.loc[rows, column] = out.loc[rows, column] * factor
    out.loc[rows, "Volume"] = out.loc[rows, "Volume"] / factor
    return out


def _kr_daily_calls(log: FetchLog) -> list[tuple[tuple, dict]]:
    return [(args, kwargs) for name, args, kwargs in log.calls if name == "kr_daily"]


def test_verified_build_matches_the_yahoo_only_build():
    plain = _kr()
    q = _kr(kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True)))
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED and q.kr.price_verified is True
    assert "kr_daily" not in q.source_detail
    assert (q.levels, q.limits, q.market_ref, q.brief_digest, q.warnings) == \
        (plain.levels, plain.limits, plain.market_ref, plain.brief_digest, plain.warnings)
    assert plain.kr.bars_path is None and plain.kr.bars_audit is None
    assert q.kr.bars_audit["corrections"] == {} and q.kr.bars_audit["base_price"] == 71_200
    # _kr_facts_from_state: the new facts survive the state, and a state from before P4B-2 loads
    assert QuantSnapshot.from_state(q.to_state()) == q
    old = q.to_state()
    for key in ("bars_path", "bars_detail", "bars_audit"):
        del old["kr"][key]
    restored = QuantSnapshot.from_state(old).kr
    assert (restored.bars_path, restored.bars_detail, restored.bars_audit) == (None, "", None)


def test_corrected_midpoint_high_no_longer_blocks():
    true = kr_breakout_frame(with_future=True)
    served = edit_frame(true, date(2026, 9, 15), High=72_350)
    blocked = _kr(bars=_bars(served))
    assert (blocked.kr.price_verified, blocked.kr.crosscheck_detail) == (False, "RECENT_OFF_TICK")
    genuine = _kr(bars=_bars(served), kr_daily=kr_daily_fetcher(served))  # Naver agrees
    assert (genuine.kr.price_verified, genuine.kr.crosscheck_detail) == (True, "OK")
    assert genuine.kr.bars_audit["corrections"] == {}
    fixed = _kr(bars=_bars(served), kr_daily=kr_daily_fetcher(true))  # Naver: 72,300
    assert (fixed.kr.price_verified, fixed.kr.crosscheck_detail) == (True, "OK")
    assert sum(fixed.kr.bars_audit["corrections"].values()) == 1


def test_detail_precedence_and_band_base_price():
    """P-10 on the verified path, then the band base (design §5.7, C14)."""
    true = kr_breakout_frame(with_future=True)
    # 09-15 High 72,330: inside the range cell [71,200, 72,900] (no 09-15 minute bars), so it is
    # kept, but it is neither on the tick grid nor a midpoint (rule 2)
    odd = edit_frame(true, date(2026, 9, 15), High=72_330)
    q = _kr(bars=_bars(odd),
            kr_daily=kr_daily_fetcher(true, minute_sessions=2, after_hours=WIDE_0915))
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == (False, "RECENT_OFF_TICK")
    # 3 beats 4: 09-14 High 73,500 is above the list high 72,300 -> clipped, unverified in window
    clipped = edit_frame(odd, date(2026, 9, 14), High=73_500)
    q = _kr(bars=_bars(clipped),
            kr_daily=kr_daily_fetcher(true, minute_sessions=2, after_hours=WIDE_0915))
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == \
        (False, kr_signals.CROSSCHECK_BARS_UNVERIFIED)
    # 2 beats 3, 4 and 5: no minute bar for D, and the Yahoo D High 95,000 the unverified D
    # keeps (design §5.8) is outside the band of basePrice(D) 71,200 (upper 92,500)
    out = edit_frame(clipped, D, High=95_000)
    no_minutes = kr_daily_fetcher(true, minute_sessions=0, after_hours=WIDE_0915)
    q = _kr(bars=_bars(out), kr_daily=no_minutes)
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == \
        (False, kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED)
    assert (q.kr.in_band, q.kr.out_of_band) == (False, ("high",))
    # 1 beats all: a trend whose 09-15 close is 72,000 fails the cross-check at 09-16
    q = _kr(bars=_bars(out), kr_daily=no_minutes,
            kr_flow=_flow(edit_frame(true, date(2026, 9, 15), Close=72_000)))
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == (False, "BASE_MISMATCH 2026-09-16")

    # band base: a Yahoo D-1 close of 40,000 (Naver: 71,200) breaks today's band and locks D
    low_prev = edit_frame(true, date(2026, 9, 16), Close=40_000)
    plain = _kr(bars=_bars(low_prev))
    assert (plain.kr.in_band, plain.limits["locked"], plain.kr.crosscheck_detail) == \
        (False, True, "BASE_MISMATCH 2026-09-17")
    q = _kr(bars=_bars(low_prev), kr_daily=kr_daily_fetcher(true))
    assert (q.kr.in_band, q.kr.out_of_band, q.kr.price_verified, q.kr.crosscheck_detail) == \
        (True, (), True, "OK")
    assert q.limits == {"day1_upper": 92_500, "day1_lower": 49_900, "locked": False}
    assert q.kr.bars_audit["base_price"] == 71_200
    # ... and the base is basePrice(D) itself, not the corrected previous close: on 2026-09-11
    # (before 2026-09-14, so R.C(D-1) is the list close 71,200) a basePrice of 55,000 has the
    # upper limit 71,500, and a 71,400 close is within one tick of it
    as_of = datetime(2026, 9, 11, 23, 0, tzinfo=KST)
    at_limit = edit_frame(true, date(2026, 9, 11), Open=71_400, High=71_400, Low=71_400,
                          Close=71_400)
    kw = {"as_of": as_of, "bars": _bars(at_limit), "kr_quote": fresh_kr_quote()}
    assert _kr(**kw).limits == {"day1_upper": 92_800, "day1_lower": 50_000, "locked": False}
    q = _kr(**kw, kr_daily=kr_daily_fetcher(at_limit, base_override={date(2026, 9, 11): 55_000}))
    assert q.limits == {"day1_upper": 92_800, "day1_lower": 50_000, "locked": True}
    assert (q.kr.in_band, q.kr.price_verified, q.kr.bars_audit["base_price"]) == \
        (True, True, 55_000)


def test_verified_band_never_skips_on_missing_base():
    """P-26: without the D list row there is no basePrice(D): the band is not evaluated
    (``in_band`` None, ``locked`` False) and the night is SIGNAL_BAR_UNVERIFIED, never a pass."""
    q = _kr(kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True), list_drop=[D]))
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED and q.kr.bars_audit["base_price"] is None
    assert (q.kr.in_band, q.kr.out_of_band, q.limits["locked"]) == (None, (), False)
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == \
        (False, kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED)


def test_minute_request_failure_blocks_d_not_fallback():
    """P-20 (design §5.8 row 2, C12): a failed minute request keeps the verified path and
    blocks D; it is never the Yahoo-only fallback, which would pass most nights."""
    q = _kr(kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True), minute=False))
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
    assert q.source_detail["kr_daily"] == "minute_unavailable"  # final review F3
    assert (q.kr.price_verified, q.kr.crosscheck_detail) == \
        (False, kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED)


def test_verify_fallback_reaches_source_detail():
    """Final review F3 (design §5.8): a fallback verify decides after a successful ``kr_daily``
    call reaches ``SWING_STATS`` ``source_detail.kr_daily`` too, with the detail ``kr_bars.md``
    names; a call that itself failed keeps its own detail."""
    frame = kr_breakout_frame(with_future=True)
    for kw, detail in (({"list_complete": False}, "list_incomplete"),
                       ({"chart": False}, "chart_unavailable")):
        q = _kr(kr_daily=kr_daily_fetcher(frame, **kw))
        assert q.kr.bars_path == kr_bars.BARS_PATH_FALLBACK and q.kr.bars_detail == detail
        assert q.source_detail["kr_daily"] == q.kr.bars_detail == detail
    q = _kr(kr_daily=_raises(ConnectionError))
    assert q.source_detail["kr_daily"] == q.kr.bars_detail == "ConnectionError"


def test_verify_reads_the_last_lookback_days_of_the_frame(monkeypatch):
    """Final review F2: the build asks Naver for the frame within ``kr_bars.FRAME_LOOKBACK_DAYS``
    of ``as_of`` whatever start the bar cache served, and the fallback keeps the frame as
    fetched."""
    monkeypatch.setattr(kr_bars, "FRAME_LOOKBACK_DAYS", 200)
    frame = kr_breakout_frame(with_future=True)
    start = sessions.kst_date(GOLDEN_NOW) - timedelta(days=200)
    cut = [ts.date() for ts in frame.index if start <= ts.date() <= D]
    log = FetchLog()
    q = _kr(log=log, kr_daily=kr_daily_fetcher(frame))
    [(_, kwargs)] = _kr_daily_calls(log)
    assert kwargs["since"] == cut[0] and kwargs["minute_end"] == D
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
    assert q.data.history_sessions == len(cut)
    down = _kr(kr_daily=_raises(ConnectionError))
    assert down.kr.bars_path == kr_bars.BARS_PATH_FALLBACK
    assert down.data.history_sessions == len(sessions.confirmed_frame(frame, C.MARKET_KR,
                                                                      GOLDEN_NOW)) == 300


def test_verified_halt_and_inserted_session_never_quant_error():
    """Final review F11: a halted session (Yahoo prices 0) and a session Yahoo lacks, both
    verified, never raise inside the build; the Yahoo-only build of the halted frame does."""
    true = kr_breakout_frame(with_future=True)
    halt = date(2026, 9, 8)
    halted = edit_frame(true, halt, Open=0, High=0, Low=0, Volume=0)
    q = _kr(bars=_bars(halted), kr_daily=kr_daily_fetcher(true, halted=[halt]))
    assert q.quant_error is None and q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
    assert q.kr.crosscheck_detail == "OK"
    assert _kr(bars=_bars(halted)).quant_error is not None  # the Yahoo-only control
    q = _kr(bars=_bars(true.drop(pd.Timestamp("2026-09-10"))), kr_daily=kr_daily_fetcher(true))
    assert q.quant_error is None and q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED


def test_history_adjusted_from_a_confirmed_event():
    """A confirmed 1:5 split on 2026-08-05 (factor 0.2): HISTORY_ADJUSTED now means rows before a
    confirmed event, and the levels come from the D-anchored adj frame (design §5.5, §5.6)."""
    raw = split_frame(kr_breakout_frame(with_future=True), SPLIT, ratio=5)
    naver = kr_daily_fetcher(raw, events={SPLIT: 0.2})
    for served in (_yahoo_scaled(raw, SPLIT, 0.2), raw):  # Yahoo back-adjusted, or not
        plain = _kr(bars=_bars(served), kr_flow=_flow(raw))
        q = _kr(bars=_bars(served), kr_flow=_flow(raw), kr_daily=naver)
        assert C.HISTORY_ADJUSTED not in plain.warnings  # every served price is on the grid
        assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
        assert C.HISTORY_ADJUSTED in q.warnings
        assert (q.kr.price_verified, q.kr.crosscheck_detail) == (True, "OK")
        # adj: the pre-split highs are x0.2 (at most 14,400), the 30 flat rows' high is 14,460
        assert q.levels["hh250"] == 14_460.0 and q.levels["close"] == 14_240.0
        assert q.levels["atr14"] == pytest.approx(440.0)
        assert q.limits == {"day1_upper": 18_510, "day1_lower": 9_970, "locked": False}
        events = q.kr.bars_audit["events"]
        assert [(e["session"], e["method"]) for e in events] == [("2026-08-05", "exact")]
        assert float(events[0]["factor"]) == pytest.approx(0.2)
    # Yahoo-only on the unadjusted bars keeps the pre-split high (72,000 on 2026-08-04)
    assert _kr(bars=_bars(raw), kr_flow=_flow(raw)).levels["hh250"] == 72_000.0


def test_fallback_keeps_todays_rules_and_records_the_reason():
    q = _kr(kr_daily=_raises(ConnectionError))
    plain = _kr()
    assert q.kr.bars_path == kr_bars.BARS_PATH_FALLBACK and q.kr.bars_detail == "ConnectionError"
    assert (q.kr.price_verified, q.kr.crosscheck_detail, q.levels) == \
        (plain.kr.price_verified, plain.kr.crosscheck_detail, plain.levels)
    assert q.source_detail["kr_daily"] == "ConnectionError"
    assert q.kr.bars_audit["path"] == kr_bars.BARS_PATH_FALLBACK


def test_store_write_failure_is_recorded():
    q = _kr(persist_kr_bars=True,
            kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True)),
            kr_daily_store=_raises(OSError))
    assert q.source_detail["kr_bars_store"] == "OSError" and q.quant_error is None
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED and q.kr.price_verified is True
    assert q.sources == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)


def test_only_operational_realtime_runs_persist():
    """P-13: ENTRY persists when realtime and not --dev, MANAGE when not --dev."""
    frame = kr_breakout_frame(with_future=True)
    for flags, as_of, writes in ((OFF_FLAGS, GOLDEN_NOW, True),
                                 (C.RunFlags(C.LIVE_OFF, dev=True), GOLDEN_NOW, False),
                                 (C.RunFlags(C.LIVE_OFF, historical=True), HIST_AS_OF, False)):
        calls, store = _store_log()
        fx = kr_breakout_fetchers(kr_daily=kr_daily_fetcher(frame), kr_daily_store=store)
        state = quant_state(flags=flags, as_of=as_of, fetchers=fx)
        assert state["swing_quant"]["kr"]["bars_path"] == kr_bars.BARS_PATH_VERIFIED
        expected = [(KR_TICKER, _store_payload(frame, as_of=as_of, signal_date=D))]
        assert calls == (expected if writes else []), flags
    n3 = date.fromisoformat(N3)
    for flags, writes in ((OFF_FLAGS, True), (C.RunFlags(C.LIVE_OFF, dev=True), False)):
        calls, store = _store_log()
        fx = kr_manage_fetchers(kr_daily=kr_daily_fetcher(frame), kr_daily_store=store)
        make_manage_quant_node(fx)(manage_initial_state(N3, flags=flags))
        expected = [(KR_TICKER, _store_payload(frame, as_of=night_as_of(N3), signal_date=n3))]
        assert calls == (expected if writes else []), flags
    # no store configured (kr_daily_store=None): nothing is written and nothing is recorded
    q = _kr(kr_daily=kr_daily_fetcher(frame), persist_kr_bars=True)
    assert q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED and "kr_bars_store" not in q.source_detail


def test_intraday_run_never_uses_or_stores_today():
    """P-22 / §5.9: at 14:00 KST the 2026-09-17 bar is not confirmed: D is 2026-09-16, the minute
    window ends there, and the stored payload holds nothing of 2026-09-17 although the list's
    first page already carries today's row."""
    calls, store = _store_log()
    log = FetchLog()
    q = _kr(log=log, as_of=datetime(2026, 9, 17, 14, 0, tzinfo=KST), persist_kr_bars=True,
            kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True), keep_future=True),
            kr_daily_store=store)
    assert q.signal_date == "2026-09-16" and q.kr.bars_path == kr_bars.BARS_PATH_VERIFIED
    [(_, kwargs)] = _kr_daily_calls(log)
    assert kwargs["minute_end"] == date(2026, 9, 16)
    [(_, payload)] = calls
    stored = ({r["session"] for r in payload["list_rows"]}
              | {b["session"] for b in payload["regular_bars"]})
    assert max(stored) == "2026-09-16" and payload["events_through"] == "2026-09-16"


def _entry_run(root: Path, fetchers: QuantFetchers) -> tuple[Path, list[str], dict, Any]:
    """A quant-only realtime ENTRY of 2026-09-17 in ``root``: (report dir, its .md files, the
    plan record, the state log's ``kr.bars_audit``)."""
    flags = C.RunFlags(C.LIVE_OFF, quant_only=True)
    cfg = build_swing_config(swing_env(root), flags)
    store = SwingStore(store_path_for(Path(cfg["swing_root"]), flags))
    graph = SwingTradingGraph(cfg, store=store, ops_store=store, clock=lambda: GOLDEN_NOW,
                              fetchers=fetchers)
    result = graph.run_entry(KR_TICKER, "2026-09-17", as_of=GOLDEN_NOW, book=PARSED_BOOK,
                             flags=flags, run_id=RUN_ID)
    report_dir = result.report_path.parent
    files = sorted(p.relative_to(report_dir).as_posix() for p in report_dir.rglob("*.md"))
    [record] = list(store.iter_records())
    state = json.loads(result.state_log_path.read_text(encoding="utf-8"))
    return report_dir, files, record, state["swing_quant"]["kr"]["bars_audit"]


def test_brief_line_and_report_file(tmp_path):
    true = kr_breakout_frame(with_future=True)
    # verified: one line, right before "data warnings"; the old off-tick close is corrected,
    # so HISTORY_ADJUSTED (today's rule for it) no longer fires
    served = edit_frame(true, date(2026, 7, 23), Close=70_050)
    assert C.HISTORY_ADJUSTED in _kr(bars=_bars(served)).warnings
    q = _kr(bars=_bars(served), kr_daily=kr_daily_fetcher(true))
    assert C.HISTORY_ADJUSTED not in q.warnings
    lines = render_brief(q)["data_status"].splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.startswith("data warnings: "))
    expected = brief.KR_BARS_VERIFIED_LINE.format(corrected=1, unverified=0)
    assert [ln for ln in lines if ln.startswith("KR bars: ")] == [expected] == [lines[at - 1]]
    assert expected.startswith(
        "KR bars: checked against Naver (1 cells corrected, 0 sessions unconfirmed)")
    # fallback: its own line; not configured: none
    lines = render_brief(_kr(kr_daily=_raises(ConnectionError)))["data_status"].splitlines()
    assert [ln for ln in lines if ln.startswith("KR bars: ")] == \
        [brief.KR_BARS_FALLBACK_LINE.format(detail="ConnectionError")]
    # final review F6: every role reads the fallback line, so it carries the not-a-signal clause
    assert brief.KR_BARS_FALLBACK_LINE.endswith(
        "-- a data-source note, not a signal, and no reason by itself to lower confidence or the "
        "tier.")
    assert not any(ln.startswith("KR bars: ")
                   for ln in render_brief(_kr())["data_status"].splitlines())
    # historical: the KR bars line stays before "data warnings", STRUCTURAL stays last
    hist = _kr(kr_daily=kr_daily_fetcher(true), realtime=False, as_of=HIST_AS_OF)
    lines = render_brief(hist)["data_status"].splitlines()
    at = next(i for i, ln in enumerate(lines) if ln.startswith("data warnings: "))
    assert [i for i, ln in enumerate(lines) if ln.startswith("KR bars: ")] == [at - 1]
    assert lines[-1].startswith("STRUCTURAL (historical run): ")

    # report tree and plan record (quant-only realtime ENTRY runs)
    _, files, record, audit = _entry_run(tmp_path / "off", kr_breakout_fetchers())
    assert files == PLAIN_ENTRY_FILES and record["kr_bars"] is None and audit is None
    for name, kr_daily, path in (
        ("verified", kr_daily_fetcher(true), kr_bars.BARS_PATH_VERIFIED),
        ("fallback", _raises(ConnectionError), kr_bars.BARS_PATH_FALLBACK),
    ):
        _, store = _store_log()
        fx = kr_breakout_fetchers(kr_daily=kr_daily, kr_daily_store=store)
        report_dir, files, record, audit = _entry_run(tmp_path / name, fx)
        assert files == sorted([*PLAIN_ENTRY_FILES, "1_quant/kr_bars.md"]), name
        assert record["kr_bars"] == audit and audit["path"] == path
        text = (report_dir / "1_quant" / "kr_bars.md").read_text(encoding="utf-8")
        assert path in text
        # design §5.14 #14: the verified report says the cross-check is Naver against Naver
        assert (brief.KR_BARS_SAME_SOURCE_NOTE in text) is (path == kr_bars.BARS_PATH_VERIFIED)
    assert rated_report_files(tmp_path) == {}


def test_manage_writes_the_kr_bars_file_and_record(tmp_path, monkeypatch):
    """The MANAGE side of P-12/P-18: 4_manage/kr_bars.md and the record's ``kr_bars``."""
    seed_kr_entry(monkeypatch, tmp_path)  # the ENTER claimed on Naver-free fakes
    calls, store = _store_log()
    fx = kr_manage_fetchers(kr_daily=kr_daily_fetcher(kr_breakout_frame(with_future=True)),
                            kr_daily_store=store)
    result = run_kr_manage(tmp_path, fetchers=fx)
    report_dir = result.report_path.parent
    files = sorted(p.relative_to(report_dir).as_posix() for p in report_dir.rglob("*.md"))
    assert files == ["4_manage/kr_bars.md", "4_manage/precheck.md", "5_decision/manage.md",
                     "complete_report.md"]
    records = list(ops_store(tmp_path).iter_records())
    [entry] = [r for r in records if r["key"]["mode"] == C.MODE_ENTRY]
    [manage] = [r for r in records if r["key"]["mode"] == C.MODE_MANAGE]
    state = json.loads(result.state_log_path.read_text(encoding="utf-8"))
    assert entry["kr_bars"] is None
    assert manage["kr_bars"] == state["swing_quant"]["kr"]["bars_audit"]
    assert manage["kr_bars"]["path"] == kr_bars.BARS_PATH_VERIFIED and len(calls) == 1
    assert rated_report_files(tmp_path) == {}


def test_us_and_index_never_call_kr_daily():
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"kr_daily called with {args!r}")

    log = FetchLog()
    us = build_quant(US_TICKER, as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=PARSED_BOOK.book,
                     position=None, track_record="T", executable=False,
                     fetchers=us_breakout_fetchers(log, kr_daily=boom, kr_daily_store=boom))
    assert "kr_daily" not in log.names() and "kr_daily_store" not in log.names()
    assert us.kr is None and us.quant_error is None and us.source_detail == {}
    # KR: the stock only (never ^KS11), with the minute window and the store flag of the run,
    # and after every other source (P-27)
    frame = kr_breakout_frame(with_future=True)
    first = date(2025, 7, 25)  # the first confirmed Yahoo session
    log = FetchLog()
    _kr(log=log, kr_daily=kr_daily_fetcher(frame))
    assert _kr_daily_calls(log) == [((KR_TICKER,), {
        "since": first, "minute_start": date(2026, 9, 9), "minute_end": D, "use_store": True})]
    assert log.names()[-1] == "kr_daily"
    log = FetchLog()
    _kr(log=log, kr_daily=kr_daily_fetcher(frame), realtime=False, as_of=HIST_AS_OF)
    assert _kr_daily_calls(log) == [((KR_TICKER,), {
        "since": first, "minute_start": None, "minute_end": None, "use_store": False})]
    log = FetchLog()
    manage_snapshot(N3, fetchers=kr_manage_fetchers(log, kr_daily=kr_daily_fetcher(frame)))
    assert _kr_daily_calls(log) == [((KR_TICKER,), {
        "since": first, "minute_start": date(2026, 9, 14), "minute_end": date(2026, 9, 22),
        "use_store": True})]
    # P-4: peek_signal_date never asks Naver
    log = FetchLog()
    assert peek_signal_date(KR_TICKER, as_of=GOLDEN_NOW,
                            fetchers=kr_breakout_fetchers(log, kr_daily=boom)) == "2026-09-17"
    assert log.names() == ["bars"]
