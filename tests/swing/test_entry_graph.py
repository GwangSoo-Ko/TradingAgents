"""P2-15: the LLM entry workflow end to end on scripted models (spec §9 graph rows, §4.5, §5.6).

Every run goes through ``build_entry_workflow(...).compile().invoke`` with the request counter in
the invoke config, exactly as ``SwingTradingGraph`` runs it; the scripted fake attributes each
call to its node. Tests that pin a warning code spell it in their own body (warning registry).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import (
    CATALYST_OK,
    CRITIC_OK,
    ENTER_ROLES,
    PM_ENTER,
    PM_PASS,
    SETUP_B1,
    SETUP_NONE,
    TRADER_B1,
    LLMBook,
    install_fake_llm,
    roles_with,
)
from tests.swing._fakes import kr_breakout_fetchers, us_breakout_fetchers
from tests.swing._llm_states import (
    BOOK,
    GOLDEN_NOW,
    KR_CRITIC_REJECT_SHADOW_PLAN_ID,
    KR_DEGRADED_SHADOW_PLAN_ID,
    KR_ENTER_PLAN_ID,
    KR_NO_SETUP_SHADOW_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    KST,
    RUN_ID,
    SENTIMENT_TEXT,
    US_SHADOW_PLAN_ID,
)
from tradingagents.agents.context import build_instrument_context
from tradingagents.dataflows.config import run_config
from tradingagents.dataflows.swing_dart import DartList
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import SwingCallCounter
from tradingagents.swing.agents.picks import SwingPMPick
from tradingagents.swing.book import ParsedBook, book_to_state, parse_book
from tradingagents.swing.quant.builder import QuantFetchers
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.quant.types import GateResult
from tradingagents.swing.setup import build_entry_workflow, build_quant_only_workflow
from tradingagents.swing.state import initial_state

OFF = C.RunFlags("off")
LIVE_ENTRY = C.RunFlags("entry")
LIVE_FULL = C.RunFlags("full")
KR = "005930.KS"
US = "ACME"
ALL_ROLES = (
    C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_ADVOCATE, C.ROLE_SKEPTIC,
    C.ROLE_TRADER, C.ROLE_CRITIC, C.ROLE_PM,
)
TRADER_PASS = {"decision": "NO_TRADE", "bracket_id": "B1", "no_trade_reason": "skeptic_stronger",
               "rationale": "The skeptic's case is stronger tonight."}
CRITIC_REJECT = {"verdict": "reject", "concern_codes": ["gap_risk"],
                 "critique": "An earnings gap would jump the stop."}
KOREAN_FREE_TEXT = "**전반적 심리:** **강세** (점수: 6.2/10)\n**신뢰도:** 보통"
# The maximal pre-PM path (spec §4.5): every structured node re-asked once, the reused
# sentiment node's structured ask, re-ask and free-text retry -- 13 requests before the PM.
MAX_PRE_PM = {
    C.ROLE_SETUP: {"structured": ["fail", SETUP_B1]},
    C.ROLE_CATALYST: {"structured": ["fail", CATALYST_OK]},
    C.ROLE_SENTIMENT: {"structured": "fail", "text": SENTIMENT_TEXT},
    C.ROLE_TRADER: {"structured": ["fail", TRADER_B1]},
    C.ROLE_CRITIC: {"structured": ["fail", CRITIC_OK]},
}


def _run(
    monkeypatch,
    roles: Mapping[str, Mapping[str, Any]] = ENTER_ROLES,
    *,
    ticker: str = KR,
    flags: C.RunFlags = OFF,
    cap: int = 16,
    fetchers: QuantFetchers | None = None,
    swing_book: ParsedBook | None = BOOK,
    as_of: datetime = GOLDEN_NOW,
    trade_date: str = "2026-09-17",
) -> tuple[dict, LLMBook]:
    """One compiled entry workflow on scripted models; returns (final state, the LLM book)."""
    book = install_fake_llm(monkeypatch, roles)
    counter = SwingCallCounter(cap=cap)
    if fetchers is None:
        kr = C.market_of(ticker) == C.MARKET_KR
        fetchers = kr_breakout_fetchers() if kr else us_breakout_fetchers()
    app = build_entry_workflow(
        fetchers=fetchers, clock=lambda: as_of, llm_for=lambda role: book.llm(), counter=counter
    ).compile()
    state = initial_state(
        ticker=ticker,
        trade_date=trade_date,
        mode=C.MODE_ENTRY,
        run_id=RUN_ID,
        as_of=as_of,
        flags=flags,
        book=book_to_state(swing_book.book) if swing_book else None,
        position=None,
        manage_since=None,
        track_record="",
        instrument_context=build_instrument_context(ticker),
    )
    final = app.invoke(state, config={"callbacks": [counter]})
    return final, book


def _plan(final: Mapping[str, Any]) -> dict:
    return final["swing_plan"]


def _outcome(final: Mapping[str, Any]) -> tuple[str, str, list[str]]:
    p = _plan(final)
    return p["action"], p["decided_by"], p["reason_codes"]


def _log_entry(final: Mapping[str, Any], role: str) -> dict:
    entries = [e for e in final["swing_llm_log"] if e["role"] == role]
    assert len(entries) == 1, (role, final["swing_llm_log"])
    return entries[0]


def _pm_bodies(book: LLMBook) -> list[str]:
    return ["\n".join(content for _, content in prompt) for prompt in book.prompts(C.ROLE_PM)]


def test_role_multisets_per_path(monkeypatch):
    rate_limited = DartList(status="UNAVAILABLE", filings=(), detail="RATE_LIMITED",
                            pages_fetched=1)
    final, book = _run(monkeypatch,
                       fetchers=kr_breakout_fetchers(dart_disclosures=lambda t, a: rate_limited))
    assert _outcome(final) == ("NO_TRADE", "PRE_GATE", ["DISCLOSURES_UNVERIFIED"])
    assert book.roles_called() == [] and final["swing_llm_log"] == []
    final, book = _run(monkeypatch, roles_with({C.ROLE_SETUP: {"structured": SETUP_NONE}}))
    assert sorted(book.roles_called()) == sorted(ALL_ROLES)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert _plan(final)["warnings"] == ["TIER_REDUCED_SETUP_C"]
    assert _plan(final)["plan_id"] == KR_NO_SETUP_SHADOW_PLAN_ID
    final, book = _run(monkeypatch, roles_with({C.ROLE_TRADER: {"structured": TRADER_PASS}}))
    assert sorted(book.roles_called()) == sorted(ALL_ROLES)
    final, book = _run(monkeypatch, roles_with({C.ROLE_CRITIC: {"structured": CRITIC_REJECT}}))
    assert sorted(book.roles_called()) == sorted(ALL_ROLES)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert _plan(final)["warnings"] == ["TIER_REDUCED_CRITIC"]
    assert _plan(final)["plan_id"] == KR_CRITIC_REJECT_SHADOW_PLAN_ID
    final, book = _run(monkeypatch)
    assert sorted(book.roles_called()) == sorted(ALL_ROLES)
    assert [e["role"] for e in final["swing_llm_log"]] == list(ALL_ROLES)
    assert all(e["requests"] == 1 and e["miss_code"] is None for e in final["swing_llm_log"])


def test_gating_misses_are_review_with_their_code(monkeypatch):
    for role, code, stage in (
        (C.ROLE_SETUP, "SETUP_ANALYST_MISS", "SETUP_ANALYST"),
        (C.ROLE_TRADER, "TRADER_MISS", "TRADER"),
        (C.ROLE_CRITIC, "CRITIC_MISS", "RISK_CRITIC"),
        (C.ROLE_PM, "PM_MISS", "PM"),
    ):
        final, _ = _run(monkeypatch, roles_with({role: {"structured": "fail"}}))
        assert _outcome(final) == ("REVIEW", stage, [code]), role
        assert _plan(final)["degraded"] is True and final["swing_eval"] is None
        entry = _log_entry(final, role)
        assert (entry["requests"], entry["miss_code"]) == (2, "NO_TOOL_CALL"), role
    final, _ = _run(monkeypatch, roles_with({C.ROLE_PM: {"structured": "cut"}}))
    assert _outcome(final) == ("REVIEW", "PM", ["PM_MISS"])
    assert _log_entry(final, C.ROLE_PM) == {
        "role": "swing_portfolio_manager", "requests": 1, "miss_code": "CUT_SHORT",
        "detail": {"schema_calls": 0, "stop_reason": "max_tokens", "output_tokens": 5}}
    final, _ = _run(monkeypatch, roles_with({C.ROLE_TRADER: {"structured": "raise"}}))
    assert _outcome(final) == ("REVIEW", "TRADER", ["TRADER_MISS"])
    assert _log_entry(final, C.ROLE_TRADER)["miss_code"] == "LLM_ERROR"


def test_gating_misses_carry_the_evidence_misses_before_them(monkeypatch):
    """Final review M12: a gating miss after the evidence nodes keeps their misses as warnings
    (a Catalyst miss rides on the Trader, Critic and PM REVIEW); a Setup miss comes before them.
    Break: ``_review_miss`` drops ``extra_warnings`` on the ``<ROLE>_MISS`` branch."""
    catalyst_miss = {C.ROLE_CATALYST: {"structured": "fail"}}
    for role, code, stage, warnings in (
        (C.ROLE_SETUP, "SETUP_ANALYST_MISS", "SETUP_ANALYST", []),
        (C.ROLE_TRADER, "TRADER_MISS", "TRADER", ["CATALYST_ANALYST_MISS"]),
        (C.ROLE_CRITIC, "CRITIC_MISS", "RISK_CRITIC", ["CATALYST_ANALYST_MISS"]),
        (C.ROLE_PM, "PM_MISS", "PM", ["CATALYST_ANALYST_MISS"]),
    ):
        final, _ = _run(monkeypatch, roles_with({**catalyst_miss, role: {"structured": "fail"}}))
        assert _outcome(final) == ("REVIEW", stage, [code]), role
        assert _plan(final)["warnings"] == warnings, role
        assert _plan(final)["degraded"] is True and final["swing_eval"] is None


def test_two_answers_in_one_reply_are_a_miss(monkeypatch):
    """Final review F1: a judgement node whose reply calls its schema tool twice (a PM ENTER and
    a NO_TRADE, a Critic "acceptable" and "reject", two Trader brackets) is a SCHEMA_INVALID
    miss, never its first call: REVIEW for a gating node, an evidence miss for the Catalyst
    node. Break: take the first call -- the run ENTERs on the superseded answer."""
    for role, calls, outcome in (
        (C.ROLE_PM, [PM_ENTER, PM_PASS], ("REVIEW", "PM", ["PM_MISS"])),
        (C.ROLE_PM, [PM_PASS, PM_ENTER], ("REVIEW", "PM", ["PM_MISS"])),
        (C.ROLE_CRITIC, [CRITIC_OK, CRITIC_REJECT], ("REVIEW", "RISK_CRITIC", ["CRITIC_MISS"])),
        (C.ROLE_TRADER, [TRADER_B1, {**TRADER_B1, "bracket_id": "B2"}],
         ("REVIEW", "TRADER", ["TRADER_MISS"])),
        (C.ROLE_SETUP, [SETUP_B1, SETUP_NONE], ("REVIEW", "SETUP_ANALYST", ["SETUP_ANALYST_MISS"])),
    ):
        final, book = _run(monkeypatch, roles_with({role: {"structured": {"tool_calls": calls}}}),
                           flags=LIVE_ENTRY)
        assert _outcome(final) == outcome, (role, calls)
        assert _log_entry(final, role) == {
            "role": role, "requests": 1, "miss_code": "SCHEMA_INVALID",
            "detail": {"schema_calls": 2, "stop_reason": None, "output_tokens": 5}}
        assert _plan(final)["degraded"] is True and final["swing_eval"] is None
        assert _plan(final)["entry"] is None
        if role == C.ROLE_CRITIC:
            assert C.ROLE_PM not in book.roles_called()
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_CATALYST: {"structured": {"tool_calls": [CATALYST_OK, CATALYST_OK]}}}),
        flags=LIVE_ENTRY)
    assert _outcome(final) == ("ENTER", "PM", [])
    assert _plan(final)["warnings"] == ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]


def test_debater_refusal_is_debate_incomplete(monkeypatch):
    """Final review M4: a refused debater reply (``stop_reason`` refusal, with text) is no
    argument: DEBATE_INCOMPLETE and the reduced tier. Break: ``CUT_SHORT_STOP_REASONS =
    ("max_tokens",)`` -- the refusal is an argument and the ENTER is sized at standard."""
    final, _ = _run(monkeypatch, roles_with({C.ROLE_ADVOCATE: {"text": "refuse"}}),
                    flags=LIVE_ENTRY)
    p = _plan(final)
    assert _outcome(final) == ("ENTER", "PM", [])
    assert p["warnings"] == ["DEBATE_INCOMPLETE", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["degraded"] is True and p["sizing"]["tier"] == "reduced"
    assert final["swing_debate"]["advocate"] == ""
    assert _log_entry(final, C.ROLE_ADVOCATE) == {"role": "swing_long_advocate", "requests": 1,
                                                  "miss_code": "CUT_SHORT"}


def test_risk_gate_exception_is_reported_and_fails_closed(monkeypatch, capsys):
    """Final review F4: a Risk Gate exception still fails closed (NO_TRADE [VALIDATION_FAILED],
    no Critic, no PM) and names its type on stderr; the message only from --trace 1. M2: the
    VALIDATION_FAILED keeps the evidence misses of the nodes before the gate."""
    def gate_bug(*args, **kwargs):
        raise ZeroDivisionError("gate bug: division by zero in rr_net")

    monkeypatch.setattr("tradingagents.swing.setup.gates.check_bracket", gate_bug)
    final, book = _run(monkeypatch, flags=LIVE_ENTRY)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"])
    assert final["swing_gate"] == {"passed": False, "codes": [], "bracket_id": "B1"}
    assert C.ROLE_CRITIC not in book.roles_called() and _plan(final)["warnings"] == []
    err = capsys.readouterr().err
    assert "[swing error] Swing Risk Gate: VALIDATION_FAILED ZeroDivisionError\n" in err
    assert "gate bug" not in err
    final, _ = _run(monkeypatch, roles_with({C.ROLE_CATALYST: {"structured": "fail"}}),
                    flags=C.RunFlags("entry", trace=1))
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"])
    assert _plan(final)["warnings"] == ["CATALYST_ANALYST_MISS"]
    assert ("[swing error] Swing Risk Gate: VALIDATION_FAILED ZeroDivisionError: gate bug: "
            "division by zero in rr_net\n") in capsys.readouterr().err


def test_node_exceptions_name_their_type_on_stderr(monkeypatch, capsys):
    """Final review F2: every swing LLM node that turns an exception into LLM_ERROR names the
    exception type on stderr -- the structured judgement nodes, the debaters and the sentiment
    wrapper -- and a clean run writes no such line."""
    _run(monkeypatch)
    assert "[swing error]" not in capsys.readouterr().err
    for role in (C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_TRADER, C.ROLE_CRITIC, C.ROLE_PM):
        _run(monkeypatch, roles_with({role: {"structured": "raise"}}))
        assert f"[swing error] {role}: LLM_ERROR RuntimeError\n" in capsys.readouterr().err
    for role in (C.ROLE_ADVOCATE, C.ROLE_SKEPTIC):
        final, _ = _run(monkeypatch, roles_with({role: {"text": "raise"}}))
        assert _log_entry(final, role)["miss_code"] == "LLM_ERROR"
        assert f"[swing error] {role}: LLM_ERROR RuntimeError\n" in capsys.readouterr().err
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_SENTIMENT: {"structured": "raise", "text": "raise"}}))
    assert _log_entry(final, C.ROLE_SENTIMENT)["miss_code"] == "LLM_ERROR"
    assert "[swing error] swing_sentiment_analyst: LLM_ERROR RuntimeError\n" in (
        capsys.readouterr().err)


def test_budget_exceeded_precedes_role_miss(monkeypatch):
    for cap, role in ((0, C.ROLE_SETUP), (5, C.ROLE_TRADER), (6, C.ROLE_CRITIC), (7, C.ROLE_PM)):
        final, book = _run(monkeypatch, cap=cap)
        assert _outcome(final) == ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"]), cap
        assert _plan(final)["warnings"] == [] and _plan(final)["degraded"] is True
        assert _log_entry(final, role) == {
            "role": role, "requests": 0, "miss_code": "LLM_BUDGET_EXCEEDED"}
        assert role not in book.roles_called() and len(book.calls) == cap
        if cap:
            assert _log_entry(final, C.ROLE_SENTIMENT)["requests"] == 1
    final, book = _run(monkeypatch, cap=3)
    assert _outcome(final) == ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"])
    assert _plan(final)["warnings"] == ["DEBATE_INCOMPLETE"]
    assert final["swing_debate"] == {"advocate": "", "skeptic": ""}
    assert _log_entry(final, C.ROLE_SENTIMENT)["requests"] == 1
    for role in (C.ROLE_ADVOCATE, C.ROLE_SKEPTIC, C.ROLE_TRADER):
        assert _log_entry(final, role)["miss_code"] == "LLM_BUDGET_EXCEEDED"
    assert sorted(book.roles_called()) == sorted(ALL_ROLES[:3])


def test_worst_case_path_fits_the_cap(monkeypatch):
    """§4.5: the longest ENTRY path -- five structured nodes re-asked once each, the sentiment
    node's three requests, two debaters -- is 15 requests and fits the cap of 16 with a clean
    ENTER, the same plan as the one-ask path. Break: count a re-ask twice, lower the cap or
    give the PM less than the rest of it -- the run turns into REVIEW [LLM_BUDGET_EXCEEDED]."""
    final, book = _run(monkeypatch, roles_with(
        {**MAX_PRE_PM, C.ROLE_PM: {"structured": ["fail", PM_ENTER]}}), flags=LIVE_ENTRY)
    assert _outcome(final) == ("ENTER", "PM", [])
    assert _plan(final)["warnings"] == [] and _plan(final)["plan_id"] == KR_ENTER_PLAN_ID
    log = final["swing_llm_log"]
    assert [e["role"] for e in log] == list(ALL_ROLES)
    assert [e["requests"] for e in log] == [2, 2, 3, 1, 1, 2, 2, 2]
    assert sum(e["requests"] for e in log) == 15 == len(book.calls)
    assert all(e["miss_code"] is None for e in log)


def test_evidence_miss_warns_degrades_and_still_enters(monkeypatch):
    for overrides, warnings in (
        ({C.ROLE_CATALYST: {"structured": "fail"}},
         ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]),
        ({C.ROLE_SENTIMENT: {"structured": "fail", "text": "prose"}},
         ["SENTIMENT_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]),
        ({C.ROLE_ADVOCATE: {"text": ""}},
         ["DEBATE_INCOMPLETE", "TIER_REDUCED_EVIDENCE_MISS"]),
    ):
        final, book = _run(monkeypatch, roles_with(overrides), flags=LIVE_ENTRY)
        p = _plan(final)
        assert _outcome(final) == ("ENTER", "PM", []), overrides
        assert p["warnings"] == warnings and p["degraded"] is True
        assert p["sizing"]["tier"] == "reduced" and p["sizing"]["risk_bps_of_sleeve"] == 25
        assert final["swing_eval"] == {"eval_source": "ENTER", "bracket_id": "B1"}
        assert len(book.prompts(C.ROLE_PM)) == 1


def test_live_off_shadow_keeps_the_enter_candidates_degraded(monkeypatch):
    final, _ = _run(monkeypatch, roles_with({C.ROLE_CATALYST: {"structured": "fail"}}))
    p = _plan(final)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert p["degraded"] is True and p["plan_id"] == KR_DEGRADED_SHADOW_PLAN_ID
    assert p["warnings"] == ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["shadow"]["pm_decision"] == "ENTER" and p["shadow"]["sizing"]["tier"] == "reduced"
    assert final["swing_eval"] == {"eval_source": "SHADOW", "bracket_id": "B1"}


def test_a_risk_gate_refusal_after_the_evidence_nodes_carries_their_misses(monkeypatch):
    catalyst_miss = {C.ROLE_CATALYST: {"structured": "fail"}}
    monkeypatch.setattr(
        "tradingagents.swing.setup.gates.check_bracket",
        lambda *args, **kwargs: GateResult(False, ("RG_RR",), degraded=True),
    )
    final, book = _run(monkeypatch, roles_with(catalyst_miss))
    assert _outcome(final) == ("NO_TRADE", "RISK_GATE", ["RG_RR"])
    assert _plan(final)["warnings"] == ["CATALYST_ANALYST_MISS"]
    assert final["swing_gate"] == {"passed": False, "codes": ["RG_RR"], "bracket_id": "B1"}
    assert C.ROLE_CRITIC not in book.roles_called()


def test_the_cio_decides_after_every_advisory_refusal(monkeypatch):
    for overrides in (
        {C.ROLE_SETUP: {"structured": SETUP_NONE}},
        {C.ROLE_TRADER: {"structured": TRADER_PASS}},
        {C.ROLE_CRITIC: {"structured": CRITIC_REJECT}},
    ):
        final, book = _run(monkeypatch, roles_with(overrides))
        assert C.ROLE_PM in book.roles_called(), overrides
        assert final["swing_pm_obj"] == PM_ENTER, overrides


def test_pm_schema_has_no_bracket_id():
    assert set(SwingPMPick.model_fields) == {
        "decision", "risk_tier", "reduced_for", "no_trade_reason", "decisive_evidence",
        "objections", "would_be_wrong_if", "thesis"}


def test_forced_tier_reasons(monkeypatch):
    long_term = parse_book(book_json(long_term_tickers=["005930.KS"]), required=True, now=None)
    for overrides, swing_book, warnings in (
        ({C.ROLE_SETUP: {"structured": {**SETUP_B1, "overall_grade": "C"}}}, BOOK,
         ["TIER_REDUCED_SETUP_C"]),
        ({C.ROLE_SETUP: {"structured": SETUP_NONE}}, BOOK, ["TIER_REDUCED_SETUP_C"]),
        ({C.ROLE_CATALYST: {"structured": {**CATALYST_OK, "catalyst_bias": "adverse"}}}, BOOK,
         ["TIER_REDUCED_CATALYST"]),
        ({C.ROLE_CATALYST: {"structured": {**CATALYST_OK, "catalyst_bias": "binary_risk"}}},
         BOOK, ["TIER_REDUCED_CATALYST"]),
        ({C.ROLE_CRITIC: {"structured": {**CRITIC_OK, "verdict": "reduce_risk"}}}, BOOK,
         ["TIER_REDUCED_CRITIC"]),
        ({C.ROLE_CRITIC: {"structured": CRITIC_REJECT}}, BOOK, ["TIER_REDUCED_CRITIC"]),
        ({C.ROLE_PM: {"structured": {**PM_ENTER, "risk_tier": "reduced",
                                     "reduced_for": ["gap_risk"]}}}, BOOK,
         ["TIER_REDUCED_PM"]),
        ({}, long_term, ["TIER_REDUCED_LONG_TERM"]),
    ):
        final, _ = _run(monkeypatch, roles_with(overrides), flags=LIVE_ENTRY, swing_book=swing_book)
        p = _plan(final)
        assert _outcome(final) == ("ENTER", "PM", []), warnings
        assert p["warnings"] == warnings and p["degraded"] is False
        assert p["sizing"]["tier"] == "reduced" and p["sizing"]["risk_bps_of_sleeve"] == 25


def test_a_null_pm_reason_is_a_miss_and_other_is_pm_other(monkeypatch):
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_PM: {"structured": {**PM_PASS, "no_trade_reason": None}}}))
    assert _outcome(final) == ("REVIEW", "PM", ["PM_MISS"])
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_PM: {"structured": {**PM_PASS, "no_trade_reason": "other"}}}))
    assert _outcome(final) == ("NO_TRADE", "PM", ["PM_OTHER"])
    final, _ = _run(monkeypatch, roles_with({C.ROLE_PM: {"structured": PM_PASS}}))
    assert _outcome(final) == ("NO_TRADE", "PM", ["PM_REGIME"])
    assert _plan(final)["degraded"] is False and _plan(final)["shadow"] is None


def test_memo_misses_are_review(monkeypatch):
    # a memo that fails the model validator (P4B3-03) or the coverage check (P4B3-06) is re-asked
    # once; the same memo again is a PM miss after 2 requests
    for memo, expected in (({**PM_ENTER, "objections": []}, (2, "SCHEMA_INVALID")),
                           ({**PM_ENTER, "risk_tier": "reduced"}, (2, "SCHEMA_INVALID"))):
        final, _ = _run(monkeypatch, roles_with({C.ROLE_PM: {"structured": memo}}))
        assert _outcome(final) == ("REVIEW", "PM", ["PM_MISS"]), memo
        entry = _log_entry(final, C.ROLE_PM)
        assert (entry["requests"], entry["miss_code"]) == expected, memo


def test_counterfactual_brackets(monkeypatch):
    trader_b2 = {**TRADER_B1, "bracket_id": "B2", "rationale": "B2 gives the wider stop."}
    for overrides, bracket_id in (
        ({C.ROLE_SETUP: {"structured": {**SETUP_NONE, "preferred_bracket_id": "B2"}},
          C.ROLE_PM: {"structured": PM_PASS}}, "B1"),
        ({C.ROLE_TRADER: {"structured": {**TRADER_PASS, "bracket_id": "B2"}},
          C.ROLE_PM: {"structured": PM_PASS}}, "B2"),
        ({C.ROLE_TRADER: {"structured": TRADER_PASS}, C.ROLE_PM: {"structured": PM_PASS}}, "B1"),
        ({C.ROLE_SETUP: {"structured": {**SETUP_B1, "preferred_bracket_id": "B2"}},
          C.ROLE_TRADER: {"structured": TRADER_PASS}, C.ROLE_PM: {"structured": PM_PASS}}, "B1"),
        ({C.ROLE_CRITIC: {"structured": CRITIC_REJECT}, C.ROLE_PM: {"structured": PM_PASS}},
         "B1"),
        ({C.ROLE_TRADER: {"structured": trader_b2}, C.ROLE_PM: {"structured": PM_PASS}}, "B2"),
    ):
        final, _ = _run(monkeypatch, roles_with(overrides))
        assert _plan(final)["degraded"] is False, overrides
        assert final["swing_eval"] == {"eval_source": "COUNTERFACTUAL", "bracket_id": bracket_id}
    final, _ = _run(monkeypatch, roles_with({C.ROLE_CATALYST: {"structured": "fail"},
                                             C.ROLE_PM: {"structured": PM_PASS}}))
    assert _plan(final)["degraded"] is True and final["swing_eval"] is None


def test_trader_no_trade_goes_through_the_risk_gate(monkeypatch):
    final, book = _run(monkeypatch, roles_with({C.ROLE_TRADER: {"structured": TRADER_PASS}}))
    assert sorted(book.roles_called()) == sorted(ALL_ROLES)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])
    assert _plan(final)["plan_id"] == KR_SHADOW_PLAN_ID and _plan(final)["warnings"] == []
    monkeypatch.setattr(
        "tradingagents.swing.setup.gates.check_bracket",
        lambda *args, **kwargs: GateResult(False, ("RG_RR",), degraded=True),
    )
    final, book = _run(monkeypatch, roles_with({C.ROLE_TRADER: {"structured": TRADER_PASS}}))
    assert _outcome(final) == ("NO_TRADE", "RISK_GATE", ["RG_RR"])
    assert sorted(book.roles_called()) == sorted(ALL_ROLES[:6]) and final["swing_eval"] is None


def test_a_trader_pick_without_a_bracket_is_a_miss(monkeypatch):
    for pick in ({**TRADER_PASS, "bracket_id": None}, {**TRADER_B1, "bracket_id": "none"}):
        final, _ = _run(monkeypatch, roles_with({C.ROLE_TRADER: {"structured": pick}}))
        assert _outcome(final) == ("REVIEW", "TRADER", ["TRADER_MISS"])
        assert _log_entry(final, C.ROLE_TRADER)["miss_code"] == "SCHEMA_INVALID"


def test_live_levels_by_market(monkeypatch):
    for ticker, flags, outcome in (
        (KR, OFF, ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"])),
        (KR, LIVE_ENTRY, ("ENTER", "PM", [])),
        (KR, LIVE_FULL, ("ENTER", "PM", [])),
        (US, OFF, ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "TOO_LATE"])),
        (US, LIVE_ENTRY, ("NO_TRADE", "VALIDATOR", ["MARKET_SHADOW_ONLY", "TOO_LATE"])),
        (US, LIVE_FULL, ("NO_TRADE", "VALIDATOR", ["MARKET_SHADOW_ONLY", "TOO_LATE"])),
    ):
        final, _ = _run(monkeypatch, ticker=ticker, flags=flags)
        p = _plan(final)
        assert _outcome(final) == outcome, (ticker, flags)
        if p["action"] == "NO_TRADE":
            assert p["shadow"]["pm_decision"] == "ENTER"
            assert final["swing_eval"] == {"eval_source": "SHADOW", "bracket_id": "B1"}
        else:
            assert final["swing_eval"] == {"eval_source": "ENTER", "bracket_id": "B1"}
        if (ticker, flags) == (KR, LIVE_ENTRY):
            assert p["plan_id"] == KR_ENTER_PLAN_ID
        if (ticker, flags) == (US, LIVE_ENTRY):
            assert p["plan_id"] == US_SHADOW_PLAN_ID


def test_dev_and_historical_gates(monkeypatch):
    final, _ = _run(monkeypatch, flags=C.RunFlags("off", dev=True), swing_book=None)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED", "DEV_MODE"])
    hist = C.RunFlags("off", historical=True)
    final, book = _run(monkeypatch, flags=hist, as_of=historical_as_of(date(2026, 9, 17)),
                       swing_book=None)
    p = _plan(final)
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED", "HISTORICAL"])
    assert "SENTIMENT_NOT_PIT" in p["warnings"] and "KR_STATUS_NOT_PIT" in p["warnings"]
    assert "SENTIMENT_ANALYST_MISS" not in p["warnings"] and p["degraded"] is False
    assert C.ROLE_SENTIMENT not in book.roles_called()
    assert _log_entry(final, C.ROLE_SENTIMENT) == {
        "role": "swing_sentiment_analyst", "requests": 0, "miss_code": None}


def test_too_late_follows_as_of(monkeypatch):
    late = datetime(2026, 9, 18, 8, 50, tzinfo=KST)
    final, _ = _run(monkeypatch, flags=LIVE_ENTRY, as_of=late, trade_date="2026-09-18")
    assert _outcome(final) == ("NO_TRADE", "VALIDATOR", ["TOO_LATE"])
    assert _plan(final)["shadow"]["pm_decision"] == "ENTER"
    assert _plan(final)["signal_date"] == "2026-09-17"
    early = datetime(2026, 9, 18, 8, 40, tzinfo=KST)
    final, _ = _run(monkeypatch, flags=LIVE_ENTRY, as_of=early, trade_date="2026-09-18")
    assert _outcome(final) == ("ENTER", "PM", [])


def test_quant_only_workflow_stays_llm_free(monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    flags = C.RunFlags("off", quant_only=True)
    app = build_quant_only_workflow(fetchers=kr_breakout_fetchers(), clock=lambda: GOLDEN_NOW)
    state = initial_state(
        ticker=KR, trade_date="2026-09-17", mode=C.MODE_ENTRY, run_id=RUN_ID, as_of=GOLDEN_NOW,
        flags=flags, book=book_to_state(BOOK.book), position=None, manage_since=None,
        track_record="", instrument_context=build_instrument_context(KR),
    )
    counter = SwingCallCounter(cap=16)
    final = app.compile().invoke(state, config={"callbacks": [counter]})
    assert book.calls == [] and book.constructions == [] and counter.requests == 0
    assert _outcome(final) == ("NO_TRADE", "QUANT_ONLY", ["QUANT_ONLY", "ENTRY_DISABLED"])
    assert _plan(final)["degraded"] is False and _plan(final)["warnings"] == []
    assert final["swing_llm_log"] == []


def test_korean_free_text_is_a_miss_and_the_run_continues(monkeypatch):
    korean = roles_with(
        {C.ROLE_SENTIMENT: {"structured": "fail", "text": KOREAN_FREE_TEXT}})
    with run_config({"output_language": "Korean"}):
        final, book = _run(monkeypatch, korean, flags=LIVE_ENTRY)
    p = _plan(final)
    assert _outcome(final) == ("ENTER", "PM", []) and p["degraded"] is True
    assert p["warnings"] == ["SENTIMENT_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]
    assert p["sizing"]["tier"] == "reduced"
    assert final["sentiment_report"] == KOREAN_FREE_TEXT
    assert _log_entry(final, C.ROLE_SENTIMENT) == {
        "role": "swing_sentiment_analyst", "requests": 3, "miss_code": "HEADER_UNPARSED"}
    bodies = _pm_bodies(book)
    assert len(bodies) == 1 and "Sentiment: not parsed" in bodies[0]
    assert " Write your entire response in Korean." in bodies[0]
    with run_config({"output_language": "Korean"}):
        final, book = _run(monkeypatch, flags=LIVE_ENTRY)
    assert _outcome(final) == ("ENTER", "PM", [])
    assert _plan(final)["warnings"] == [] and _plan(final)["degraded"] is False
    bodies = _pm_bodies(book)
    assert len(bodies) == 1
    assert "- Sentiment: Mildly Bullish, confidence medium" in bodies[0]
    with run_config({"output_language": "Korean"}):
        final, book = _run(monkeypatch, flags=C.RunFlags("off", historical=True),
                           as_of=historical_as_of(date(2026, 9, 17)), swing_book=None)
    assert C.ROLE_SENTIMENT not in book.roles_called()
    assert "SENTIMENT_ANALYST_MISS" not in _plan(final)["warnings"]


def test_menu_id_outside_the_literal_is_a_miss_not_a_trade(monkeypatch):
    for bad in ("B7", "PB1.B2"):
        final, _ = _run(monkeypatch, roles_with(
            {C.ROLE_TRADER: {"structured": {**TRADER_B1, "bracket_id": bad}}}), flags=LIVE_ENTRY)
        assert _outcome(final) == ("REVIEW", "TRADER", ["TRADER_MISS"]), bad
        assert _log_entry(final, C.ROLE_TRADER)["miss_code"] == "SCHEMA_INVALID"
        assert final["swing_gate"] == {} and _plan(final)["entry"] is None
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_TRADER: {"structured": {**TRADER_B1, "bracket_id": " b2 "}}}), flags=LIVE_ENTRY)
    p = _plan(final)
    assert _outcome(final) == ("ENTER", "PM", []) and p["bracket_id"] == "B2"
    assert p["stop"]["price"] == 69700 and p["sizing"]["risk_per_share"] == 3519
    assert p["rr_net"] == 2.01 and final["swing_trader_obj"]["bracket_id"] == "B2"
    final, _ = _run(monkeypatch, roles_with(
        {C.ROLE_SETUP: {"structured": {**SETUP_B1, "preferred_bracket_id": "B5"}}}))
    assert _outcome(final) == ("REVIEW", "SETUP_ANALYST", ["SETUP_ANALYST_MISS"])
    assert _log_entry(final, C.ROLE_SETUP)["miss_code"] == "SCHEMA_INVALID"
