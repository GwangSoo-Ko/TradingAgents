"""Swing P1 subprocess contract: quant-only shadow (KR, US), Pre-Gate NO_TRADE, replay,
ALREADY_DECIDED, variants, DATE forms, settle, HOME and yfinance-cache isolation.

Every scenario runs the real ``swing_main.py`` in a subprocess through
``harness_swing.run_swing`` with the swing fake data layer installed by the bootstrap
(``_fake_swing_data``: ``yfinance.download``/``Ticker`` and HTTP answered from
``fixtures/{bars,naver,dart,yahoo}``), so the swing dataflows modules, quant builder, graph,
validator, store and report writer all run for real. Expected values are literals: the
quant-only B1 bracket of P1-15, the market reference of P1-14, the settle golden of P1-19.
Each docstring names the production change the test catches (mutation rule, README).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd

from tests.alphapulse_contract import contract_reader
from tests.swing import _fakes
from tests.swing._book_samples import book_json
from tests.swing._eval_samples import KR_TARGET_GOLDEN
from tests.swing._fake_llm import ENTER_ROLES
from tests.swing._llm_states import KR_SHADOW_PLAN_ID
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tests.swing_contract import _fake_swing_data
from tests.swing_contract.fixtures import gen_swing_fixtures
from tests.swing_contract.golden import GOLDEN_NOW
from tests.swing_contract.harness_swing import (
    DECISION_LINE_RE,
    FIXED_NOW,
    FIXTURES,
    PLAN_LINE_RE,
    REPORT_LINE_RE,
    SETTLE_LINE_RE,
    SwingProc,
    run_swing,
)
from tradingagents.dataflows.swing_naver import parse_trend
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.store import SwingStore, operational_store_path

DART_KEY = "test-key-123"
KR_QUANT_ONLY = ["entry", "005930.KS", "20260917", "--quant-only"]
KR_SHADOW = {
    "pm_decision": None,
    "bracket_id": "B1",
    "setup": "BREAKOUT",
    "entry": {"kind": "BUY_STOP_LIMIT", "trigger_price": 72400, "limit_price": 73000,
              "cancel_if_open_above": 73000, "cancel_if_open_at_or_below": 70800,
              "valid_sessions": 1, "arm_rule": "AFTER_OFFICIAL_OPEN"},
    "stop": {"price": 70800, "basis": "ATR_1_0", "atr_multiple": 1.0,
             "execution": "MARKET_ON_TOUCH_REGULAR"},
    "target": {"price": 80300, "basis": "HORIZON_CAP"},
    "exit_rules": {"time_stop_sessions": 5, "time_exit_execution": "CLOSING_AUCTION",
                   "exit_before": None, "exit_before_reason": None,
                   "invalidation_close_below": 71700, "min_hold_sessions": 2},
    "sizing": {"tier": "standard", "risk_bps_of_sleeve": 50, "max_position_bps_of_sleeve": 2000,
               "max_adv_participation_bps": 100, "risk_per_share": 2419,
               "cost_bps_roundtrip": 30},
    "rr_net": 2.92,
}
KR_MARKET_REF = {"last_close": 71200, "atr14": 2200.0, "adv20_shares": 580000,
                 "adv20_value": 41296000000.0, "tick_size": 100.0, "day1_upper": 92500,
                 "day1_lower": 49900, "after_market_price": 71400, "price_basis": "NOMINAL"}
KR_KEYS = ("kr_quote", "kr_flow", "kr_notices", "dart")


def _run(tmp_path: Path, name: str, argv: list[str], *, now: str = FIXED_NOW,
         book: str | None = "<example>", swing_data: dict | None = None,
         probe_yfinance_cache: bool = False, swing_llm: dict | None = None) -> SwingProc:
    """One subprocess run in ``tmp_path/name`` (reused by later calls with the same name);
    ``swing_llm`` (P2) runs it in the bootstrap's library mode with that LLM script."""
    run_dir = tmp_path / name
    run_dir.mkdir(parents=True, exist_ok=True)
    spec = {"swing_data": {"dart_b_status": "013", **(swing_data or {})},
            "probe_yfinance_cache": probe_yfinance_cache}
    if swing_llm is not None:
        spec["swing_llm"] = swing_llm
    (run_dir / _fake_swing_data.SPEC_FILENAME).write_text(json.dumps(spec), encoding="utf-8")
    return run_swing(tmp_path, argv, run_dir=run_dir, now=now, book=book,
                     extra={"DART_API_KEY": DART_KEY})


def _entry(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 3, proc.lines
    assert DECISION_LINE_RE.match(proc.lines[0])
    assert PLAN_LINE_RE.match(proc.lines[1])
    assert REPORT_LINE_RE.match(proc.lines[2])
    assert proc.captures["network"]["unrouted"] == []
    assert proc.captures["network"]["blocked"] == []
    return proc.payload


def _records(proc: SwingProc, filename: str = "swing_store.jsonl") -> list[dict]:
    path = proc.run_dir / "results" / "swing" / "store" / filename
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines() if row.strip()]


def _settle(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 1 and SETTLE_LINE_RE.match(proc.lines[0])
    return proc.payload


def test_kr_quant_only_shadow_contract(tmp_path):
    """Break: keep `--quant-only` on the P0 skeleton in runner.execute, or let the quant-only
    path copy a different bracket into `shadow` — the run prints REVIEW or other numbers."""
    proc = _run(tmp_path, "kr", KR_QUANT_ONLY)
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    assert payload["decided_by"] == "QUANT_ONLY" and payload["degraded"] is False
    assert payload["warnings"] == []
    assert (payload["bracket_id"], payload["setup"], payload["setup_score"], payload["rr_net"]) == (
        "B1", "BREAKOUT", 80, 2.92)
    assert payload["shadow"] == KR_SHADOW
    assert payload["entry"] is None and payload["stop"] is None and payload["sizing"] is None
    assert payload["market_ref"] == KR_MARKET_REF
    assert payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)
    assert (payload["trade_date"], payload["signal_date"]) == ("2026-09-17", "2026-09-17")
    assert payload["stale_after"] == "2026-09-21T23:59:59+09:00"
    assert payload["rules_hash"] == "0dca08ac3a8a"
    assert payload["code_version"] == C.CODE_VERSION
    [record] = _records(proc)
    assert record["claims_key"] is True and record["eval_source"] == C.EVAL_SHADOW
    assert record["key"] == {"ticker": "005930.KS", "signal_date": "2026-09-17", "mode": "entry",
                             "variant": "quant_only", "position_id": None}
    assert record["bracket_for_eval"] == {k: v for k, v in KR_SHADOW.items() if k != "pm_decision"}


def test_subprocess_plan_equals_the_in_process_graph(tmp_path):
    """Break: let a fixture or the fake HTTP layer drift from `tests/swing/_fakes.py` (e.g. a
    different trend row or basic field) — the subprocess plan stops matching the in-process
    graph run that the P1-18 golden pins."""
    payload = _entry(_run(tmp_path, "kr", KR_QUANT_ONLY))
    flags = C.RunFlags("off", quant_only=True)
    root = tmp_path / "direct"
    environ = {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}
    ops = SwingStore(operational_store_path(root / "results" / "swing"))
    direct = SwingTradingGraph(
        build_swing_config(environ, flags), store=ops, ops_store=ops, clock=lambda: GOLDEN_NOW,
        fetchers=_fakes.kr_breakout_fetchers(),
    ).run_entry("005930.KS", "2026-09-17", as_of=GOLDEN_NOW,
                book=parse_book(book_json(), required=True, now=GOLDEN_NOW), flags=flags,
                run_id=payload["run_id"]).payload
    assert payload == direct


def test_us_quant_only_shadow_contract(tmp_path):
    """Break: drop MARKET_SHADOW_ONLY/TOO_LATE from the execution gates, or read the partial
    2026-09-17 Yahoo row as a confirmed US session — the codes or the signal date change."""
    payload = _entry(_run(tmp_path, "us", ["entry", "ACME", "20260917", "--quant-only"]))
    assert payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "MARKET_SHADOW_ONLY",
                                       "TOO_LATE"]
    assert payload["signal_date"] == "2026-09-16"
    assert payload["stale_after"] == "2026-09-20T23:59:59-04:00"
    shadow = payload["shadow"]
    assert (shadow["entry"]["trigger_price"], shadow["entry"]["limit_price"]) == (121.11, 121.77)
    assert (shadow["stop"]["price"], shadow["target"]["price"]) == (119.57, 129.14)
    assert shadow["sizing"]["risk_per_share"] == 2.33
    assert shadow["sizing"]["cost_bps_roundtrip"] == 10
    for key in KR_KEYS:
        assert payload["sources"][key] == C.SRC_OUT_OF_SCOPE
    for key in ("bars", "index_bars", "earnings"):
        assert payload["sources"][key] == C.SRC_OK


def test_kr_pregate_no_trade_contract(tmp_path):
    """Break: map OpenDART status 020 to an empty OK list in swing_dart._dart_get — the plan
    would pass the Pre-Gate on unverified disclosures."""
    proc = _run(tmp_path, "kr020", KR_QUANT_ONLY, swing_data={"dart_b_status": "020"})
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert payload["reason_codes"] == ["DISCLOSURES_UNVERIFIED"]
    assert payload["decided_by"] == "PRE_GATE" and payload["degraded"] is True
    assert payload["shadow"] is None and payload["bracket_id"] is None
    assert payload["sources"]["dart"] == C.SRC_UNAVAILABLE
    [record] = _records(proc)
    assert record["claims_key"] is False and record["bracket_for_eval"] is None


def test_replay_prints_identical_stdout(tmp_path):
    """Break: skip the store lookup in SwingTradingGraph.run_entry — the second run computes a
    new run_id and writes a second report directory."""
    first = _run(tmp_path, "kr", KR_QUANT_ONLY)
    _entry(first)
    assert not any(row.startswith(C.REPLAY_PREFIX) for row in first.stderr.splitlines())
    second = _run(tmp_path, "kr", KR_QUANT_ONLY)
    _entry(second)
    assert second.stdout == first.stdout  # same plan_id, run_id and report path, byte for byte
    assert any(row.startswith(C.REPLAY_PREFIX) for row in second.stderr.splitlines())
    assert len(list((second.run_dir / "results" / "swing" / "reports").iterdir())) == 1


def test_already_decided_contract(tmp_path):
    """Break: replay the stored plan even when the stored trade_date differs — alpha-pulse
    would discard it (trade_date mismatch) instead of reading ALREADY_DECIDED."""
    original = _entry(_run(tmp_path, "kr", KR_QUANT_ONLY))
    proc = _run(tmp_path, "kr", ["entry", "005930.KS", "20260918", "--quant-only"],
                now="2026-09-18T00:30:00+09:00", book=book_json(as_of="2026-09-18T00:20:00+09:00"))
    payload = _entry(proc)
    assert payload["reason_codes"] == ["ALREADY_DECIDED"]
    assert payload["decided_by"] == "RUNNER" and payload["degraded"] is False
    assert (payload["trade_date"], payload["signal_date"]) == ("2026-09-18", "2026-09-17")
    assert payload["shadow"] is None
    report = Path(REPORT_LINE_RE.match(proc.lines[2]).group("path"))
    assert original["plan_id"] in report.read_text(encoding="utf-8")
    assert [r["claims_key"] for r in _records(proc)] == [True, False]


def test_standard_and_quant_only_do_not_replay_each_other(tmp_path):
    """Break: drop `variant` from StoreKey — the standard entry would replay the quant-only
    shadow (or the reverse) on the same night."""
    shadow = _entry(_run(tmp_path, "kr", KR_QUANT_ONLY))
    standard = _run(tmp_path, "kr", ["entry", "005930.KS", "20260917"],
                    swing_llm={"roles": ENTER_ROLES})
    payload = _entry(standard)
    assert payload["action"] == "NO_TRADE" and payload["reason_codes"] == ["ENTRY_DISABLED"]
    assert payload["decided_by"] == "VALIDATOR" and payload["shadow"]["pm_decision"] == "ENTER"
    assert payload["plan_id"] == KR_SHADOW_PLAN_ID != shadow["plan_id"]
    again = _run(tmp_path, "kr", KR_QUANT_ONLY)
    assert _entry(again) == shadow  # the quant-only key still replays its own plan


def test_iso_and_basic_dates_same_plan(tmp_path):
    """Break: hash the raw DATE argument instead of the ISO trade_date — the two spellings
    would produce two plan ids for one decision."""
    basic = _entry(_run(tmp_path, "basic", KR_QUANT_ONLY))
    iso = _entry(_run(tmp_path, "iso", ["entry", "005930.KS", "2026-09-17", "--quant-only"]))
    assert basic["plan_id"] == iso["plan_id"]
    assert basic["trade_date"] == iso["trade_date"] == "2026-09-17"


def test_settle_contract(tmp_path):
    """Break: settle the nonrealtime store, or stop walking the bars after the fill — the
    count or the stored outcome changes."""
    _entry(_run(tmp_path, "kr", KR_QUANT_ONLY))
    proc = _run(tmp_path, "kr", ["settle", "20260925"], now="2026-09-25T23:00:00+09:00")
    summary = _settle(proc)
    assert (summary["settled"], summary["still_pending"], summary["voided"], summary["errors"]) == (
        1, 0, 0, 0)
    assert summary["as_of"] == "2026-09-25T21:30:00+09:00"
    outcomes = [r for r in _records(proc) if r["type"] == "outcome"]
    assert len(outcomes) == 1 and outcomes[0]["result"] == KR_TARGET_GOLDEN
    assert contract_reader.read_stdout(proc.stdout) == (None, None)


def test_home_untouched_and_yfinance_cache_relocated(tmp_path):
    """Break: drop configure_yfinance_cache from runner.prepare (§2.8 step 5) — yfinance's
    sqlite cache lands under HOME (`user_cache_dir()/py-yfinance`) instead of <swing_cache>."""
    proc = _run(tmp_path, "home", KR_QUANT_ONLY, probe_yfinance_cache=True)
    _entry(proc)
    home = proc.run_dir / "home"
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) == []
    assert (proc.run_dir / "cache" / "swing" / "yfinance" / "tkr-tz.db").is_file()
    assert (proc.run_dir / "cache" / "swing" / "bars" / "005930.KS-raw.csv").is_file()
    assert (proc.run_dir / "results" / "swing" / "store" / "swing_store.jsonl").is_file()
    for root in ("cache", "results"):  # nothing next to the swing trees (no long-term file)
        assert [p.name for p in (proc.run_dir / root).iterdir()] == ["swing"]


def test_long_term_reader_isolation_p1(tmp_path):
    """Break: print a bare `NO_TRADE`/`Hold` line or a `TRADE_PLAN_JSON:` line from the
    quant-only path — main.py's consumer would read a long-term decision."""
    proc = _run(tmp_path, "kr", KR_QUANT_ONLY)
    _entry(proc)
    assert contract_reader.read_stdout(proc.stdout) == (None, None)
    assert contract_reader.read_trade_plan(proc.stdout) is None


def test_fixtures_are_regenerable(tmp_path):
    """Break: edit a committed fixture by hand (or change `_synthetic`/`_fakes` without
    regenerating) — the subprocess scenarios would test data the generator no longer makes."""
    gen_swing_fixtures.write_fixtures(tmp_path)
    expected = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    committed = {
        p.relative_to(FIXTURES).as_posix()
        for sub in ("bars", "naver", "dart", "yahoo", "social")
        for p in (FIXTURES / sub).rglob("*")
        if p.is_file()
    }
    assert committed == expected == set(gen_swing_fixtures.fixture_files())
    for rel in sorted(expected):
        assert (FIXTURES / rel).read_bytes() == (tmp_path / rel).read_bytes(), rel


def test_fixture_bars_are_the_synthetic_frames():
    """Break: write the CSV prices with fixed decimals or read them without round-trip
    precision — a 1-ulp difference makes the subprocess frames differ from the in-process ones."""
    for name, frame in (("005930.KS.csv", kr_breakout_frame(with_future=True)),
                        ("_KS11.csv", kr_index_frame(with_future=True)),
                        ("ACME.csv", us_breakout_frame(partial_today=True)),
                        ("SPY.csv", us_index_frame(partial_today=True))):
        served = _fake_swing_data.read_bars(FIXTURES / "bars" / name)
        assert list(served.index.date) == list(frame.index.date), name
        pd.testing.assert_frame_equal(served.astype("float64"), frame, check_exact=True,
                                      check_names=False, check_freq=False, check_index_type=False)


def test_fake_trend_matches_the_in_process_fake():
    """Break: change the trend generator in `_fake_swing_data` (row order, page size, sign or
    the D row) — the KR cross-check would see different Naver rows than `kr_breakout_fetchers`."""
    frame = _fake_swing_data.read_bars(FIXTURES / "bars" / "005930.KS.csv")
    served = _fake_swing_data.trend_rows(frame, bizdate=date(2026, 9, 18), page_size=21)
    built = _fakes.kr_trend_payload(kr_breakout_frame(with_future=True), bizdate=date(2026, 9, 18),
                                    page_size=21)
    assert parse_trend(served, GOLDEN_NOW) == parse_trend(built, GOLDEN_NOW)
    assert len(served) == 21 and served[0]["bizdate"] == "20260917"
