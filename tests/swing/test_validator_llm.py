"""P2-13: the validator's LLM path (§5.6 steps 1–8) and every Early Exit branch (§2.3)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import date
from typing import Any

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import CRITIC_OK, PM_ENTER, SETUP_B1, SETUP_NONE, TRADER_B1
from tests.swing._llm_states import (
    GOLDEN_NOW,
    GOLDEN_SHADOW,
    KR_ENTER_PLAN_ID,
    KR_PM_MISS_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    MARKET_REF,
    full_state,
)
from tests.swing.test_reporting import NO_RATING_RE
from tradingagents.swing import contract as C
from tradingagents.swing.book import parse_book
from tradingagents.swing.quant import brackets, gates
from tradingagents.swing.quant.sessions import historical_as_of
from tradingagents.swing.quant.types import Bracket, QuantSnapshot
from tradingagents.swing.schemas import SwingEntryPlan
from tradingagents.swing.validator import (
    BUDGET_NOTE,
    EVIDENCE_ROLES,
    LLM_FAIL_NOTE,
    Materialized,
    budget_exceeded,
    counterfactual_bracket,
    evidence_miss_warnings,
    forced_tier_reasons,
    llm_log_entry_of,
    llm_tier,
    materialize_early_exit,
    materialize_entry,
    pm_reason_code,
    sentiment_not_pit,
)

LIVE_ENTRY = C.RunFlags("entry")
ROLE_ORDER = (
    C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_ADVOCATE, C.ROLE_SKEPTIC,
    C.ROLE_TRADER, C.ROLE_CRITIC, C.ROLE_PM,
)
ENTER_BRACKET = {k: v for k, v in GOLDEN_SHADOW.items() if k != "pm_decision"}
NO_MISSES: Mapping[str, str] = {}


def _log(through: str = C.ROLE_PM, misses: Mapping[str, str] = NO_MISSES) -> list[dict]:
    """One ``swing_llm_log`` entry per node that ran, up to and including ``through``."""
    roles = ROLE_ORDER[: ROLE_ORDER.index(through) + 1]
    return [{"role": r, "requests": 0 if r in misses else 1, "miss_code": misses.get(r)}
            for r in roles]


def _state(base: Mapping[str, Any] | None = None, **fields: Any) -> dict:
    """A deep copy of ``base`` (default: the standard KR state, LIVE off) in which all eight nodes
    ran cleanly and the Risk Gate passed B1, with ``fields`` replacing keys."""
    state = copy.deepcopy(dict(base if base is not None else full_state()))
    state["swing_llm_log"] = _log()
    state["swing_gate"] = {"passed": True, "codes": [], "bracket_id": "B1"}
    state.update(copy.deepcopy(fields))
    return state


def _entry(state: Mapping[str, Any]) -> Materialized:
    return materialize_entry(state, generated_at=GOLDEN_NOW)


def _exit(state: Mapping[str, Any]) -> Materialized:
    return materialize_early_exit(state, generated_at=GOLDEN_NOW)


def _summary(m: Materialized) -> tuple[str, str, list[str], bool]:
    p = m.payload
    return p["action"], p["decided_by"], p["reason_codes"], p["degraded"]


def test_enter_when_executable():
    m = _entry(_state(full_state(flags=LIVE_ENTRY)))
    p = m.payload
    assert _summary(m) == ("ENTER", "PM", [], False)
    assert p["warnings"] == [] and p["shadow"] is None
    assert {k: p[k] for k in ENTER_BRACKET} == ENTER_BRACKET
    assert p["setup_score"] == 80 and p["plan_id"] == KR_ENTER_PLAN_ID
    assert m.swing_eval == {"eval_source": "ENTER", "bracket_id": "B1"}
    assert PM_ENTER["thesis"] in m.markdown and not NO_RATING_RE.search(m.markdown)
    SwingEntryPlan.model_validate(p)


def test_live_off_is_an_entry_disabled_shadow():
    m = _entry(_state())
    p = m.payload
    assert _summary(m) == ("NO_TRADE", "VALIDATOR", ["ENTRY_DISABLED"], False)
    assert p["shadow"] == {**ENTER_BRACKET, "pm_decision": "ENTER"}
    assert all(p[k] is None for k in ("entry", "stop", "target", "exit_rules", "sizing"))
    assert (p["bracket_id"], p["setup"], p["rr_net"]) == ("B1", "BREAKOUT", 2.92)
    assert p["plan_id"] == KR_SHADOW_PLAN_ID
    assert m.swing_eval == {"eval_source": "SHADOW", "bracket_id": "B1"}
    assert "[shadow — not executable]" in m.markdown and PM_ENTER["thesis"] in m.markdown


def test_pm_miss_and_budget_precedence():
    missed = _state(swing_pm_obj=None,
                    swing_llm_log=_log(misses={C.ROLE_PM: "NO_TOOL_CALL"}))
    m = _entry(missed)
    assert _summary(m) == ("REVIEW", "PM", ["PM_MISS"], True)
    assert m.payload["plan_id"] == KR_PM_MISS_PLAN_ID and m.swing_eval is None
    assert m.payload["shadow"] is None and m.payload["entry"] is None
    assert "(no valid structured answer from this node: NO_TOOL_CALL)" in m.markdown
    blocked = _state(swing_pm_obj=None,
                     swing_llm_log=_log(misses={C.ROLE_PM: "LLM_BUDGET_EXCEEDED"}))
    m = _entry(blocked)
    assert _summary(m) == ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"], True)
    assert BUDGET_NOTE.format(role="swing_portfolio_manager") in m.markdown
    assert budget_exceeded(blocked, C.ROLE_PM) and not budget_exceeded(missed, C.ROLE_PM)
    assert llm_log_entry_of(blocked, C.ROLE_PM) == {
        "role": "swing_portfolio_manager", "requests": 0, "miss_code": "LLM_BUDGET_EXCEEDED"}
    assert llm_log_entry_of({"swing_llm_log": []}, C.ROLE_PM) is None


def test_pm_no_trade_reasons_and_counterfactual():
    pm_pass = {**PM_ENTER, "decision": "NO_TRADE", "no_trade_reason": "regime"}
    m = _entry(_state(swing_pm_obj=pm_pass))
    assert _summary(m) == ("NO_TRADE", "PM", ["PM_REGIME"], False)
    assert m.swing_eval == {"eval_source": "COUNTERFACTUAL", "bracket_id": "B1"}
    assert m.payload["shadow"] is None and m.payload["bracket_id"] is None
    assert m.payload["setup_score"] is None
    m = _entry(_state(swing_pm_obj={**pm_pass, "no_trade_reason": None}))
    assert m.payload["reason_codes"] == ["PM_OTHER"]
    degraded = _entry(_state(swing_pm_obj=pm_pass, swing_catalyst_obj=None))
    assert _summary(degraded) == ("NO_TRADE", "PM", ["PM_REGIME"], True)
    assert degraded.payload["warnings"] == ["CATALYST_ANALYST_MISS"]
    assert degraded.swing_eval is None
    assert pm_reason_code("data_doubt") == "PM_DATA_DOUBT" and pm_reason_code(None) == "PM_OTHER"


def test_recheck_failures():
    state = _state(full_state(flags=LIVE_ENTRY),
                   swing_trader_obj={**TRADER_B1, "bracket_id": "B2"})
    b2 = next(b for b in state["swing_quant"]["menu"] if b["bracket_id"] == "B2")
    b2["stop"] = 69750  # off the 100-KRW tick of the 50,000-200,000 band
    snapshot = QuantSnapshot.from_state(state["swing_quant"])
    assert gates.check_bracket(Bracket.from_state(b2), snapshot).codes == ("RG_TICK",)
    m = _entry(state)
    assert _summary(m) == ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED", "RG_TICK"], True)
    assert m.swing_eval is None and m.payload["shadow"] is None
    assert LLM_FAIL_NOTE in m.markdown
    unknown = _state(full_state(flags=LIVE_ENTRY),
                     swing_trader_obj={**TRADER_B1, "bracket_id": "B5"})
    assert _entry(unknown).payload["reason_codes"] == ["VALIDATION_FAILED", "RG_UNKNOWN_ID"]
    no_id = _state(full_state(flags=LIVE_ENTRY),
                   swing_trader_obj={**TRADER_B1, "bracket_id": None})
    assert _entry(no_id).payload["reason_codes"] == ["VALIDATION_FAILED"]


def test_forced_tiers_in_the_validator():
    long_term = parse_book(book_json(long_term_tickers=["005930.KS"]), required=True, now=None)
    cases = [
        (_state(full_state(flags=LIVE_ENTRY),
                swing_critic_obj={**CRITIC_OK, "verdict": "reduce_risk"}),
         ["TIER_REDUCED_CRITIC"]),
        (_state(full_state(flags=LIVE_ENTRY),
                swing_critic_obj={**CRITIC_OK, "verdict": "reject", "concern_codes": ["gap_risk"]}),
         ["TIER_REDUCED_CRITIC"]),
        (_state(full_state(flags=LIVE_ENTRY), swing_setup_obj={**SETUP_B1, "overall_grade": "C"}),
         ["TIER_REDUCED_SETUP_C"]),
        (_state(full_state(flags=LIVE_ENTRY),
                swing_catalyst_obj={"catalyst_bias": "adverse", "flow_bias": "neutral",
                                    "narrative": "n"}),
         ["TIER_REDUCED_CATALYST"]),
        (_state(full_state(flags=LIVE_ENTRY),
                swing_catalyst_obj={"catalyst_bias": "binary_risk", "flow_bias": "neutral",
                                    "narrative": "n"}),
         ["TIER_REDUCED_CATALYST"]),
        (_state(full_state(flags=LIVE_ENTRY), swing_pm_obj={**PM_ENTER, "risk_tier": "reduced"}),
         ["TIER_REDUCED_PM"]),
        (_state(full_state(flags=LIVE_ENTRY), swing_catalyst_obj=None),
         ["CATALYST_ANALYST_MISS", "TIER_REDUCED_EVIDENCE_MISS"]),
        (_state(full_state(flags=LIVE_ENTRY, book=long_term)), ["TIER_REDUCED_LONG_TERM"]),
    ]
    for state, warnings in cases:
        m = _entry(state)
        p = m.payload
        assert (p["action"], p["decided_by"], p["reason_codes"]) == ("ENTER", "PM", []), warnings
        assert p["sizing"]["tier"] == "reduced" and p["sizing"]["risk_bps_of_sleeve"] == 25
        assert p["warnings"] == warnings
        assert p["degraded"] is ("CATALYST_ANALYST_MISS" in warnings)
        assert llm_tier(state) == ("reduced", [w for w in warnings if w.startswith("TIER_")])
    assert llm_tier(_state(full_state(flags=LIVE_ENTRY))) == ("standard", [])


def test_forced_tier_reasons_is_the_validator_rule():
    no_setup = _state(full_state(flags=LIVE_ENTRY), swing_setup_obj={**SETUP_NONE,
                                                                     "preferred_bracket_id": "B1"})
    assert forced_tier_reasons(no_setup) == ["TIER_REDUCED_SETUP_C"]
    assert llm_tier(no_setup) == ("reduced", ["TIER_REDUCED_SETUP_C"])
    pm_reduced = _state(full_state(flags=LIVE_ENTRY), swing_pm_obj={**PM_ENTER,
                                                                    "risk_tier": "reduced"})
    assert forced_tier_reasons(pm_reduced) == []
    assert llm_tier(pm_reduced) == ("reduced", ["TIER_REDUCED_PM"])


def test_evidence_warning_rules():
    assert EVIDENCE_ROLES == ("swing_catalyst_analyst", "swing_sentiment_analyst",
                              "swing_no_trade_skeptic")
    no_catalyst_run = _state(swing_catalyst_obj=None,
                             swing_llm_log=[e for e in _log() if e["role"] != C.ROLE_CATALYST])
    assert evidence_miss_warnings(no_catalyst_run) == []
    unparsed = _state(sentiment_report="Plain sentiment prose.")
    assert evidence_miss_warnings(unparsed) == ["SENTIMENT_ANALYST_MISS"]
    hist_flags = C.RunFlags("off", historical=True)
    hist = _state(full_state(flags=hist_flags, as_of=historical_as_of(date(2026, 9, 17)),
                             book=None),
                  sentiment_report="(Sentiment not available for historical runs: its sources "
                                   "are not point-in-time.)")
    assert evidence_miss_warnings(hist) == [] and sentiment_not_pit(hist) == ["SENTIMENT_NOT_PIT"]
    m = _entry(hist)
    assert m.payload["reason_codes"] == ["ENTRY_DISABLED", "HISTORICAL"]
    assert "SENTIMENT_NOT_PIT" in m.payload["warnings"] and m.payload["degraded"] is False
    assert m.payload["shadow"]["sizing"]["tier"] == "standard"
    assert sentiment_not_pit(_state()) == []
    debate = _state(swing_debate={"advocate": "", "skeptic": "The skeptic spoke."})
    assert evidence_miss_warnings(debate) == ["DEBATE_INCOMPLETE"]
    no_skeptic_run = _state(swing_debate={"advocate": "", "skeptic": ""},
                            swing_llm_log=_log(C.ROLE_ADVOCATE))
    assert evidence_miss_warnings(no_skeptic_run) == []


def _early_exit_rows() -> list[tuple[str, dict, tuple, dict | None]]:
    """(name, state changes, (action, decided_by, reason_codes, degraded), swing_eval)."""
    budget, no_call = "LLM_BUDGET_EXCEEDED", "NO_TOOL_CALL"
    trader_pass = {**TRADER_B1, "decision": "NO_TRADE", "bracket_id": "B2",
                   "no_trade_reason": "skeptic_stronger"}
    return [
        ("setup budget", {"swing_setup_obj": None,
                          "swing_llm_log": _log(C.ROLE_SETUP, {C.ROLE_SETUP: budget})},
         ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"], True), None),
        ("setup miss", {"swing_setup_obj": None,
                        "swing_llm_log": _log(C.ROLE_SETUP, {C.ROLE_SETUP: no_call})},
         ("REVIEW", "SETUP_ANALYST", ["SETUP_ANALYST_MISS"], True), None),
        ("no setup", {"swing_setup_obj": {**SETUP_NONE, "preferred_bracket_id": "B2"},
                      "swing_llm_log": _log(C.ROLE_SETUP)},
         ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True), None),
        ("trader budget", {"swing_trader_obj": None,
                           "swing_llm_log": _log(C.ROLE_TRADER, {C.ROLE_TRADER: budget})},
         ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"], True), None),
        ("trader miss", {"swing_trader_obj": None,
                         "swing_llm_log": _log(C.ROLE_TRADER, {C.ROLE_TRADER: no_call})},
         ("REVIEW", "TRADER", ["TRADER_MISS"], True), None),
        ("trader pass", {"swing_trader_obj": trader_pass, "swing_llm_log": _log(C.ROLE_TRADER)},
         ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True), None),
        ("trader incomplete", {"swing_trader_obj": {**TRADER_B1, "bracket_id": None},
                               "swing_llm_log": _log(C.ROLE_TRADER)},
         ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True), None),
        ("gate", {"swing_gate": {"passed": False, "codes": ["RG_RR"], "bracket_id": "B1"},
                  "swing_llm_log": _log(C.ROLE_TRADER)},
         ("NO_TRADE", "RISK_GATE", ["RG_RR"], True), None),
        ("critic budget", {"swing_critic_obj": None,
                           "swing_llm_log": _log(C.ROLE_CRITIC, {C.ROLE_CRITIC: budget})},
         ("REVIEW", "RUNNER", ["LLM_BUDGET_EXCEEDED"], True), None),
        ("critic miss", {"swing_critic_obj": None,
                         "swing_llm_log": _log(C.ROLE_CRITIC, {C.ROLE_CRITIC: no_call})},
         ("REVIEW", "RISK_CRITIC", ["CRITIC_MISS"], True), None),
        ("critic reject", {"swing_critic_obj": {"verdict": "reject", "concern_codes": ["gap_risk"],
                                                "critique": "Gap risk over the stop."},
                           "swing_llm_log": _log(C.ROLE_CRITIC)},
         ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True), None),
        ("gate without codes", {"swing_gate": {"passed": False, "codes": [], "bracket_id": "B1"},
                                "swing_llm_log": _log(C.ROLE_TRADER)},
         ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True), None),
        ("trader pass, gate refused",
         {"swing_trader_obj": trader_pass,
          "swing_gate": {"passed": False, "codes": ["RG_RR"], "bracket_id": "B2"},
          "swing_llm_log": _log(C.ROLE_TRADER)},
         ("NO_TRADE", "RISK_GATE", ["RG_RR"], True), None),
    ]


def test_early_exit_branches():
    rows = _early_exit_rows()
    assert len(rows) == 13
    for name, changes, expected, swing_eval in rows:
        m = _exit(_state(**changes))
        assert _summary(m) == expected, name
        assert m.swing_eval == swing_eval, name
        assert m.payload["warnings"] == [] and m.payload["shadow"] is None, name
        assert m.payload["market_ref"] is not None and m.payload["setup_score"] is None, name
        SwingEntryPlan.model_validate(m.payload)
    assert BUDGET_NOTE.format(role="swing_setup_analyst") in _exit(_state(**rows[0][1])).markdown
    assert "(the risk gate refused B1: RG_RR)" in _exit(_state(**rows[7][1])).markdown
    assert LLM_FAIL_NOTE in _exit(_state(**rows[11][1])).markdown


def test_counterfactual_bracket_rule():
    state = full_state()
    assert counterfactual_bracket(state, "B2") == "B2"
    assert counterfactual_bracket(state, None, "B2") == "B2"
    assert counterfactual_bracket(state, "B5", None) == "B1"
    assert counterfactual_bracket(state) == "B1"
    empty: dict[str, Any] = {"swing_quant": {"menu": None}}
    assert counterfactual_bracket(empty, "B1") is None


def _assert_validation_failed(m: Materialized) -> None:
    assert _summary(m) == ("NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED"], True)
    assert m.swing_eval is None and m.payload["shadow"] is None


def test_llm_path_never_raises():
    _assert_validation_failed(_entry(_state(full_state(flags=LIVE_ENTRY),
                                            swing_trader_obj={"garbage": True})))
    _assert_validation_failed(_entry(_state(swing_pm_obj={**PM_ENTER, "decision": "MAYBE"})))
    broken = _state(swing_quant={})
    for m in (_entry(broken), _exit(broken)):  # no snapshot: the fallback envelope
        _assert_validation_failed(m)
        assert m.payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, "NOT_USED")
        assert m.payload["market_ref"] is None and LLM_FAIL_NOTE in m.markdown
    _assert_validation_failed(_exit(_state(swing_setup_obj=["not", "a", "pick"])))


def test_enter_candidate_that_fails_the_model_is_validation_failed(monkeypatch):
    """§5.6 step 6 (V6): an ENTER candidate the plan model refuses is NO_TRADE
    [VALIDATION_FAILED] by the VALIDATOR, with the run's market_ref and no shadow, LIVE on or
    off -- so a shadow is always a bracket that passed the ENTER check. Break: drop the
    candidate check of ``_llm_entry`` -- the LIVE-off run then fails only in the outer
    fallback, without the run's market_ref."""
    real = brackets.plan_bracket

    def off_by_one(*args: Any, **kwargs: Any) -> dict:
        plan_b = copy.deepcopy(real(*args, **kwargs))
        plan_b["sizing"]["risk_per_share"] += 1  # invariant 5: limit - stop + c_ceil
        return plan_b

    monkeypatch.setattr(brackets, "plan_bracket", off_by_one)
    for state in (_state(full_state(flags=LIVE_ENTRY)), _state()):
        m = _entry(state)
        _assert_validation_failed(m)
        assert m.payload["market_ref"] == MARKET_REF and m.payload["warnings"] == []
        assert m.payload["bracket_id"] is None and LLM_FAIL_NOTE in m.markdown


def test_llm_early_exit_keeps_codes_when_market_ref_is_unusable():
    """Ruling R-22: a bracketless LLM-path outcome passes the run's market_ref and falls back
    to none only when that audit block does not validate (P1's Early Exit rule; ``_decided``
    serves the Early Exit and the PM rows alike), so the codes and the deciding stage survive.
    Break: drop the ``None`` retry of ``_decided`` -- both turn into NO_TRADE
    [VALIDATION_FAILED]."""
    gate_refused = _state(swing_gate={"passed": False, "codes": ["RG_RR"], "bracket_id": "B1"},
                          swing_llm_log=_log(C.ROLE_TRADER))
    pm_missed = _state(swing_pm_obj=None,
                       swing_llm_log=_log(misses={C.ROLE_PM: "NO_TOOL_CALL"}))
    for state in (gate_refused, pm_missed):
        state["swing_quant"]["market_ref"]["last_close"] = 71250  # off the 100-won grid
    m = _exit(gate_refused)
    assert _summary(m) == ("NO_TRADE", "RISK_GATE", ["RG_RR"], True)
    assert m.payload["market_ref"] is None
    assert m.swing_eval is None
    m = _entry(pm_missed)
    assert _summary(m) == ("REVIEW", "PM", ["PM_MISS"], True)
    assert m.payload["market_ref"] is None and m.swing_eval is None


def test_pregate_warnings_ride_on_every_llm_path_outcome():
    """Ruling R-19: the Pre-Gate's warnings are on every LLM-path outcome -- the clean ENTER, a PM
    outcome, an LLM Early Exit and both VALIDATION_FAILED fallbacks. Break: drop
    ``_pregate_warnings(state)`` from ``_decided`` or from either ``fail()`` closure."""
    code = "KR_STATUS_NOT_PIT"
    assert code == C.KR_STATUS_NOT_PIT

    def warned(base: Mapping[str, Any] | None = None, **fields: Any) -> dict:
        state = _state(base, **fields)
        state["swing_pregate"] = {**(state.get("swing_pregate") or {}), "warnings": [code]}
        return state

    live = full_state(flags=LIVE_ENTRY)
    enter = _entry(warned(live))
    assert _summary(enter) == ("ENTER", "PM", [], False) and enter.payload["warnings"] == [code]
    pm_miss = _entry(warned(swing_pm_obj=None,
                            swing_llm_log=_log(misses={C.ROLE_PM: "NO_TOOL_CALL"})))
    assert _summary(pm_miss)[2] == ["PM_MISS"] and pm_miss.payload["warnings"] == [code]
    pm_pass = _entry(warned(swing_pm_obj={**PM_ENTER, "decision": "NO_TRADE",
                                          "no_trade_reason": "setup_weak"}))
    assert pm_pass.payload["action"] == "NO_TRADE" and code in pm_pass.payload["warnings"]
    gate_refused = _exit(warned(swing_gate={"passed": False, "codes": ["RG_RR"],
                                            "bracket_id": "B1"},
                                swing_llm_log=_log(C.ROLE_TRADER)))
    assert _summary(gate_refused) == ("NO_TRADE", "RISK_GATE", ["RG_RR"], True)
    assert gate_refused.payload["warnings"] == [code]
    trader_miss = _exit(warned(swing_trader_obj=None, swing_llm_log=_log(
        C.ROLE_TRADER, {C.ROLE_TRADER: "NO_TOOL_CALL"})))
    assert _summary(trader_miss)[2] == ["TRADER_MISS"]
    assert trader_miss.payload["warnings"] == [code]
    unknown_id = _entry(warned(live, swing_trader_obj={**TRADER_B1, "bracket_id": "B9"}))
    assert _summary(unknown_id) == (
        "NO_TRADE", "VALIDATOR", ["VALIDATION_FAILED", "RG_UNKNOWN_ID"], True)
    assert unknown_id.payload["warnings"] == [code]
    exit_failed = _exit(warned(swing_setup_obj={**SETUP_NONE, "overall_grade": "Z"}))
    _assert_validation_failed(exit_failed)
    assert exit_failed.payload["warnings"] == [code]


def test_validation_failures_after_the_evidence_nodes_carry_their_misses(monkeypatch):
    """Final review M2 (ruling R-18, §2.3): a VALIDATION_FAILED decided after the evidence nodes
    -- the step-4 re-check, an unknown or missing trader id, the sizing check, a Risk Gate that
    failed without codes, a Critic answer no router sends to the Early Exit -- keeps their
    miss warnings; one before them (an unreadable Setup grade) has none. Break: pass only the
    Pre-Gate warnings to either ``fail()`` closure."""
    code = "CATALYST_ANALYST_MISS"
    assert code == C.CATALYST_ANALYST_MISS
    miss = {C.ROLE_CATALYST: "SCHEMA_INVALID"}
    live = full_state(flags=LIVE_ENTRY)

    def missed(base: Mapping[str, Any] | None = None, *, through: str = C.ROLE_PM,
               **fields: Any) -> dict:
        return _state(base, swing_catalyst_obj=None, swing_llm_log=_log(through, miss), **fields)

    recheck = missed(live, swing_trader_obj={**TRADER_B1, "bracket_id": "B2"})
    next(b for b in recheck["swing_quant"]["menu"] if b["bracket_id"] == "B2")["stop"] = 69750
    rows = [
        (_entry(recheck), ["VALIDATION_FAILED", "RG_TICK"]),
        (_entry(missed(live, swing_trader_obj={**TRADER_B1, "bracket_id": "B5"})),
         ["VALIDATION_FAILED", "RG_UNKNOWN_ID"]),
        (_entry(missed(live, swing_trader_obj={**TRADER_B1, "bracket_id": None})),
         ["VALIDATION_FAILED"]),
        (_exit(missed(through=C.ROLE_TRADER,
                      swing_gate={"passed": False, "codes": [], "bracket_id": "B1"})),
         ["VALIDATION_FAILED"]),
        (_exit(missed(through=C.ROLE_CRITIC)), ["VALIDATION_FAILED"]),  # an acceptable critic
    ]
    real = brackets.plan_bracket

    def off_by_one(*args: Any, **kwargs: Any) -> dict:
        plan_b = copy.deepcopy(real(*args, **kwargs))
        plan_b["sizing"]["risk_per_share"] += 1
        return plan_b

    monkeypatch.setattr(brackets, "plan_bracket", off_by_one)
    rows.append((_entry(missed(live)), ["VALIDATION_FAILED"]))
    for m, codes in rows:
        assert _summary(m) == ("NO_TRADE", "VALIDATOR", codes, True), codes
        assert m.payload["warnings"] == [code], codes
        SwingEntryPlan.model_validate(m.payload)
    before = _exit(_state(swing_setup_obj={**SETUP_NONE, "overall_grade": "Z"},
                          swing_llm_log=_log(C.ROLE_SETUP)))
    _assert_validation_failed(before)
    assert before.payload["warnings"] == []
