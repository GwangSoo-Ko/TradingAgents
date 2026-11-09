"""Runner P1 integration (§2.8 step 5, §10 P1): quant-only entry and settle run through the
swing graph, a manage request without its stored ENTER fetches nothing (standard entry runs the
LLM workflow since P2, ``test_runner_p2.py``; manage runs since P3, ``test_runner_manage.py``),
the yfinance cache moves under ``<swing_cache>`` before any yfinance use."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pandas as pd
import yfinance

from tests.swing._book_samples import book_json
from tests.swing._eval_samples import KR_TARGET_GOLDEN
from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import FetchLog, kr_breakout_fetchers
from tests.swing._runner_helpers import (
    fixed_clock,
    input_error_codes,
    payload_of,
    run,
    swing_environ,
)
from tests.swing._synthetic import us_breakout_frame, us_index_frame
from tests.swing.test_swing_dart import FakeResponse, Recorder, corp_zip
from tests.swing_contract.golden import GOLDEN_NOW
from tradingagents.agents.context import resolve_instrument_identity
from tradingagents.dataflows import swing_dart
from tradingagents.swing import contract as C, runner
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import builder
from tradingagents.swing.store import SwingStore, operational_store_path

KR_QUANT_ONLY = ["entry", "005930.KS", "20260917", "--quant-only"]
SETTLE_CLOCK = "2026-09-25T23:00:00+09:00"
DART_KEY = "fake-dart-key-0123456789"


def _fake_kr(monkeypatch, log: FetchLog | None = None) -> None:
    monkeypatch.setattr(builder, "default_fetchers", lambda: kr_breakout_fetchers(log))


def _stats(err: str) -> dict:
    [line] = [row for row in err.splitlines() if row.startswith(C.STATS_PREFIX)]
    return json.loads(line[len(C.STATS_PREFIX):])


def _settle_summary(lines: list[str]) -> dict:
    assert len(lines) == 1 and lines[0].startswith(C.SETTLE_PREFIX)
    return json.loads(lines[0][len(C.SETTLE_PREFIX):])


def _direct_payload(root: Path) -> dict:
    """The same quant-only run straight through ``SwingTradingGraph.run_entry`` (P1-18)."""
    flags = C.RunFlags("off", quant_only=True)
    environ = {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}
    ops = SwingStore(operational_store_path(root / "results" / "swing"))
    graph = SwingTradingGraph(build_swing_config(environ, flags), store=ops, ops_store=ops,
                              clock=fixed_clock(), fetchers=kr_breakout_fetchers())
    return graph.run_entry(
        "005930.KS", "2026-09-17", as_of=GOLDEN_NOW,
        book=parse_book(book_json(), required=True, now=GOLDEN_NOW), flags=flags,
        run_id="0" * 32,
    ).payload


def _without_run_id(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "run_id"}


def test_quant_only_kr_through_runner(tmp_path, capfd, monkeypatch):
    _fake_kr(monkeypatch)
    rc, lines, err = run(capfd, KR_QUANT_ONLY, swing_environ(tmp_path / "runner", book=book_json()),
                         fixed_clock())
    assert rc == 0, err
    assert len(lines) == 3 and lines[0] == "SWING_DECISION: NO_TRADE"
    payload = payload_of(lines)
    assert _without_run_id(payload) == _without_run_id(_direct_payload(tmp_path / "direct"))
    assert payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    assert payload["decided_by"] == "QUANT_ONLY" and payload["degraded"] is False
    shadow = payload["shadow"]
    assert shadow["pm_decision"] is None
    assert (shadow["entry"]["trigger_price"], shadow["entry"]["limit_price"],
            shadow["stop"]["price"], shadow["target"]["price"]) == (72400, 73000, 70800, 80300)
    stats = _stats(err)
    assert stats["mode"] == "entry" and stats["replayed"] is False
    assert stats["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)


def test_quant_only_replay_through_runner(tmp_path, capfd, monkeypatch):
    _fake_kr(monkeypatch)
    environ = swing_environ(tmp_path, book=book_json())
    rc1, first, _ = run(capfd, KR_QUANT_ONLY, environ, fixed_clock())
    rc2, second, err2 = run(capfd, KR_QUANT_ONLY, environ, fixed_clock())
    assert rc1 == rc2 == 0
    assert second == first  # same plan_id, same run_id, same report path
    assert any(row.startswith(C.REPLAY_PREFIX) for row in err2.splitlines())
    assert _stats(err2)["replayed"] is True
    assert _stats(err2)["source_detail"] == {}


def _fake_kr_dart_status(monkeypatch, tmp_path: Path, status: str) -> None:
    """The real ``swing_dart.get_disclosures`` against a fake OpenDART answering ``status``."""
    monkeypatch.setenv("DART_API_KEY", DART_KEY)
    cache = tmp_path / "dart_cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "dart_corpcode.zip").write_bytes(corp_zip())
    monkeypatch.setattr(swing_dart, "safe_get", Recorder(
        lambda url, params: FakeResponse({"status": status, "message": "fake"})))

    def disclosures(ticker, as_of):
        return swing_dart.get_disclosures(ticker, as_of, days=60, cache_dir=cache, timeout=6.0,
                                          max_retries=2, page_count=100, max_pages=5)

    monkeypatch.setattr(builder, "default_fetchers",
                        lambda: kr_breakout_fetchers(dart_disclosures=disclosures))


def _scrub_run(lines: list[str], root: Path) -> list[str]:
    """Stdout with the per-run run_id / plan_id and the per-run results root blanked."""
    payload = payload_of(lines)
    out = []
    for line in lines:
        for value in (payload["run_id"], payload["plan_id"], str(root)):
            line = line.replace(value, "<x>")
        out.append(line)
    return out


def test_dart_failure_kind_reaches_swing_stats_only(tmp_path, capfd, monkeypatch):
    """P1-26 / §3.1: 020 and 011 differ only in SWING_STATS ``source_detail``."""
    results = {}
    for status in ("020", "011"):
        _fake_kr_dart_status(monkeypatch, tmp_path / status, status)
        root = tmp_path / status / "runner"
        rc, lines, err = run(capfd, KR_QUANT_ONLY, swing_environ(root, book=book_json()),
                             fixed_clock())
        assert rc == 0, err
        assert DART_KEY not in err and DART_KEY not in "\n".join(lines)
        results[status] = (_scrub_run(lines, root), lines, _stats(err))
    (scrub_020, lines_020, stats_020), (scrub_011, lines_011, stats_011) = (
        results["020"], results["011"])
    assert stats_020["source_detail"] == {"dart": "RATE_LIMITED"}
    assert stats_011["source_detail"] == {"dart": "KEY_ERROR"}
    assert stats_020["sources"] == stats_011["sources"]
    assert payload_of(lines_020)["reason_codes"] == ["DISCLOSURES_UNVERIFIED"]
    assert scrub_020 == scrub_011
    a, b = payload_of(lines_020), payload_of(lines_011)
    assert {k: v for k, v in a.items() if k not in ("run_id", "plan_id")} == {
        k: v for k, v in b.items() if k not in ("run_id", "plan_id")}


def test_manage_without_its_entry_plan_fetches_nothing(tmp_path, capfd, monkeypatch):
    log = FetchLog(calls=[])
    _fake_kr(monkeypatch, log)
    llm_book = install_fake_llm(monkeypatch, ENTER_ROLES)
    environ = swing_environ(tmp_path, book=book_json())
    rc, lines, err = run(capfd, ["manage", "247540.KQ", "swp-0001", "20260917"], environ,
                         fixed_clock())
    assert (rc, lines) == (3, [])
    assert input_error_codes(err) == ["ENTRY_PLAN_NOT_FOUND"]
    assert log.calls == []  # the lookup comes before any data
    assert llm_book.calls == [] and llm_book.constructions == []  # and before any model


def test_settle_through_runner(tmp_path, capfd, monkeypatch):
    _fake_kr(monkeypatch)
    rc, _, err = run(capfd, KR_QUANT_ONLY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0, err
    rc, lines, err = run(capfd, ["settle", "20260925"], swing_environ(tmp_path),
                         fixed_clock(SETTLE_CLOCK))
    assert rc == 0, err
    summary = _settle_summary(lines)
    assert (summary["settled"], summary["still_pending"], summary["voided"], summary["errors"]) == (
        1, 0, 0, 0)
    assert summary["as_of"] == "2026-09-25T21:30:00+09:00"
    ops = SwingStore(operational_store_path(tmp_path / "results" / "swing"))
    [outcome] = ops.outcomes().values()
    assert outcome["result"] == KR_TARGET_GOLDEN
    rc, lines, _ = run(capfd, ["settle", "20260925"], swing_environ(tmp_path),
                       fixed_clock("2026-09-25T23:30:00+09:00"))
    assert rc == 0 and _settle_summary(lines)["settled"] == 0  # a plan settles once


def test_settle_before_the_date_close_is_refused_then_matches(tmp_path, capfd, monkeypatch):
    """§9 test_settle: ``settle DATE`` before DATE 21:30 KST is rc 3 and writes no outcome; the
    rerun after 21:30 gives the outcome a first run after 21:30 gives."""
    _fake_kr(monkeypatch)
    rc, _, err = run(capfd, KR_QUANT_ONLY, swing_environ(tmp_path, book=book_json()), fixed_clock())
    assert rc == 0, err
    store_file = operational_store_path(tmp_path / "results" / "swing")
    before = store_file.read_bytes()
    rc, lines, err = run(capfd, ["settle", "20260925"], swing_environ(tmp_path),
                         fixed_clock("2026-09-25T14:00:00+09:00"))
    assert rc == 3 and lines == []
    assert input_error_codes(err) == ["DATE_INVALID"]
    assert store_file.read_bytes() == before
    assert SwingStore(store_file).outcomes() == {}
    rc, lines, err = run(capfd, ["settle", "20260925"], swing_environ(tmp_path),
                         fixed_clock(SETTLE_CLOCK))
    assert rc == 0, err
    assert _settle_summary(lines)["settled"] == 1
    [outcome] = SwingStore(store_file).outcomes().values()
    assert outcome["result"] == KR_TARGET_GOLDEN


def test_yfinance_cache_configured_before_any_yfinance_use(tmp_path, capfd, monkeypatch):
    events: list[tuple[str, str]] = []
    real_set_location = yfinance.set_tz_cache_location
    frames = {"ACME": us_breakout_frame(partial_today=True),
              "SPY": us_index_frame(partial_today=True)}

    def set_location(path):
        events.append(("set_tz_cache_location", str(path)))
        real_set_location(path)

    def download(tickers, *args, **kwargs):
        events.append(("download", tickers))
        return frames[tickers].copy()

    class FakeTicker:
        def __init__(self, symbol, *args, **kwargs):
            events.append(("Ticker", symbol))

        @property
        def info(self):
            return {"quoteType": "EQUITY", "longName": "Acme Corp", "currency": "USD"}

        def get_earnings_dates(self, limit=12, offset=0):
            when = pd.to_datetime(["2026-10-29T16:30:00-04:00", "2026-07-29T16:30:00-04:00"],
                                  utc=True)
            index = pd.DatetimeIndex(when).tz_convert("America/New_York")
            return pd.DataFrame({"EPS Estimate": [float("nan")] * 2}, index=index)

        def get_news(self, count=10, tab="news"):
            return []

    monkeypatch.setattr(yfinance, "set_tz_cache_location", set_location)
    monkeypatch.setattr(yfinance, "download", download)
    monkeypatch.setattr(yfinance, "Ticker", FakeTicker)
    resolve_instrument_identity.cache_clear()
    try:
        rc, lines, err = run(capfd, ["entry", "ACME", "20260917", "--quant-only"],
                             swing_environ(tmp_path, book=book_json()), fixed_clock())
    finally:
        resolve_instrument_identity.cache_clear()
    assert rc == 0, err
    assert lines[0] == "SWING_DECISION: NO_TRADE"
    assert payload_of(lines)["signal_date"] == "2026-09-16"
    expected_location = str((tmp_path / "cache" / "swing" / "yfinance").resolve())
    assert events[0] == ("set_tz_cache_location", expected_location)
    later = [kind for kind, _ in events[1:]]
    assert "download" in later and "Ticker" in later
    assert "set_tz_cache_location" not in later


def test_quant_only_dev_without_book(tmp_path, capfd, monkeypatch):
    _fake_kr(monkeypatch)
    rc, lines, err = run(capfd, ["entry", "005930.KS", "--quant-only", "--dev"],
                         swing_environ(tmp_path), fixed_clock())
    assert rc == 0, err
    assert payload_of(lines)["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED", "DEV_MODE"]
    store_dir = tmp_path / "results" / "swing" / "store"
    rows = (store_dir / "nonrealtime.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(row) for row in rows if row.strip()]
    assert len(records) == 1
    assert records[0]["key"]["variant"] == C.VARIANT_QUANT_ONLY and records[0]["claims_key"] is True
    assert not (store_dir / "swing_store.jsonl").exists()


def test_runner_imports_every_swing_module_at_top():
    path = Path(runner.__file__)
    imported: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    swing_dir = path.parent
    modules = {
        "tradingagents.swing." + ".".join(p.relative_to(swing_dir).with_suffix("").parts)
        for p in swing_dir.rglob("*.py")
        if p.name not in ("__init__.py", "runner.py")
    }
    assert sorted(modules - imported) == []
    assert "tradingagents.dataflows.swing_bars" in imported
