"""P2-16: ``SwingTradingGraph.run_entry`` on the standard variant (spec §2.8 step 9, §6.2, §5.7).

Every graph here builds its clients through the scripted fake factory (``install_fake_llm``);
the golden plan ids come from ``tests/swing/_llm_states.py`` (ruling R-58).
"""

from __future__ import annotations

import copy
import dataclasses
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from tests.swing._fake_llm import (
    CRITIC_OK,
    ENTER_ROLES,
    PM_ENTER,
    LLMBook,
    install_fake_llm,
    roles_with,
)
from tests.swing._fakes import (
    US_INDEX,
    US_TICKER,
    bars_from,
    kr_breakout_fetchers,
    us_breakout_fetchers,
)
from tests.swing._llm_states import (
    BOOK,
    GOLDEN_NOW,
    GOLDEN_SHADOW,
    KR_CRITIC_REJECT_SHADOW_PLAN_ID,
    KR_DEGRADED_SHADOW_PLAN_ID,
    KR_ENTER_PLAN_ID,
    KR_PM_MISS_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    KST,
    MARKET_REF,
    US_DEGRADED_SHADOW_PLAN_ID,
    US_SHADOW_PLAN_ID,
)
from tests.swing._synthetic import append_rows, us_breakout_frame, us_index_frame
from tests.swing.test_entry_graph import ALL_ROLES, CRITIC_REJECT, MAX_PRE_PM
from tests.swing.test_reporting import NO_RATING_RE
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingRunResult, SwingTradingGraph
from tradingagents.swing.quant.builder import QuantFetchers
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.reporting import TIER_WORDS_LINE, build_swing_report_header
from tradingagents.swing.schemas import SwingEntryPlan
from tradingagents.swing.settle import settle_all
from tradingagents.swing.store import SwingStore, store_path_for

RUN_1 = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
RUN_2 = "0123456789abcdef0123456789abcdef"
RUN_3 = "fedcba9876543210fedcba9876543210"
SETTLE_RUN = "00112233445566778899aabbccddeeff"
OFF = C.RunFlags("off")
LIVE_ENTRY = C.RunFlags("entry")
QUANT_ONLY = C.RunFlags("off", quant_only=True)
ENTER_BRACKET = {k: v for k, v in GOLDEN_SHADOW.items() if k != "pm_decision"}
# the detail of a node that answered in prose twice (the helper's re-ask included)
PROSE_MISS = {"schema_calls": 0, "stop_reason": None, "output_tokens": 5, "reask": {"kind": "no_call"}}
_EXAMPLE = object()


def _graph(tmp_path: Path, *, flags: C.RunFlags = OFF,
           fetchers: QuantFetchers | None = None) -> SwingTradingGraph:
    """A fresh graph on the root under ``tmp_path`` (one process per run, as the runner does)."""
    env = {C.ENV_RESULTS_DIR: str(tmp_path / "results"), C.ENV_CACHE_DIR: str(tmp_path / "cache")}
    cfg = build_swing_config(env, flags)
    root = Path(cfg["swing_root"])
    return SwingTradingGraph(
        cfg,
        store=SwingStore(store_path_for(root, flags)),
        ops_store=SwingStore(root / "store" / "swing_store.jsonl"),
        clock=lambda: GOLDEN_NOW,
        fetchers=fetchers or kr_breakout_fetchers(),
    )


def _entry(graph: SwingTradingGraph, *, ticker: str = "005930.KS", flags: C.RunFlags = OFF,
           run_id: str = RUN_1, book=_EXAMPLE, as_of: datetime = GOLDEN_NOW,
           trade_date: str = "2026-09-17") -> SwingRunResult:
    """``run_entry`` with the §5.8 example book unless ``book`` is given (``None``: no book)."""
    return graph.run_entry(ticker, trade_date, as_of=as_of,
                           book=BOOK if book is _EXAMPLE else book, flags=flags, run_id=run_id)


def _records(graph: SwingTradingGraph) -> list[dict]:
    return list(graph.store.iter_records())


def test_kr_enter_live_entry_golden(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path, flags=LIVE_ENTRY)
    r = _entry(graph, flags=LIVE_ENTRY)
    p = r.payload
    assert (r.outcome, r.replayed, r.signal_date) == ("ENTER", False, "2026-09-17")
    assert p["plan_id"] == KR_ENTER_PLAN_ID and p["decided_by"] == "PM" and p["warnings"] == []
    assert {k: p[k] for k in ENTER_BRACKET} == ENTER_BRACKET and p["shadow"] is None
    assert p["market_ref"] == MARKET_REF and p["sources"] == dict.fromkeys(C.SOURCE_KEYS, "OK")
    SwingEntryPlan.model_validate(p)
    [record] = _records(graph)
    assert record["claims_key"] is True and record["eval_source"] == "ENTER"
    assert record["key"]["variant"] == "standard"
    assert record["bracket_for_eval"] == ENTER_BRACKET
    assert record["pm_thesis"] == PM_ENTER["thesis"]
    assert record["pm_memo"] == PM_ENTER
    assert record["recommendations"] == {
        "setup": {"overall_grade": "B", "preferred_bracket_id": "B1"},
        "catalyst": {"catalyst_bias": "supportive", "flow_bias": "accumulation"},
        "trader": {"decision": "PROPOSE", "bracket_id": "B1", "no_trade_reason": None},
        "critic": {"verdict": "acceptable", "concern_codes": []}}
    assert record["llm"] == {"requests": 8, "misses": []}
    llm = r.stats["llm"]
    assert llm["by_role"] == dict.fromkeys(ALL_ROLES, 1)
    assert (llm["requests"], llm["misses"], llm["cap"]) == (8, [], 16)
    assert (llm["input_tokens"], llm["output_tokens"]) == (80, 40)


def test_kr_live_off_is_an_entry_disabled_shadow(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path)
    r = _entry(graph)
    p = r.payload
    assert (r.outcome, p["decided_by"], p["reason_codes"]) == (
        "NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert p["plan_id"] == KR_SHADOW_PLAN_ID and p["degraded"] is False
    assert {k: v for k, v in p["shadow"].items() if k != "pm_decision"} == ENTER_BRACKET
    assert p["shadow"]["pm_decision"] == "ENTER"
    [record] = _records(graph)
    assert record["claims_key"] is True and record["eval_source"] == "SHADOW"
    assert record["bracket_for_eval"] == ENTER_BRACKET


def test_us_live_entry_is_market_shadow_only(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path, flags=LIVE_ENTRY, fetchers=us_breakout_fetchers())
    r = _entry(graph, ticker="ACME", flags=LIVE_ENTRY)
    p = r.payload
    assert (r.outcome, p["reason_codes"]) == ("NO_TRADE", ["MARKET_SHADOW_ONLY", "TOO_LATE"])
    assert p["plan_id"] == US_SHADOW_PLAN_ID and p["signal_date"] == "2026-09-16"
    assert p["shadow"]["pm_decision"] == "ENTER" and p["currency"] == "USD"


def _us_settle_fetchers() -> QuantFetchers:
    """The bars of ``test_evaluate.py::test_us_prices_are_floats_and_missing_index_day_...``."""
    bars = append_rows(
        us_breakout_frame(),
        [
            (date(2026, 9, 17), 120.00, 121.50, 119.80, 121.20, 2_000_000),
            (date(2026, 9, 18), 129.50, 130.00, 129.00, 129.80, 2_000_000),
        ],
    )
    return dataclasses.replace(
        us_breakout_fetchers(),
        bars=bars_from({US_TICKER: bars, US_INDEX: us_index_frame(partial_today=True)}),
    )


@pytest.mark.parametrize(
    ("ticker", "flags", "reason_codes", "plan_id"),
    [
        ("005930.KS", OFF, ["ENTRY_DISABLED"], KR_DEGRADED_SHADOW_PLAN_ID),
        ("ACME", LIVE_ENTRY, ["MARKET_SHADOW_ONLY", "TOO_LATE"], US_DEGRADED_SHADOW_PLAN_ID),
    ],
)
def test_degraded_shadow_claims_and_replays_without_llm(
    tmp_path, monkeypatch, ticker, flags, reason_codes, plan_id
):
    """Review Focus: a degraded shadow claims its key, replays with no LLM request and no
    client built, and is settled into the track record exactly once (spec §9 저장 row)."""
    book: LLMBook = install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_CATALYST: {"structured": "fail"}}))
    kr = ticker == "005930.KS"
    run_fetchers = kr_breakout_fetchers() if kr else us_breakout_fetchers()
    first = _entry(_graph(tmp_path, flags=flags, fetchers=run_fetchers), ticker=ticker,
                   flags=flags)
    p = first.payload
    assert (p["action"], p["reason_codes"], p["degraded"]) == ("NO_TRADE", reason_codes, True)
    assert p["warnings"] == ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["plan_id"] == plan_id and p["shadow"]["sizing"]["risk_bps_of_sleeve"] == 25
    calls, constructions = len(book.calls), len(book.constructions)
    assert calls == 9 and constructions == 2  # the catalyst asked twice; quick + deep client
    graph = _graph(tmp_path, flags=flags, fetchers=run_fetchers)
    [record] = _records(graph)
    assert record["claims_key"] is True and record["eval_source"] == "SHADOW"
    assert record["llm"] == {
        "requests": 9, "misses": [{"role": "swing_catalyst_analyst", "miss_code": "NO_TOOL_CALL",
                                   "detail": PROSE_MISS}]}
    second = _entry(graph, ticker=ticker, flags=flags, run_id=RUN_2)
    assert second.replayed is True and second.payload == p
    assert (len(book.calls), len(book.constructions)) == (calls, constructions)
    assert second.stats["llm"] == {"requests": 0, "misses": []}
    [pending] = graph.ops_store.pending_for_settlement()
    assert pending["plan"]["plan_id"] == plan_id and pending["eval_source"] == "SHADOW"
    if kr:
        as_of, settle_fetchers = historical_as_of(date(2026, 9, 25)), kr_breakout_fetchers()
    else:
        as_of, settle_fetchers = datetime(2026, 9, 19, 7, 0, tzinfo=KST), _us_settle_fetchers()
    summary = settle_all(graph.ops_store, as_of=as_of, fetchers=settle_fetchers,
                         run_id=SETTLE_RUN, now=as_of)
    assert (summary.settled, summary.still_pending, summary.voided, summary.errors) == (1, 0, 0, 0)
    standard = graph.ops_store.track_record(as_of=as_of, ticker=ticker).split(
        "QUANT-ONLY BASELINE")[0]
    assert "- BREAKOUT: n=1 settled (1 filled, 0 executed)" in standard
    assert standard.count("n=1 settled") == 1
    [ticker_line] = [ln for ln in standard.splitlines() if ln.startswith("- This ticker, last")]
    assert ticker_line.count(p["signal_date"]) == 1


@pytest.mark.parametrize(
    ("pm", "requests", "miss_code", "rerun_requests"),
    [("cut", 14, "CUT_SHORT", 10), ("fail", 15, "NO_TOOL_CALL", 11)],
)
def test_pm_cut_short_is_review_not_claimed_and_reruns(
    tmp_path, monkeypatch, pm, requests, miss_code, rerun_requests
):
    """Review Focus: a PM that stops at max_tokens (or answers in prose) after the maximal
    13-request pre-PM path is REVIEW [PM_MISS] -- not LLM_BUDGET_EXCEEDED -- claims nothing,
    and the next run on the same graph instance recomputes instead of replaying. The re-run
    asks less: the list scripts are consumed per book, so Setup, Catalyst, Trader and Critic
    answer at the first ask. Break: give the PM less than the rest of the cap (a budget
    block), or drop the per-run counter reset (the re-run starts at the first run's count and
    is blocked at the Advocate)."""
    book = install_fake_llm(
        monkeypatch, roles_with({**MAX_PRE_PM, C.ROLE_PM: {"structured": pm}}))
    graph = _graph(tmp_path)
    r = _entry(graph)
    p = r.payload
    assert (r.outcome, p["decided_by"], p["reason_codes"], p["degraded"]) == (
        "REVIEW", "PM", ["PM_MISS"], True)
    assert p["warnings"] == []
    for key in ("entry", "stop", "target", "exit_rules", "sizing", "shadow", "bracket_id"):
        assert p[key] is None, key
    assert p["plan_id"] == KR_PM_MISS_PLAN_ID
    llm = r.stats["llm"]
    detail = PROSE_MISS if pm == "fail" else {
        "schema_calls": 0, "stop_reason": "max_tokens", "output_tokens": 5}
    assert llm["misses"] == [{"role": "swing_portfolio_manager", "miss_code": miss_code,
                              "detail": detail}]
    assert llm["requests"] == requests == len(book.calls)
    assert (llm["by_role"][C.ROLE_SETUP], llm["by_role"][C.ROLE_SENTIMENT]) == (2, 3)
    [record] = _records(graph)
    assert record["claims_key"] is False and record["bracket_for_eval"] is None
    assert record["pm_thesis"] == "" and record["llm"]["requests"] == requests
    again = _entry(graph, run_id=RUN_2)
    assert again.replayed is False and again.payload["run_id"] == RUN_2
    assert again.payload["reason_codes"] == ["PM_MISS"]
    assert again.payload["plan_id"] == KR_PM_MISS_PLAN_ID
    assert again.stats["llm"]["requests"] == rerun_requests
    assert len(book.calls) == requests + rerun_requests
    records = _records(_graph(tmp_path))
    assert [rec["llm"]["requests"] for rec in records] == [requests, rerun_requests]


def test_degraded_enter_claims_and_replays_without_llm(tmp_path, monkeypatch):
    """Spec §9 저장 row, §4.4.2: a degraded but executable ENTER (KR ``LIVE=entry``, a
    Catalyst miss) claims its key, and a re-run replays the same plan with no LLM request and
    no client built (the duplicate-order guard). Break: let run_entry skip the claim of a
    degraded ENTER -- the re-run recomputes and can print a second executable ENTER."""
    book = install_fake_llm(monkeypatch, roles_with({C.ROLE_CATALYST: {"structured": "fail"}}))
    first = _entry(_graph(tmp_path, flags=LIVE_ENTRY), flags=LIVE_ENTRY)
    p = first.payload
    assert (first.outcome, p["decided_by"], p["reason_codes"], p["degraded"]) == (
        "ENTER", "PM", [], True)
    assert p["warnings"] == ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["sizing"]["risk_bps_of_sleeve"] == 25 and p["shadow"] is None
    calls, constructions = len(book.calls), len(book.constructions)
    assert (calls, constructions) == (9, 2)  # the catalyst asked twice; quick + deep client
    graph = _graph(tmp_path, flags=LIVE_ENTRY)
    [record] = _records(graph)
    assert record["claims_key"] is True and record["eval_source"] == "ENTER"
    second = _entry(graph, flags=LIVE_ENTRY, run_id=RUN_2)
    assert second.replayed is True and second.payload == p
    assert (len(book.calls), len(book.constructions)) == (calls, constructions)
    assert second.stats["llm"] == {"requests": 0, "misses": []}
    [pending] = graph.ops_store.pending_for_settlement()
    assert pending["eval_source"] == "ENTER" and pending["plan"]["plan_id"] == p["plan_id"]


def test_critic_reject_reaches_the_cio(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_CRITIC: {"structured": CRITIC_REJECT}}))
    graph = _graph(tmp_path)
    r = _entry(graph)
    assert (r.outcome, r.payload["decided_by"], r.payload["reason_codes"]) == (
        "NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert r.payload["plan_id"] == KR_CRITIC_REJECT_SHADOW_PLAN_ID
    [record] = _records(graph)
    assert record["claims_key"] is True and record["eval_source"] == "SHADOW"
    assert record["bracket_for_eval"]["sizing"]["tier"] == "reduced"
    assert record["pm_thesis"] == PM_ENTER["thesis"]
    assert C.ROLE_PM in book.roles_called()
    assert r.stats["llm"]["requests"] == 8


def test_standard_and_quant_only_do_not_replay_each_other(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    baseline = _entry(_graph(tmp_path, flags=QUANT_ONLY), flags=QUANT_ONLY)
    standard = _entry(_graph(tmp_path), run_id=RUN_2)
    again = _entry(_graph(tmp_path, flags=QUANT_ONLY), flags=QUANT_ONLY, run_id=RUN_3)
    assert baseline.replayed is False and standard.replayed is False
    assert standard.payload["decided_by"] == "VALIDATOR"
    assert standard.payload["plan_id"] == KR_SHADOW_PLAN_ID != baseline.payload["plan_id"]
    assert again.replayed is True and again.payload == baseline.payload
    records = _records(_graph(tmp_path))
    assert [r["key"]["variant"] for r in records] == ["quant_only", "standard"]
    assert baseline.stats["llm"] == {"requests": 0, "misses": []}
    assert records[0]["llm"] == {"requests": 0, "misses": []}
    assert (records[0]["pm_memo"], records[0]["recommendations"]) == (None, None)


def test_full_report_tree_for_an_llm_run(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path, flags=LIVE_ENTRY)
    r = _entry(graph, flags=LIVE_ENTRY)
    report_dir = r.report_path.parent
    files = sorted(p.relative_to(report_dir).as_posix() for p in report_dir.rglob("*.md"))
    assert files == [
        "1_quant/brief.md",
        "1_quant/pregate.md",
        "2_analysts/catalyst_flow.md",
        "2_analysts/sentiment.md",
        "2_analysts/setup.md",
        "3_debate/advocate.md",
        "3_debate/skeptic.md",
        "4_trade/risk_critic.md",
        "4_trade/risk_gate.md",
        "4_trade/trader.md",
        "5_decision/plan.md",
        "5_decision/portfolio_manager.md",
        "complete_report.md",
    ]
    assert "Bracket: B1; passed: yes" in (report_dir / "4_trade/risk_gate.md").read_text(
        encoding="utf-8")
    plan_md = (report_dir / "5_decision/plan.md").read_text(encoding="utf-8")
    assert not NO_RATING_RE.search(plan_md) and "TRADE_PLAN_JSON" not in plan_md
    assert "**Swing Decision**: ENTER (decided by PM; degraded: no)" in plan_md
    assert PM_ENTER["thesis"] in plan_md
    assert CRITIC_OK["critique"] in (report_dir / "4_trade/risk_critic.md").read_text(
        encoding="utf-8")
    complete = r.report_path.read_text(encoding="utf-8")
    header = build_swing_report_header(
        "005930.KS", graph.config, company="삼성전자", mode="entry", signal_date="2026-09-17")
    assert complete.startswith(header) and complete.endswith(f"\n{TIER_WORDS_LINE}\n")
    tier_line = f"\n{TIER_WORDS_LINE}\n"  # the last line of every file (final review F6)
    for rel in files[:-1]:
        text = (report_dir / rel).read_text(encoding="utf-8")
        assert text.endswith(tier_line) and text[:-len(tier_line)] in complete, rel


def test_trace_lines_for_llm_nodes(tmp_path, monkeypatch, capfd):
    """``--trace 1`` prints one line per node; ``--trace 2`` also the raw model text."""
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path / "one")
    graph.trace = 1
    _entry(graph)
    err = capfd.readouterr().err
    assert f"[swing 23:00:00] {C.N_SETUP} swing_setup_analyst requests=1 miss=-" in err
    assert f"[swing 23:00:00] {C.N_RISK_GATE} passed=True bracket=B1 codes=-" in err
    assert f"[swing 23:00:00] {C.N_SENTIMENT} swing_sentiment_analyst requests=1 miss=-" in err
    assert "[swing raw] " not in err
    traced = C.RunFlags("off", trace=2)
    graph = _graph(tmp_path / "two", flags=traced)
    graph.trace = 2
    _entry(graph, flags=traced)
    err = capfd.readouterr().err
    assert "[swing raw] swing_setup_analyst" in err
    assert f"[swing 23:00:00] {C.N_PM} swing_portfolio_manager requests=1 miss=-" in err


def test_a_reasked_critic_counts_two_requests_and_prints_reask(tmp_path, monkeypatch, capfd):
    """Review Focus 3: the validation re-ask inside a real LangGraph run is counted (``by_role``
    too), the node line names it, and the record keeps it under ``llm.reasks``. Break: bind the
    re-ask without the node's callbacks -- by_role stays 1."""
    bad_verdict = {**CRITIC_OK, "verdict": "maybe"}
    book = install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_CRITIC: {"structured": [bad_verdict, CRITIC_OK]}}))
    traced = C.RunFlags("off", trace=1)
    graph = _graph(tmp_path, flags=traced)
    graph.trace = 1
    r = _entry(graph, flags=traced)
    err = capfd.readouterr().err
    assert (f"[swing 23:00:00] {C.N_CRITIC} swing_risk_critic requests=2 miss=- "
            "reask=validation") in err.splitlines()
    assert "[swing error] " not in err
    assert r.stats["llm"]["by_role"][C.ROLE_CRITIC] == 2
    assert r.stats["llm"]["requests"] == 9 and r.stats["llm"]["misses"] == []
    assert C.ROLE_PM in book.roles_called() and r.payload["decided_by"] == "VALIDATOR"
    [record] = _records(graph)
    reask = {"kind": "validation", "first": {
        "schema_calls": 1, "stop_reason": None, "output_tokens": 5,
        "errors": ["verdict:literal_error"]}}
    assert record["llm"] == {"requests": 9, "misses": [],
                             "reasks": [{"role": C.ROLE_CRITIC, "detail": {"reask": reask}}]}
    assert r.stats["llm"]["reasks"] == record["llm"]["reasks"]


def test_clean_record_has_no_detail_or_reasks(tmp_path, monkeypatch):
    """Review Focus 5: a clean standard run keeps today's shapes -- three keys per log entry,
    ``{"requests", "misses"}`` in the record -- and so does its replay."""
    install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path)
    r = _entry(graph)
    log = json.loads(r.state_log_path.read_text(encoding="utf-8"))["swing_llm_log"]
    assert log and all(set(entry) == {"role", "requests", "miss_code"} for entry in log)
    [record] = _records(graph)
    assert record["llm"].keys() == {"requests", "misses"}
    assert set(r.stats["llm"]) == {"requests", "misses", "cap", "by_role", "input_tokens",
                                   "output_tokens"}
    replay = _entry(graph, run_id=RUN_2)
    assert replay.replayed is True and replay.stats["llm"] == {"requests": 0, "misses": []}


def test_historical_standard_run(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    hist = C.RunFlags("off", historical=True)
    graph = _graph(tmp_path, flags=hist)
    r = _entry(graph, flags=hist, book=None, as_of=historical_as_of(GOLDEN_NOW.date()))
    p = r.payload
    assert p["reason_codes"] == ["ENTRY_DISABLED", "HISTORICAL"] and p["degraded"] is False
    assert "SENTIMENT_NOT_PIT" in p["warnings"] and "KR_STATUS_NOT_PIT" in p["warnings"]
    assert C.ROLE_SENTIMENT not in book.roles_called()
    assert graph.store.path.name == "nonrealtime.jsonl" and graph.store.path.exists()
    assert not graph.ops_store.path.exists()


def test_workflow_names(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path)
    assert graph.workflow("quant_only") is graph.workflow("quant_only")
    assert book.constructions == []
    assert graph.workflow("standard") is graph.workflow("standard")
    assert [(c["provider"], c["model"]) for c in book.constructions] == [
        ("anthropic", "claude-sonnet-5-5"), ("anthropic", "claude-opus-5-5")]
    with pytest.raises(ValueError):
        graph.workflow("entry")
    assert book.calls == []


def test_append_race_loser_reports_its_own_llm_requests(tmp_path, monkeypatch):
    """Final review M7: a run whose append loses the race to a concurrent run replays the
    winner's lines, but SWING_STATS.llm still reports the requests this run made (they were
    spent); ``replayed`` stays true. Break: build the loser's stats from the stored winner --
    requests 0 after a full LLM run."""
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    graph = _graph(tmp_path)
    real_append = graph.store.append_plan

    def racing_append(record, **kwargs):
        rival = copy.deepcopy(record)
        rival["run_id"] = rival["plan"]["run_id"] = "f" * 32
        rival["llm"] = {"requests": 3, "misses": []}
        assert real_append(rival) is True
        return real_append(record, **kwargs)

    monkeypatch.setattr(graph.store, "append_plan", racing_append)
    r = _entry(graph)
    assert r.replayed is True and r.payload["run_id"] == "f" * 32
    assert [rec["run_id"] for rec in _records(graph)] == ["f" * 32]
    llm = r.stats["llm"]
    assert (llm["requests"], llm["misses"], llm["cap"]) == (8, [], 16) == (len(book.calls), [], 16)
    assert llm["by_role"] == dict.fromkeys(ALL_ROLES, 1)
    assert (llm["input_tokens"], llm["output_tokens"]) == (80, 40)


def test_standard_enter_answers_already_decided_for_another_trade_date(tmp_path, monkeypatch):
    """Final review M11 (spec §9): an executable ENTER claims its key; a re-run after midnight
    with only the trade date changed answers NO_TRADE [ALREADY_DECIDED] by the RUNNER with no
    executable field, no model request and no claim -- never the stored ENTER. Break: re-emit
    the stored payload on the other-trade-date branch of ``_replay``."""
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    first = _entry(_graph(tmp_path, flags=LIVE_ENTRY), flags=LIVE_ENTRY)
    assert first.outcome == "ENTER" and first.payload["plan_id"] == KR_ENTER_PLAN_ID
    calls = len(book.calls)
    after_midnight = datetime(2026, 9, 18, 0, 30, tzinfo=KST)
    second = _entry(_graph(tmp_path, flags=LIVE_ENTRY), flags=LIVE_ENTRY, run_id=RUN_2,
                    as_of=after_midnight, trade_date="2026-09-18")
    p = second.payload
    assert second.replayed is True and second.outcome == "NO_TRADE"
    assert (p["decided_by"], p["reason_codes"], p["warnings"], p["degraded"]) == (
        "RUNNER", ["ALREADY_DECIDED"], [], False)
    assert (p["trade_date"], p["signal_date"], p["run_id"]) == ("2026-09-18", "2026-09-17", RUN_2)
    for key in ("entry", "stop", "target", "exit_rules", "sizing", "shadow", "bracket_id"):
        assert p[key] is None, key
    assert len(book.calls) == calls and second.stats["llm"] == {"requests": 0, "misses": []}
    records = _records(_graph(tmp_path, flags=LIVE_ENTRY))
    assert [(rec["claims_key"], rec["plan"]["action"]) for rec in records] == [
        (True, "ENTER"), (False, "NO_TRADE")]


def test_unencodable_model_text_never_crashes_the_run(tmp_path, monkeypatch):
    """Final review M1: a PM thesis with a lone surrogate is written to the report as U+FFFD
    and to the store as its JSON escape; the run completes and claims its key, so a re-run
    replays instead of spending the LLM budget again. Break: write it raw -- rc 1 on every run
    for that ticker, each re-run calling the model again."""
    thesis = "ok \ud800 bad"
    book = install_fake_llm(monkeypatch, roles_with(
        {C.ROLE_PM: {"structured": {**PM_ENTER, "thesis": thesis}}}))
    r = _entry(_graph(tmp_path))
    assert (r.outcome, r.payload["plan_id"]) == ("NO_TRADE", KR_SHADOW_PLAN_ID)
    plan_md = (r.report_path.parent / "5_decision" / "plan.md").read_text(encoding="utf-8")
    assert "ok � bad" in plan_md
    [record] = _records(_graph(tmp_path))
    assert record["pm_thesis"] == thesis and record["claims_key"] is True
    calls = len(book.calls)
    again = _entry(_graph(tmp_path), run_id=RUN_2)
    assert again.replayed is True and len(book.calls) == calls
