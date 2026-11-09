"""The seed-fixed random-entry baseline (spec §6.6 "같은 브래킷 규칙"; rulings R-55, R-77).

``random_entry_bracket`` replaces only the setup detector (the pullback-E1 entry on the signal
day's High, gated and ranked by the quant pick's rules); dates are drawn per (ticker, setup kind)
from the run's signal sessions in sha256 order. Every run is in process on the fakes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from tests.swing._backtest_samples import BT_CLOCK, outcome_lines, plan_lines, run_bt
from tests.swing._eval_samples import KR_SHADOW_BRACKET, KR_TARGET_GOLDEN
from tests.swing._fakes import bars_from, offline_fetchers
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tradingagents.swing import backtest
from tradingagents.swing.backtest import (
    BacktestRequest,
    backtest_id_for,
    build_grid,
    write_manifest,
)
from tradingagents.swing.evaluate import simulate_plan
from tradingagents.swing.quant import sessions
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.store import StoreKey, plan_record

KR = "005930.KS"
US = "ACME"
SEED = 20261006
NOW = datetime.fromisoformat(BT_CLOCK)
KR_B_DAYS = [date(2026, 9, d) for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22,
                                        23, 24, 25)]
POPULATION = KR_B_DAYS[:10]  # 09-01 … 09-14: the 5-session window ends by 2026-09-25


def _record(signal: str, *, ticker: str = KR, setup: str = "BREAKOUT") -> dict:
    digest = hashlib.sha256(f"{ticker}|{signal}|{setup}".encode()).hexdigest()
    payload = {"plan_id": f"sw1-{digest[:16]}",
               "mode": "entry", "trade_date": signal, "action": "NO_TRADE",
               "decided_by": "QUANT_ONLY", "reason_codes": [], "shadow": {"bracket_id": "B1"}}
    return plan_record(
        key=StoreKey(ticker, signal, "entry", "quant_only"), payload=payload, claims_key=True,
        run_id="5e" * 16, created_at=NOW, report_path=Path("/r"),
        bracket_for_eval={**KR_SHADOW_BRACKET, "setup": setup}, eval_source="SHADOW",
    )


def _settled(records: list[dict]) -> dict[str, dict]:
    return {r["plan"]["plan_id"]: {"status": "SETTLED", "exit_class": "NO_FILL"}
            for r in records}


def _rank(days: list[date], kind: str = "BREAKOUT", ticker: str = KR) -> list[date]:
    return sorted(days, key=lambda d: backtest.random_rank_key(SEED, ticker, kind, d))


def test_random_bracket_reproduces_the_quant_b1():
    signal = date(2026, 9, 17)
    breakout = backtest.random_entry_bracket(kr_breakout_frame(), market="KR",
                                             signal_date=signal, kind="BREAKOUT")
    expected = {**KR_SHADOW_BRACKET,
                "exit_rules": {**KR_SHADOW_BRACKET["exit_rules"],
                               "invalidation_close_below": None}}
    assert breakout == expected
    assert backtest.random_entry_bracket(kr_breakout_frame(with_future=True), market="KR",
                                         signal_date=signal, kind="BREAKOUT") == expected
    as_of = datetime(2026, 9, 25, 21, 30, tzinfo=KST)

    def simulate(bracket: dict) -> dict:
        record = {"key": {"signal_date": signal.isoformat()}, "plan": {"market": "KR"},
                  "bracket_for_eval": bracket, "brief_digest": None}
        return simulate_plan(record, kr_breakout_frame(with_future=True),
                             kr_index_frame(with_future=True), as_of=as_of).to_state()

    assert simulate(breakout) == KR_TARGET_GOLDEN
    pullback = backtest.random_entry_bracket(kr_breakout_frame(), market="KR",
                                             signal_date=signal, kind="PULLBACK")
    assert (pullback["stop"]["price"], pullback["target"]["price"]) == (70800, 81700)
    assert pullback["rr_net"] == 3.5 and pullback["setup"] == "PULLBACK"
    assert pullback["exit_rules"]["time_stop_sessions"] == 7
    assert simulate(pullback)["status"] == "PENDING"
    # not a session of the frame (a Saturday), and too little history (before 260 rows)
    assert backtest.random_entry_bracket(kr_breakout_frame(), market="KR",
                                         signal_date=date(2026, 9, 19), kind="BREAKOUT") is None
    assert backtest.random_entry_bracket(kr_breakout_frame(), market="KR",
                                         signal_date=date(2026, 7, 1), kind="BREAKOUT") is None


def test_random_dates_follow_the_sha256_rank(monkeypatch):
    days = [date(2026, 9, 7), date(2026, 9, 10), date(2026, 9, 18), date(2026, 9, 21)]
    keys = [backtest.random_rank_key(SEED, KR, "BREAKOUT", d) for d in days]
    assert keys == [hashlib.sha256(f"{SEED}|{KR}|BREAKOUT|{d.isoformat()}".encode()).hexdigest()
                    for d in days]
    assert [k[:12] for k in keys] == ["3f3284f5c151", "c3054357ae94", "d97aa0b05372",
                                      "e54ab4e782ce"]
    assert _rank(days) == days

    ranked = _rank(POPULATION)
    real = backtest.random_entry_bracket

    def no_bracket_first(frame, *, market, signal_date, kind):
        return None if signal_date == ranked[0] else real(frame, market=market,
                                                          signal_date=signal_date, kind=kind)

    monkeypatch.setattr(backtest, "random_entry_bracket", no_bracket_first)
    one = [_record("2026-09-14")]
    baseline = backtest.random_baseline(one, _settled(one), {KR: KR_B_DAYS},
                                        fetchers=offline_fetchers(), end=date(2026, 9, 25),
                                        as_of=NOW)
    assert baseline["header"] == {
        "type": "header", "seed": SEED, "draws_per_plan": 3, "requested": 3, "drawn": 3,
        "shortfall": 0, "no_bracket": 1, "as_of": BT_CLOCK}
    assert [d["signal_date"] for d in baseline["draws"]] == [d.isoformat() for d in ranked[1:4]]
    assert [d["rank_key"] for d in baseline["draws"]] == [
        backtest.random_rank_key(SEED, KR, "BREAKOUT", d) for d in ranked[1:4]]
    four = [_record(f"2026-09-{d:02d}") for d in (14, 15, 16, 17)]
    many = backtest.random_baseline(four, _settled(four), {KR: KR_B_DAYS},
                                    fetchers=offline_fetchers(), end=date(2026, 9, 25), as_of=NOW)
    assert (many["header"]["requested"], many["header"]["drawn"]) == (12, 9)
    assert (many["header"]["shortfall"], many["header"]["no_bracket"]) == (3, 1)
    assert [d["signal_date"] for d in many["draws"]] == [d.isoformat() for d in ranked[1:]]
    unsettled = backtest.random_baseline(four, {}, {KR: KR_B_DAYS}, fetchers=offline_fetchers(),
                                         end=date(2026, 9, 25), as_of=NOW)
    assert unsettled["header"]["requested"] == 0 and unsettled["draws"] == []


def test_engine_writes_a_deterministic_random_baseline(tmp_path):
    result = run_bt(tmp_path, [KR], "2026-09-01", "2026-09-25")
    path = result.run_dir / "random_baseline.jsonl"
    raw = path.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in raw.splitlines()]
    header, draws = lines[0], lines[1:]
    assert header["type"] == "header" and {d["type"] for d in draws} <= {"draw"}
    assert (header["seed"], header["draws_per_plan"], header["requested"]) == (SEED, 3, 39)
    assert header["drawn"] == len(draws)
    assert header["drawn"] + header["no_bracket"] == len(POPULATION)
    assert (header["drawn"], header["no_bracket"]) == (10, 0)  # the flat base brackets every date
    assert header["shortfall"] == 39 - header["drawn"]
    assert header["as_of"] == BT_CLOCK
    assert {d["setup"] for d in draws} <= {"BREAKOUT"}
    assert {d["signal_date"] for d in draws} <= {d.isoformat() for d in POPULATION}
    drawn = [d["signal_date"] for d in draws]
    assert drawn == [d.isoformat() for d in _rank(POPULATION) if d.isoformat() in drawn]
    assert raw == "".join(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False) + "\n" for obj in lines)
    summary = json.loads(result.summary_path.read_text(encoding="utf-8"))
    random_block = summary["random_baseline"]
    assert {k: v for k, v in random_block.items() if k != "block"} == {
        k: v for k, v in header.items() if k != "type"}
    assert random_block["block"]["n"] == header["drawn"]
    assert backtest.summarize_swing(result.run_dir, as_of=result.as_of) == summary
    text = (result.run_dir / "summary.md").read_text(encoding="utf-8")
    assert "Random-entry baseline" in text
    again = run_bt(tmp_path, [KR], "2026-09-01", "2026-09-25")
    assert (again.run_dir / "random_baseline.jsonl").read_text(encoding="utf-8") == raw


def test_us_draws_use_the_cells_signal_sessions(tmp_path):
    start, end = date(2026, 8, 24), date(2026, 9, 17)
    result = run_bt(tmp_path, [US], start.isoformat(), end.isoformat())
    lines = [json.loads(line) for line in
             (result.run_dir / "random_baseline.jsonl").read_text(encoding="utf-8").splitlines()]
    header, draws = lines[0], lines[1:]
    settled = {o["plan_id"] for o in outcome_lines(result) if o["result"]["status"] == "SETTLED"}
    shadows = [r for r in plan_lines(result)
               if r["eval_source"] == "SHADOW" and r["plan"]["plan_id"] in settled]
    assert header["requested"] == 3 * len(shadows) == 57
    assert (header["drawn"], header["no_bracket"]) == (len(draws), 0)
    assert len(draws) == 11  # the US sessions 2026-08-21 … 2026-09-04 (window end by 09-17)
    grid = build_grid([US], start, end, offline_fetchers())[US]
    for draw in draws:
        signal = date.fromisoformat(draw["signal_date"])
        # a US cell on KST date d analyses the US session before d (ruling R-63)
        assert draw["ticker"] == US and sessions.next_weekday(signal) in grid
        window_end = sessions.holding_window(signal,
                                             draw["bracket"]["exit_rules"]["time_stop_sessions"])
        assert window_end[1] <= end


def _with_row(frame: pd.DataFrame, day: str, **values: float) -> pd.DataFrame:
    out = frame.copy()
    for column, value in values.items():
        out.loc[pd.Timestamp(day), column] = value
    return out


def _halted(frame: pd.DataFrame, day: str) -> pd.DataFrame:
    """A suspended-day row: Open/High/Low/Volume 0, Close the previous close."""
    previous = float(frame["Close"].iloc[frame.index.get_loc(pd.Timestamp(day)) - 1])
    return _with_row(frame, day, Open=0.0, High=0.0, Low=0.0, Volume=0.0, Close=previous,
                     **{"Adj Close": previous})


def test_a_zero_priced_signal_session_has_no_bracket():
    """Final review F2: a signal-session High or Close that is not > 0 is no bracket (it used
    to reach ``ticks.tick_up`` / ``krx_daily_limits`` and raise)."""
    signal = date(2026, 9, 17)
    for frame in (_halted(kr_breakout_frame(), "2026-09-17"),
                  _with_row(kr_breakout_frame(), "2026-09-17", Close=0.0)):
        for kind in ("BREAKOUT", "PULLBACK"):
            assert backtest.random_entry_bracket(frame, market="KR", signal_date=signal,
                                                 kind=kind) is None


def _drawn(result) -> tuple[dict, list[dict]]:
    lines = [json.loads(line) for line in
             (result.run_dir / "random_baseline.jsonl").read_text(encoding="utf-8").splitlines()]
    return lines[0], lines[1:]


def _window_end(draw: dict) -> date:
    return sessions.holding_window(date.fromisoformat(draw["signal_date"]),
                                   draw["bracket"]["exit_rules"]["time_stop_sessions"])[1]


def test_a_halted_row_in_the_drawn_population_is_no_bracket(tmp_path, monkeypatch):
    """Final review F2: a suspended-day row (High 0) among the drawn signal sessions made every
    invocation rc 1 at the random baseline; now each session whose holding window holds the row
    counts ``no_bracket`` without a bracket being built, and the run writes its summary."""
    built: list[date] = []
    real = backtest.random_entry_bracket

    def spy(frame, *, market, signal_date, kind):
        built.append(signal_date)
        return real(frame, market=market, signal_date=signal_date, kind=kind)

    monkeypatch.setattr(backtest, "random_entry_bracket", spy)
    frames = {KR: _halted(kr_breakout_frame(with_future=True), "2026-09-08"),
              "^KS11": kr_index_frame(with_future=True)}
    result = run_bt(tmp_path, [KR], "2026-09-01", "2026-09-25",
                    fetchers=offline_fetchers(bars=bars_from(frames)))
    header, draws = _drawn(result)
    poisoned = [d for d in POPULATION
                if d <= date(2026, 9, 8) <= sessions.holding_window(d, 5)[1]]
    assert poisoned == POPULATION[:6]  # 09-01 … 09-08: the halted row is in their window
    assert header["requested"] >= len(POPULATION)
    # the four later sessions get a bracket attempt; the halted day's true range inflates their
    # ATR, so the menu is empty there too (no bracket, never an exception)
    assert built == [d for d in _rank(POPULATION) if d not in poisoned]
    assert (header["drawn"], header["no_bracket"], draws) == (0, 10, [])
    summary = json.loads(result.summary_path.read_text(encoding="utf-8"))
    assert summary["random_baseline"]["no_bracket"] == 10
    assert (result.run_dir / "summary.md").is_file()


def test_an_inf_row_after_the_drawn_windows_leaves_their_scores(tmp_path):
    """Final review F2: an inf price anywhere in the confirmed frames made ``simulate_plan``
    raise for every draw; now a session whose holding window holds the row is no bracket and
    every other draw is scored exactly as on clean bars (the row lies after its walk)."""
    clean = run_bt(tmp_path / "clean", [KR], "2026-09-01", "2026-09-25")
    _, clean_draws = _drawn(clean)
    frames = {KR: _with_row(kr_breakout_frame(with_future=True), "2026-09-24",
                            High=float("inf")),
              "^KS11": kr_index_frame(with_future=True)}
    result = run_bt(tmp_path / "inf", [KR], "2026-09-01", "2026-09-25",
                    fetchers=offline_fetchers(bars=bars_from(frames)))
    header, draws = _drawn(result)
    late = {d.isoformat() for d in POPULATION
            if sessions.holding_window(d, 5)[1] >= date(2026, 9, 24)}
    assert late == {"2026-09-11", "2026-09-14"}
    assert (header["drawn"], header["no_bracket"]) == (8, 2)
    assert draws == [d for d in clean_draws if d["signal_date"] not in late]
    assert all(_window_end(d) < date(2026, 9, 24) for d in draws)
    index_inf = {KR: kr_breakout_frame(with_future=True),
                 "^KS11": _with_row(kr_index_frame(with_future=True), "2026-09-24",
                                    Open=float("-inf"))}
    on_index = run_bt(tmp_path / "index", [KR], "2026-09-01", "2026-09-25",
                      fetchers=offline_fetchers(bars=bars_from(index_inf)))
    index_header, index_draws = _drawn(on_index)
    assert (index_header["drawn"], index_header["no_bracket"]) == (8, 2)
    assert index_draws == [d for d in clean_draws if d["signal_date"] not in late]


def test_summary_random_block_is_none_without_the_file(tmp_path):
    request = BacktestRequest((KR,), date(2026, 9, 14), date(2026, 9, 18))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    write_manifest(run_dir, request, backtest_id_for(request))
    assert backtest.summarize_swing(run_dir)["random_baseline"] is None
    assert "Random-entry baseline" not in backtest.render_swing_summary(
        backtest.summarize_swing(run_dir))
