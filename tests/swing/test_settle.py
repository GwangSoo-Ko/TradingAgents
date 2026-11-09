"""``settle`` (spec §6.3): counts, append-only outcomes, the operational store only,
historical DATE semantics."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from tests.swing._book_samples import book_json
from tests.swing._eval_samples import (
    KR_PLAN_ID,
    KR_SHADOW_BRACKET,
    KR_SIGNAL_DIGEST,
    KR_TARGET_GOLDEN,
    count_store_parses,
    kr_shadow_record,
    shadow_record,
)
from tests.swing._fakes import KR_INDEX, KR_TICKER, bars_from, kr_breakout_fetchers
from tests.swing._synthetic import kr_breakout_frame, kr_index_frame
from tests.swing_contract.golden import GOLDEN_NOW, GOLDEN_RUN_ID
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.settle import settle_all, settle_expiry_date
from tradingagents.swing.store import (
    SwingStore,
    operational_store_path,
    render_track_record,
    store_path_for,
)

KST = ZoneInfo("Asia/Seoul")
SETTLE_RUN_ID = "0123456789abcdef0123456789abcdef"
AS_OF_0925 = historical_as_of(date(2026, 9, 25))
CLOCK_0925 = datetime(2026, 9, 25, 23, 0, tzinfo=KST)


def _ops(root: Path) -> SwingStore:
    return SwingStore(operational_store_path(root / "results" / "swing"))


def _seed(store: SwingStore, *records: dict) -> None:
    for record in records:
        assert store.append_plan(record) is True


def _lines(store: SwingStore) -> list[str]:
    return store.path.read_text(encoding="utf-8").splitlines()


def _counts(summary) -> tuple[int, int, int, int]:
    return summary.settled, summary.still_pending, summary.voided, summary.errors


def _cfg(root: Path) -> dict:
    environ = {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}
    return build_swing_config(environ, C.RunFlags("off"))


def _settle(store: SwingStore, as_of: datetime = AS_OF_0925, **kw):
    kw.setdefault("fetchers", kr_breakout_fetchers())
    return settle_all(store, as_of=as_of, run_id=SETTLE_RUN_ID, now=CLOCK_0925, **kw)


def test_settle_counts_and_outcome(tmp_path):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    summary = _settle(store)
    assert _counts(summary) == (1, 0, 0, 0)
    assert summary.mode == "settle" and summary.run_id == SETTLE_RUN_ID
    assert summary.as_of == AS_OF_0925
    assert summary.code_version == C.CODE_VERSION
    outcome = store.outcomes()[KR_PLAN_ID]
    assert outcome["type"] == "outcome" and outcome["plan_id"] == KR_PLAN_ID
    assert outcome["result"] == KR_TARGET_GOLDEN
    assert outcome["settle_run_id"] == SETTLE_RUN_ID
    assert outcome["as_of"] == "2026-09-25T21:30:00+09:00"
    assert outcome["created_at"] == "2026-09-25T23:00:00+09:00"
    assert store.pending_for_settlement() == []


def test_settle_is_idempotent(tmp_path):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    _settle(store)
    before = _lines(store)
    again = _settle(store)
    assert _counts(again) == (0, 0, 0, 0)
    assert _lines(store) == before  # no second outcome, nothing rewritten


def test_settle_pending_then_settled(tmp_path):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    early = _settle(store, as_of=historical_as_of(date(2026, 9, 21)))
    assert _counts(early) == (0, 1, 0, 0)
    assert len(_lines(store)) == 1  # a PENDING simulation writes nothing
    later = _settle(store)
    assert _counts(later) == (1, 0, 0, 0)


def test_settle_error_is_counted(tmp_path, capsys):
    store = _ops(tmp_path)
    broken = kr_shadow_record(ticker="000660.KS", plan_id="sw1-00000000000000a2")
    _seed(store, broken, kr_shadow_record())
    base = kr_breakout_fetchers()

    def bars(symbol, *, as_of, market):
        if symbol == "000660.KS":
            raise RuntimeError("bars down for 000660.KS")
        return base.bars(symbol, as_of=as_of, market=market)

    summary = _settle(store, fetchers=dataclasses.replace(base, bars=bars))
    assert _counts(summary) == (1, 0, 0, 1)
    assert set(store.outcomes()) == {KR_PLAN_ID}
    assert "bars down for 000660.KS" in capsys.readouterr().err
    pending = [r["plan"]["plan_id"] for r in store.pending_for_settlement()]
    assert pending == ["sw1-00000000000000a2"]


def test_void_is_counted_and_recorded(tmp_path):
    store = _ops(tmp_path)
    moved = {**KR_SIGNAL_DIGEST, "signal_bar": {**KR_SIGNAL_DIGEST["signal_bar"], "c": 71400.0}}
    _seed(store, kr_shadow_record(digest=moved))
    summary = _settle(store)
    assert _counts(summary) == (0, 0, 1, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"]["status"] == C.SIM_VOID
    assert store.outcomes()[KR_PLAN_ID]["result"]["exit_class"] == "VOID_CORP_ACTION"


def test_nonrealtime_store_is_never_settled(tmp_path):
    root = tmp_path / "results" / "swing"
    nonrealtime = SwingStore(store_path_for(root, C.RunFlags("off", dev=True)))
    assert nonrealtime.path.name == "nonrealtime.jsonl"
    _seed(nonrealtime, kr_shadow_record())
    ops = SwingStore(operational_store_path(root))
    graph = SwingTradingGraph(
        _cfg(tmp_path), store=nonrealtime, ops_store=ops, clock=lambda: CLOCK_0925,
        fetchers=kr_breakout_fetchers(),
    )
    summary = graph.settle(as_of=AS_OF_0925, run_id=SETTLE_RUN_ID)
    assert _counts(summary) == (0, 0, 0, 0)
    assert nonrealtime.outcomes() == {}
    assert len(_lines(nonrealtime)) == 1
    assert not ops.path.exists()


def test_settle_same_date_after_close_equals_first_run(tmp_path):
    seen = []
    for name, clock_at in (
        ("first", datetime(2026, 9, 25, 23, 0, tzinfo=KST)),
        ("next_morning", datetime(2026, 9, 26, 10, 0, tzinfo=KST)),
    ):
        root = tmp_path / name
        ops = _ops(root)
        _seed(ops, kr_shadow_record())
        graph = SwingTradingGraph(
            _cfg(root), store=ops, ops_store=ops, clock=lambda t=clock_at: t,
            fetchers=kr_breakout_fetchers(),
        )
        summary = graph.settle(as_of=AS_OF_0925, run_id=SETTLE_RUN_ID)
        outcome = ops.outcomes()[KR_PLAN_ID]
        seen.append((summary.model_dump(mode="json"), outcome["result"], outcome["as_of"]))
    assert seen[0] == seen[1]
    assert seen[0][1] == KR_TARGET_GOLDEN


def test_settle_scores_the_record_run_entry_wrote(tmp_path):
    ops = _ops(tmp_path)
    flags = C.RunFlags("off", quant_only=True)
    cfg = build_swing_config(
        {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")},
        flags,
    )
    entry = SwingTradingGraph(
        cfg, store=ops, ops_store=ops, clock=lambda: GOLDEN_NOW, fetchers=kr_breakout_fetchers()
    ).run_entry(
        "005930.KS", "2026-09-17", as_of=GOLDEN_NOW,
        book=parse_book(book_json(), required=True, now=GOLDEN_NOW), flags=flags,
        run_id=GOLDEN_RUN_ID,
    )
    [pending] = ops.pending_for_settlement()
    assert pending["eval_source"] == C.EVAL_SHADOW
    assert pending["bracket_for_eval"] == KR_SHADOW_BRACKET  # the samples are the real record
    assert pending["brief_digest"] == KR_SIGNAL_DIGEST
    summary = SwingTradingGraph(
        cfg, store=ops, ops_store=ops, clock=lambda: CLOCK_0925, fetchers=kr_breakout_fetchers()
    ).settle(as_of=AS_OF_0925, run_id=SETTLE_RUN_ID)
    assert _counts(summary) == (1, 0, 0, 0)
    assert ops.outcomes()[entry.payload["plan_id"]]["result"] == KR_TARGET_GOLDEN


def test_settle_parses_the_store_once(tmp_path, monkeypatch):
    """F7 / R-03: one view serves the pending scan and every outcome append."""
    store = _ops(tmp_path)
    _seed(
        store,
        kr_shadow_record(),
        kr_shadow_record(ticker="000660.KS", plan_id="sw1-00000000000000a2"),
        kr_shadow_record(ticker="035420.KS", plan_id="sw1-00000000000000a3"),
    )
    parsed = count_store_parses(monkeypatch)
    summary = _settle(store)  # the fake bars know neither 000660.KS nor 035420.KS
    assert _counts(summary) == (1, 0, 0, 2)
    assert parsed.records == 3
    assert set(store.outcomes()) == {KR_PLAN_ID}


# --- F6: expiry of plans that can no longer be scored -------------------------------------------

ON_EXPIRY_DAY = historical_as_of(date(2026, 10, 14))  # kr_shadow_record() still pending/error
AFTER_EXPIRY = historical_as_of(date(2026, 10, 15))  # first settle past the expiry date
BROKEN_ID = "sw1-00000000000000a2"
VOID_FIELDS = {
    "status": "VOID",
    "exit_class": None,
    "fill_date": None,
    "fill_price": None,
    "exit_date": None,
    "exit_price": None,
    "planned_r": None,
    "realized_r": None,
    "mae_r": None,
    "mfe_r": None,
    "sessions_held": None,
    "bench_ret": None,
    "alpha": None,
    "ambiguous": False,
    "conservative_r": None,
}


def _bars_down_for(symbol: str):
    base = kr_breakout_fetchers()

    def bars(sym, *, as_of, market):
        if sym == symbol:
            raise RuntimeError(f"bars down for {sym}")
        return base.bars(sym, as_of=as_of, market=market)

    return dataclasses.replace(base, bars=bars)


def _held_bar_missing():
    """The KR breakout bars with ``Open`` NaN on 2026-09-21, the second held session."""
    stock = kr_breakout_frame(with_future=True)
    stock.loc[pd.Timestamp("2026-09-21"), "Open"] = float("nan")
    frames = {KR_TICKER: stock, KR_INDEX: kr_index_frame(with_future=True)}
    return kr_breakout_fetchers(bars=bars_from(frames))


def _void_by_expiry(store: SwingStore) -> None:
    _seed(store, kr_shadow_record())
    fetchers = _held_bar_missing()
    assert _counts(_settle(store, fetchers=fetchers)) == (0, 1, 0, 0)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=fetchers)) == (0, 0, 1, 0)


def test_expiry_date_follows_the_holding_window():
    assert settle_expiry_date(kr_shadow_record()) == date(2026, 10, 14)
    seven = kr_shadow_record(bracket_overrides={"exit_rules": {"time_stop_sessions": 7}})
    assert settle_expiry_date(seven) == date(2026, 10, 16)


def test_unfetchable_plan_is_voided_after_expiry(tmp_path, capsys):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record(), kr_shadow_record(ticker="000660.KS", plan_id=BROKEN_ID))
    fetchers = _bars_down_for("000660.KS")
    assert _counts(_settle(store, as_of=ON_EXPIRY_DAY, fetchers=fetchers)) == (1, 0, 0, 1)
    assert f"swing settle: 000660.KS {BROKEN_ID}: RuntimeError: bars down for 000660.KS" in (
        capsys.readouterr().err
    )
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=fetchers)) == (0, 0, 1, 0)
    assert capsys.readouterr().err == ""
    result = store.outcomes()[BROKEN_ID]["result"]
    assert result["status"] == "VOID" and result["exit_class"] is None
    assert result["detail"].startswith("expired: RuntimeError: bars down for 000660.KS")
    assert {k: v for k, v in result.items() if k != "detail"} == VOID_FIELDS
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN
    assert store.pending_for_settlement() == []


def test_source_outage_after_expiry_is_an_error_not_a_void(tmp_path, capsys):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())

    def yahoo_down(symbol, *, as_of, market):
        raise RuntimeError("yahoo down")

    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=kr_breakout_fetchers(bars=yahoo_down))
    assert _counts(summary) == (0, 0, 0, 1)
    assert store.outcomes() == {}
    assert len(store.pending_for_settlement()) == 1
    assert f"swing settle: 005930.KS {KR_PLAN_ID}: RuntimeError: yahoo down" in (
        capsys.readouterr().err
    )
    again = _settle(store, as_of=AFTER_EXPIRY)  # the source is back: the plan was not lost
    assert _counts(again) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN


def test_mid_run_outage_after_expiry_is_an_error_not_a_void(tmp_path):
    """A benchmark that loaded earlier in the run proves nothing once Yahoo starts refusing:
    the probe asks the source again, and after one failed probe nothing more is voided."""
    store = _ops(tmp_path)
    _seed(
        store,
        kr_shadow_record(),
        kr_shadow_record(ticker="000660.KS", plan_id=BROKEN_ID),
        kr_shadow_record(ticker="035420.KS", plan_id="sw1-00000000000000a3"),
    )
    base, calls = kr_breakout_fetchers(), []

    def bars(sym, *, as_of, market):
        calls.append(sym)
        if len(calls) > 2:  # Yahoo starts rate limiting after the first plan's two fetches
            raise RuntimeError("Too Many Requests")
        return base.bars(sym, as_of=as_of, market=market)

    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=dataclasses.replace(base, bars=bars))
    assert _counts(summary) == (1, 0, 0, 2)
    assert calls == [KR_TICKER, KR_INDEX, "000660.KS", KR_INDEX, "035420.KS"]  # one probe
    assert set(store.outcomes()) == {KR_PLAN_ID}
    assert len(store.pending_for_settlement()) == 2


def _fail_once(symbol: str):
    """The KR breakout fetchers whose first ``bars`` call for ``symbol`` raises a 429."""
    base, seen = kr_breakout_fetchers(), []

    def bars(sym, *, as_of, market):
        if sym == symbol and not seen:
            seen.append(sym)
            raise RuntimeError("Too Many Requests")
        return base.bars(sym, as_of=as_of, market=market)

    return dataclasses.replace(base, bars=bars)


def test_transient_benchmark_failure_does_not_void_a_scorable_plan(tmp_path):
    """The memo keeps the benchmark's one failure for the run; the live probe succeeds, so the
    plan is scored again on fresh frames instead of being voided with the stale exception."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=_fail_once(KR_INDEX))
    assert _counts(summary) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN


def test_transient_ticker_failure_does_not_void_a_scorable_plan(tmp_path):
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=_fail_once(KR_TICKER))
    assert _counts(summary) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN


def test_memoized_ticker_failure_does_not_void_a_second_variant_record(tmp_path):
    store = _ops(tmp_path)
    second = kr_shadow_record(plan_id=BROKEN_ID)  # same ticker: shares the memoized failure
    second["key"] = {**second["key"], "variant": C.VARIANT_STANDARD}
    _seed(store, kr_shadow_record(), second)
    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=_fail_once(KR_TICKER))
    assert _counts(summary) == (2, 0, 0, 0)
    assert store.outcomes()[BROKEN_ID]["result"] == KR_TARGET_GOLDEN


def test_expiry_probe_skips_the_same_day_cache(tmp_path):
    """The probe goes through ``live_bars`` when the fetchers have it: the per-run memo and a
    same-day bar cache (here: ``bars`` still answering) cannot vouch for the source."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record(ticker="000660.KS", plan_id=BROKEN_ID))
    probes = []

    def live_down(sym, *, as_of, market):
        probes.append(sym)
        raise RuntimeError("Too Many Requests")

    fetchers = dataclasses.replace(_bars_down_for("000660.KS"), live_bars=live_down)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=fetchers)) == (0, 0, 0, 1)
    assert probes == [KR_INDEX] and store.outcomes() == {}
    live_up = dataclasses.replace(fetchers, live_bars=kr_breakout_fetchers().bars)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=live_up)) == (0, 0, 1, 0)


def test_unreadable_market_is_voided_and_unreadable_expiry_stays_an_error(tmp_path):
    store = _ops(tmp_path)
    no_market = kr_shadow_record(ticker="000660.KS", plan_id=BROKEN_ID)
    del no_market["plan"]["market"]  # the plan's own defect: no benchmark check is possible
    no_time_stop = kr_shadow_record(
        ticker="035420.KS",
        plan_id="sw1-00000000000000a3",
        bracket_overrides={"exit_rules": {"time_stop_sessions": None}},
    )
    _seed(store, no_market, no_time_stop)
    assert _counts(_settle(store, as_of=ON_EXPIRY_DAY)) == (0, 0, 0, 2)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY)) == (0, 0, 1, 1)
    assert store.outcomes()[BROKEN_ID]["result"]["detail"] == "expired: KeyError: 'market'"
    late = historical_as_of(date(2027, 1, 4))  # no expiry date can be computed: never voided
    assert _counts(_settle(store, as_of=late)) == (0, 0, 0, 1)
    assert set(store.outcomes()) == {BROKEN_ID}


def test_permanently_pending_plan_is_voided_after_expiry(tmp_path):
    store = _ops(tmp_path)
    _void_by_expiry(store)
    result = store.outcomes()[KR_PLAN_ID]["result"]
    assert result["detail"] == "expired: a held session bar has missing values"
    assert {k: v for k, v in result.items() if k != "detail"} == VOID_FIELDS
    assert store.pending_for_settlement() == []
    # outcomes are append-only: the next run writes nothing for the voided plan
    before = _lines(store)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=_held_bar_missing())) == (
        0, 0, 0, 0)
    assert _lines(store) == before


def test_expired_void_is_not_scored_in_the_track_record(tmp_path):
    store = _ops(tmp_path)
    _void_by_expiry(store)
    assert store.track_record(as_of=AFTER_EXPIRY, ticker="005930.KS") == render_track_record(
        [], {}, as_of=AFTER_EXPIRY, ticker="005930.KS"
    )


def test_failed_outcome_write_is_an_error(tmp_path, capsys, monkeypatch):
    """Final review M13: an outcome append that raises (disk full, a concurrent writer already
    settled the plan) is this plan's error -- counted, named on stderr, and the plan stays
    pending for the next run. Break: ``continue`` after the append failure -- errors=0 and no
    stderr line for an outcome never written."""
    store = _ops(tmp_path)
    second = kr_shadow_record(plan_id=BROKEN_ID)  # the same scorable plan, standard variant
    second["key"] = {**second["key"], "variant": C.VARIANT_STANDARD}
    _seed(store, kr_shadow_record(), second)
    real_append = store.append_outcome

    def append_outcome(plan_id, outcome, **kwargs):
        if plan_id == BROKEN_ID:
            raise OSError(28, "No space left on device")
        return real_append(plan_id, outcome, **kwargs)

    monkeypatch.setattr(store, "append_outcome", append_outcome)
    assert _counts(_settle(store)) == (1, 0, 0, 1)
    err = capsys.readouterr().err
    assert f"swing settle: 005930.KS {BROKEN_ID}: OSError: [Errno 28] No space left on device" in (
        err)
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [BROKEN_ID]
    assert set(store.outcomes()) == {KR_PLAN_ID}


def test_successful_probe_replaces_the_memoized_benchmark(tmp_path, capsys):
    """Final review M14 (F6): after a live benchmark probe succeeds for an expired plan, the
    memo holds the live frame, so a later plan of the same market is scored instead of
    re-raising the run's stale benchmark failure. Break: drop the benchmark write-back -- the
    second plan becomes an error."""
    store = _ops(tmp_path)
    later = shadow_record(ticker="005930.KS", signal_date="2026-10-01", trade_date="2026-10-01",
                          plan_id="sw1-00000000000000b1", bracket=KR_SHADOW_BRACKET,
                          digest=KR_SIGNAL_DIGEST)
    _seed(store, kr_shadow_record(), later)
    summary = _settle(store, as_of=AFTER_EXPIRY, fetchers=_fail_once(KR_INDEX))
    assert _counts(summary) == (1, 1, 0, 0)
    assert capsys.readouterr().err == ""
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [
        "sw1-00000000000000b1"]
