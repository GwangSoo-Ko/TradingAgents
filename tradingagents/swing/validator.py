"""Plan materialization (spec §5.6): copies what ``quant/brackets.py`` produced, computes nothing.

``materialize_entry`` runs the quant-only path (step 0, then steps 4–8) or the LLM path (steps
1–8: PM budget/miss, PM NO_TRADE, re-check, tier, sizing, execution gate, render);
``materialize_early_exit`` runs every Early Exit branch of §2.3 (Pre-Gate, then on the standard
variant a Setup miss → a Trader miss → Risk Gate → Critic miss; every Setup grade, either Trader
recommendation and every Critic verdict is advisory and goes on, R2, R3, R4). Every outcome
passes the run's ``market_ref`` and falls back to none only when that audit block does not
validate. Both entry points never raise: any unexpected error becomes ``NO_TRADE``
(``VALIDATION_FAILED``, degraded) decided by the VALIDATOR. ``materialize_manage`` (spec
§3.14) turns the Manage Pre-Check into REVIEW / EXIT / HOLD and raises only ``ForcedExitError``
(a forced EXIT that cannot be built) or ``RuntimeError`` (not even its fallback envelope
builds), both rc 1.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import MISS_LLM_ERROR, miss_report, report_error
from tradingagents.swing.agents.prompts import parse_sentiment_header
from tradingagents.swing.book import (
    book_from_state,
    is_long_term_holding,
    manage_stop_price,
    position_from_state,
)
from tradingagents.swing.quant import brackets, gates
from tradingagents.swing.quant.kr_signals import microstructure_warnings
from tradingagents.swing.quant.manage import existing_exit_before
from tradingagents.swing.quant.sessions import first_session_open, last_confirmed_weekday
from tradingagents.swing.quant.ticks import D
from tradingagents.swing.quant.types import Bracket, ManagePrecheck, QuantSnapshot
from tradingagents.swing.render import render_entry_markdown, render_manage_markdown
from tradingagents.swing.rules import RULES
from tradingagents.swing.schemas import (
    PLAN_BRACKET_KEYS,
    build_entry_plan,
    build_manage_plan,
    entry_envelope,
    manage_envelope,
)

LLM_FAIL_NOTE = "(no thesis: plan validation failed)"
BUDGET_NOTE = "(the per-run LLM request cap was reached at {role})"
GATE_NOTE = "(the risk gate refused {bracket_id}: {codes})"
NO_TEXT_NOTE = "(the model gave no text)"
EVIDENCE_ROLES = (C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_SKEPTIC)
_GRADE_A, _GRADE_B, _GRADE_C, _NO_SETUP = C.SETUP_GRADES
_ACCEPTABLE, _REDUCE_RISK, _REJECT = C.CRITIC_VERDICTS
_SUPPORTIVE, _NEUTRAL, _ADVERSE, _BINARY_RISK = C.CATALYST_BIASES


@dataclass(frozen=True)
class Materialized:
    outcome: str  # payload["action"]
    payload: dict  # SwingEntryPlan.model_dump(mode="json")
    markdown: str
    swing_eval: dict | None  # {"eval_source", "bracket_id"} | None


def execution_gate_codes(
    flags: C.RunFlags, market: str, *, as_of: datetime, signal_date: date
) -> list[str]:
    """§5.6 step 7: every execution-gate code in the fixed order (no TOO_LATE when historical)."""
    codes = []
    if flags.quant_only:
        codes.append(C.QUANT_ONLY)
    if flags.live_level not in (C.LIVE_ENTRY, C.LIVE_FULL):
        codes.append(C.ENTRY_DISABLED)
    if market not in RULES.live_markets:
        codes.append(C.MARKET_SHADOW_ONLY)
    if flags.historical:
        codes.append(C.HISTORICAL)
    if flags.dev:
        codes.append(C.DEV_MODE)
    if (
        C.is_realtime(flags)
        and (first_session_open(signal_date, market) - timedelta(minutes=RULES.arm_margin_min))
        < as_of
    ):
        codes.append(C.TOO_LATE)
    return codes


def entry_envelope_from_state(
    state: Mapping[str, Any], *, generated_at: datetime, sources: Mapping[str, str] | None = None
) -> dict:
    """Envelope from the snapshot (signal date, sources, long-term flag) and the run keys."""
    q = QuantSnapshot.from_state(state["swing_quant"])
    return entry_envelope(
        run_id=state["swing_run_id"],
        ticker=state["company_of_interest"],
        trade_date=date.fromisoformat(state["trade_date"]),
        signal_date=date.fromisoformat(q.signal_date),
        generated_at=generated_at,
        long_term_holding=q.long_term_holding,
        sources=dict(sources or q.sources),
    )


def _fallback_envelope(state: Mapping[str, Any], *, generated_at: datetime) -> dict:
    """Envelope that needs no snapshot: weekday-rule signal date, every source NOT_USED."""
    ticker = state["company_of_interest"]
    market = C.market_of(ticker)
    as_of = datetime.fromisoformat(state["swing_as_of"])
    try:
        long_term = is_long_term_holding(book_from_state(state.get("swing_book")), ticker)
    except Exception:
        long_term = False
    return entry_envelope(
        run_id=state["swing_run_id"],
        ticker=ticker,
        trade_date=date.fromisoformat(state["trade_date"]),
        signal_date=last_confirmed_weekday(as_of, market),
        generated_at=generated_at,
        long_term_holding=long_term,
        sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED),
    )


def _done(payload: dict, swing_eval: dict | None, *, note: str | None = None) -> Materialized:
    return Materialized(
        outcome=payload["action"],
        payload=payload,
        markdown=render_entry_markdown(payload, thesis=note),
        swing_eval=swing_eval,
    )


def _fail(
    state: Mapping[str, Any],
    *,
    generated_at: datetime,
    codes: Sequence[str],
    market_ref: Mapping[str, Any] | None = None,
    note: str | None = None,
    warnings: Sequence[str] = (),
) -> Materialized:
    """NO_TRADE(VALIDATION_FAILED …) by the VALIDATOR; each fallback drops one more input."""
    attempts = [(True, market_ref, warnings), (True, None, warnings), (False, None, ())]
    last_exc: Exception | None = None
    for from_snapshot, mref, warns in attempts:
        try:
            env = (
                entry_envelope_from_state(state, generated_at=generated_at)
                if from_snapshot
                else _fallback_envelope(state, generated_at=generated_at)
            )
            plan = build_entry_plan(
                env,
                action=C.ACTION_NO_TRADE,
                decided_by=C.STAGE_VALIDATOR,
                reason_codes=list(codes),
                warnings=list(warns),
                market_ref=mref,
            )
            return _done(plan.model_dump(mode="json"), None, note=note)
        except Exception as exc:  # try the next, smaller envelope
            last_exc = exc
    raise RuntimeError("cannot build a VALIDATION_FAILED plan") from last_exc


def _fail_note(state: Mapping[str, Any]) -> str | None:
    """A failed quant-only run keeps P1's markdown; a failed LLM-path run says it failed."""
    try:
        return None if C.RunFlags.from_state(state["swing_flags"]).quant_only else LLM_FAIL_NOTE
    except Exception:
        return LLM_FAIL_NOTE


# --- LLM-path facts (§5.6 steps 1–5, §2.3 Early Exit) --------------------------------------


def llm_log_entry_of(state: Mapping[str, Any], role: str) -> dict | None:
    """The last ``swing_llm_log`` entry of ``role`` (present = that node ran), else None."""
    entry = None
    for item in state.get("swing_llm_log") or ():
        if isinstance(item, Mapping) and item.get("role") == role:
            entry = dict(item)
    return entry


def budget_exceeded(state: Mapping[str, Any], role: str) -> bool:
    """That role's node was blocked by the per-run request cap (§4.2)."""
    entry = llm_log_entry_of(state, role)
    return entry is not None and entry.get("miss_code") == C.LLM_BUDGET_EXCEEDED


def _historical(state: Mapping[str, Any]) -> bool:
    return bool((state.get("swing_flags") or {}).get("historical"))


def evidence_miss_warnings(state: Mapping[str, Any]) -> list[str]:
    """§5.5 evidence-node misses, each only when its node ran (its log entry is present)."""
    out = []
    if (
        llm_log_entry_of(state, C.ROLE_CATALYST) is not None
        and state.get("swing_catalyst_obj") is None
    ):
        out.append(C.CATALYST_ANALYST_MISS)
    if (
        llm_log_entry_of(state, C.ROLE_SENTIMENT) is not None
        and not _historical(state)
        and parse_sentiment_header(str(state.get("sentiment_report") or "")) is None
    ):
        out.append(C.SENTIMENT_ANALYST_MISS)
    debate = state.get("swing_debate") or {}
    if llm_log_entry_of(state, C.ROLE_SKEPTIC) is not None and not (
        str(debate.get("advocate") or "").strip() and str(debate.get("skeptic") or "").strip()
    ):
        out.append(C.DEBATE_INCOMPLETE)
    return out


def sentiment_not_pit(state: Mapping[str, Any]) -> list[str]:
    """``SENTIMENT_NOT_PIT`` for a historical run whose sentiment stub ran (§4.4.3)."""
    if _historical(state) and llm_log_entry_of(state, C.ROLE_SENTIMENT) is not None:
        return [C.SENTIMENT_NOT_PIT]
    return []


def forced_tier_reasons(state: Mapping[str, Any]) -> list[str]:
    """§3.12: every ``TIER_REDUCED_*`` reason code forces, in contract order -- all but the PM's
    own ``TIER_REDUCED_PM``. Grade C and ``no_setup`` both give ``TIER_REDUCED_SETUP_C`` (R2);
    a Critic ``reduce_risk`` and ``reject`` both give ``TIER_REDUCED_CRITIC`` (R4)."""
    pregate = state.get("swing_pregate") or {}
    reasons = list(gates.quant_tier(pregate.get("flags") or {})[1])
    critic = state.get("swing_critic_obj") or {}
    setup = state.get("swing_setup_obj") or {}
    catalyst = state.get("swing_catalyst_obj") or {}
    if critic.get("verdict") in (_REDUCE_RISK, _REJECT):
        reasons.append(C.TIER_REDUCED_CRITIC)
    if setup.get("overall_grade") in (_GRADE_C, _NO_SETUP):
        reasons.append(C.TIER_REDUCED_SETUP_C)
    if catalyst.get("catalyst_bias") in (_ADVERSE, _BINARY_RISK):
        reasons.append(C.TIER_REDUCED_CATALYST)
    if evidence_miss_warnings(state):
        reasons.append(C.TIER_REDUCED_EVIDENCE_MISS)
    return C.ordered_warnings(reasons)


def llm_tier(state: Mapping[str, Any]) -> tuple[str, list[str]]:
    """§3.12: reduced when any forced reason or the PM's own choice holds; one
    ``TIER_REDUCED_*`` warning per reason, in contract order."""
    reasons = forced_tier_reasons(state)
    if (state.get("swing_pm_obj") or {}).get("risk_tier") == C.TIER_REDUCED:
        reasons.append(C.TIER_REDUCED_PM)
    tier = C.TIER_REDUCED if reasons else C.TIER_STANDARD
    return tier, C.ordered_warnings(reasons)


def _menu_ids(state: Mapping[str, Any]) -> list[str]:
    menu = (state.get("swing_quant") or {}).get("menu") or ()
    return [b.get("bracket_id") for b in menu if isinstance(b, Mapping)]


def counterfactual_bracket(state: Mapping[str, Any], *candidates: str | None) -> str | None:
    """§6.2: the first candidate on this run's menu, else the first menu id, else None."""
    ids = _menu_ids(state)
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in ids:
            return candidate
    return ids[0] if ids else None


def pm_reason_code(reason: str | None) -> str:
    """``PM_<reason>``; a missing or unknown reason is ``PM_OTHER`` (§5.5)."""
    if reason in C.PASS_REASONS:
        return C.PM_PASS_CODES[C.PASS_REASONS.index(reason)]
    return C.PM_OTHER


def _text(obj: Mapping[str, Any] | None, key: str) -> str:
    value = (obj or {}).get(key)
    return value.strip() if isinstance(value, str) and value.strip() else NO_TEXT_NOTE


def _miss_note(state: Mapping[str, Any], role: str) -> str:
    code = (llm_log_entry_of(state, role) or {}).get("miss_code")
    return miss_report(code if isinstance(code, str) and code else MISS_LLM_ERROR)


def _pregate_warnings(state: Mapping[str, Any]) -> list[str]:
    return list((state.get("swing_pregate") or {}).get("warnings") or ())


def _evidence(state: Mapping[str, Any]) -> list[str]:
    return evidence_miss_warnings(state) + sentiment_not_pit(state)


def _decided(
    state: Mapping[str, Any],
    q: QuantSnapshot,
    *,
    generated_at: datetime,
    action: str,
    decided_by: str,
    codes: Sequence[str],
    extra_warnings: Sequence[str] = (),
    counterfactual: tuple[str | None, ...] | None = None,
    note: str,
) -> Materialized:
    """A bracketless LLM-path outcome; a non-degraded one records its counterfactual bracket."""
    env = entry_envelope_from_state(state, generated_at=generated_at)
    warnings = [*_pregate_warnings(state), *extra_warnings]
    for market_ref in (q.market_ref, None):  # an unusable audit block never hides the codes
        try:
            plan = build_entry_plan(
                env,
                action=action,
                decided_by=decided_by,
                reason_codes=list(codes),
                warnings=warnings,
                market_ref=market_ref,
            )
        except (ValueError, ArithmeticError):
            continue
        payload = plan.model_dump(mode="json")
        swing_eval = None
        if counterfactual is not None and not payload["degraded"]:
            bracket_id = counterfactual_bracket(state, *counterfactual)
            if bracket_id is not None:
                swing_eval = {"eval_source": C.EVAL_COUNTERFACTUAL, "bracket_id": bracket_id}
        return _done(payload, swing_eval, note=note)
    raise ValueError(f"{decided_by} plan did not validate")


def _review_miss(
    state: Mapping[str, Any],
    q: QuantSnapshot,
    *,
    generated_at: datetime,
    role: str,
    stage: str,
    miss_code: str,
    extra_warnings: Sequence[str],
) -> Materialized:
    """A gating node without an object: REVIEW(LLM_BUDGET_EXCEEDED) first, else ``<ROLE>_MISS``."""
    if budget_exceeded(state, role):
        return _decided(
            state, q, generated_at=generated_at, action=C.ACTION_REVIEW,
            decided_by=C.STAGE_RUNNER, codes=[C.LLM_BUDGET_EXCEEDED],
            extra_warnings=extra_warnings, note=BUDGET_NOTE.format(role=role),
        )
    return _decided(
        state, q, generated_at=generated_at, action=C.ACTION_REVIEW, decided_by=stage,
        codes=[miss_code], extra_warnings=extra_warnings, note=_miss_note(state, role),
    )


def _llm_entry(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    """§5.6 steps 1–8 after the PM node."""
    flags = C.RunFlags.from_state(state["swing_flags"])
    q = QuantSnapshot.from_state(state["swing_quant"])
    evidence = _evidence(state)

    def fail(*codes: str) -> Materialized:  # past the evidence nodes: their misses ride (R-18)
        return _fail(state, generated_at=generated_at, codes=codes, market_ref=q.market_ref,
                     note=LLM_FAIL_NOTE, warnings=[*_pregate_warnings(state), *evidence])

    pm = state.get("swing_pm_obj")
    if pm is None:  # steps 1–2
        return _review_miss(state, q, generated_at=generated_at, role=C.ROLE_PM,
                            stage=C.STAGE_PM, miss_code=C.PM_MISS, extra_warnings=evidence)
    trader = state.get("swing_trader_obj")
    trader_id = trader.get("bracket_id") if isinstance(trader, Mapping) else None
    if pm.get("decision") == C.ACTION_NO_TRADE:  # step 3
        return _decided(state, q, generated_at=generated_at, action=C.ACTION_NO_TRADE,
                        decided_by=C.STAGE_PM, codes=[pm_reason_code(pm.get("no_trade_reason"))],
                        extra_warnings=evidence, counterfactual=(trader_id,),
                        note=_text(pm, "thesis"))
    if pm.get("decision") != C.ACTION_ENTER or not isinstance(trader_id, str):
        return fail(C.VALIDATION_FAILED)
    item = next((b for b in q.menu or () if b.get("bracket_id") == trader_id), None)
    if item is None:  # step 4: the trader's id must be on this run's menu
        return fail(C.VALIDATION_FAILED, C.RG_UNKNOWN_ID)
    b = Bracket.from_state(item)
    book = book_from_state(state.get("swing_book"))
    gate = gates.check_bracket(b, q, book)  # step 4: re-check
    if not gate.passed:
        return fail(C.VALIDATION_FAILED, *gate.codes)
    tier, tier_warnings = llm_tier(state)  # step 5
    warnings = [*_pregate_warnings(state), *evidence, *tier_warnings]
    if q.market == C.MARKET_KR:
        warnings += microstructure_warnings(
            trigger=b.trigger,
            limit=b.limit,
            stop=b.stop,
            last_close=D(q.levels["close"]),
            after_market_price=q.kr.after_market_price if q.kr else None,
        )
    env = entry_envelope_from_state(state, generated_at=generated_at)
    try:  # step 6: sizing + ENTER check
        plan_b = brackets.plan_bracket(
            b,
            market=q.market,
            tier=tier,
            exit_at_close=book.capabilities.exit_at_close if book else None,
            gap_p99_adverse=q.levels["gap_p99_adverse"],
        )
        enter = build_entry_plan(
            env,
            action=C.ACTION_ENTER,
            decided_by=C.STAGE_PM,
            reason_codes=[],
            warnings=warnings,
            market_ref=q.market_ref,
            bracket=plan_b,
            setup_score=b.setup_score,
        )
    except Exception as exc:
        report_error(state, C.N_VALIDATOR, C.VALIDATION_FAILED, exc)
        return fail(C.VALIDATION_FAILED)
    as_of = datetime.fromisoformat(state["swing_as_of"])  # step 7: execution gate
    codes = execution_gate_codes(
        flags, q.market, as_of=as_of, signal_date=date.fromisoformat(q.signal_date)
    )
    thesis = _text(pm, "thesis")
    if not codes:
        return _done(enter.model_dump(mode="json"),
                     {"eval_source": C.EVAL_ENTER, "bracket_id": b.bracket_id}, note=thesis)
    plan = build_entry_plan(
        env,
        action=C.ACTION_NO_TRADE,
        decided_by=C.STAGE_VALIDATOR,
        reason_codes=codes,
        warnings=warnings,
        market_ref=q.market_ref,
        shadow={"pm_decision": C.ACTION_ENTER, **plan_b},
        setup_score=b.setup_score,
    )
    return _done(plan.model_dump(mode="json"),
                 {"eval_source": C.EVAL_SHADOW, "bracket_id": b.bracket_id}, note=thesis)


def _quant_only(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    flags = C.RunFlags.from_state(state["swing_flags"])
    q = QuantSnapshot.from_state(state["swing_quant"])
    fail_ref = q.market_ref
    pick = state.get("swing_quant_pick")
    if not pick or not q.menu:
        return _fail(
            state, generated_at=generated_at, codes=[C.VALIDATION_FAILED], market_ref=fail_ref
        )
    item = next((b for b in q.menu if b.get("bracket_id") == pick.get("bracket_id")), None)
    if item is None:
        return _fail(
            state,
            generated_at=generated_at,
            codes=[C.VALIDATION_FAILED, C.RG_UNKNOWN_ID],
            market_ref=fail_ref,
        )
    b = Bracket.from_state(item)
    book = book_from_state(state.get("swing_book"))
    gate = gates.check_bracket(b, q, book)  # step 4: re-check
    if not gate.passed:
        return _fail(
            state,
            generated_at=generated_at,
            codes=[C.VALIDATION_FAILED, *gate.codes],
            market_ref=fail_ref,
        )
    pregate = state.get("swing_pregate") or {}
    tier = pick.get("tier", C.TIER_STANDARD)  # step 5: tier warnings
    warnings = list(pregate.get("warnings", ())) + list(
        gates.quant_tier(pregate.get("flags") or {})[1]
    )
    if q.market == C.MARKET_KR:
        warnings += microstructure_warnings(
            trigger=b.trigger,
            limit=b.limit,
            stop=b.stop,
            last_close=D(q.levels["close"]),
            after_market_price=q.kr.after_market_price if q.kr else None,
        )
    env = entry_envelope_from_state(state, generated_at=generated_at)
    try:  # step 6: sizing + ENTER check
        plan_b = brackets.plan_bracket(
            b,
            market=q.market,
            tier=tier,
            exit_at_close=book.capabilities.exit_at_close if book else None,
            gap_p99_adverse=q.levels["gap_p99_adverse"],
        )
        build_entry_plan(
            env,
            action=C.ACTION_ENTER,
            decided_by=C.STAGE_PM,
            reason_codes=[],
            warnings=warnings,
            market_ref=q.market_ref,
            bracket=plan_b,
            setup_score=b.setup_score,
        )
    except Exception as exc:
        report_error(state, C.N_VALIDATOR, C.VALIDATION_FAILED, exc)
        return _fail(
            state, generated_at=generated_at, codes=[C.VALIDATION_FAILED], market_ref=fail_ref
        )
    as_of = datetime.fromisoformat(state["swing_as_of"])  # step 7: execution gate
    codes = execution_gate_codes(
        flags, q.market, as_of=as_of, signal_date=date.fromisoformat(q.signal_date)
    )
    plan = build_entry_plan(
        env,
        action=C.ACTION_NO_TRADE,
        decided_by=C.STAGE_QUANT_ONLY,
        reason_codes=codes,
        warnings=warnings,
        market_ref=q.market_ref,
        shadow={"pm_decision": None, **plan_b},
        setup_score=b.setup_score,
    )
    return _done(
        plan.model_dump(mode="json"), {"eval_source": C.EVAL_SHADOW, "bracket_id": b.bracket_id}
    )


def materialize_entry(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    """§5.6: the quant-only shadow (step 0, then 4–8) or the LLM path (1–8); never raises."""
    try:
        if C.RunFlags.from_state(state["swing_flags"]).quant_only:
            return _quant_only(state, generated_at=generated_at)
        return _llm_entry(state, generated_at=generated_at)
    except Exception as exc:
        report_error(state, C.N_VALIDATOR, C.VALIDATION_FAILED, exc)
        return _fail(
            state, generated_at=generated_at, codes=[C.VALIDATION_FAILED], note=_fail_note(state)
        )


def materialize_entry_plan(
    state: Mapping[str, Any], *, generated_at: datetime
) -> tuple[str, dict, str]:
    """§2.2 signature: (outcome, payload, markdown)."""
    m = materialize_entry(state, generated_at=generated_at)
    return m.outcome, m.payload, m.markdown


def _pregate_exit(
    state: Mapping[str, Any], q: QuantSnapshot, pregate: Mapping[str, Any], *,
    generated_at: datetime,
) -> Materialized:
    env = entry_envelope_from_state(state, generated_at=generated_at)
    for market_ref in (q.market_ref, None):  # an unusable audit block never hides the codes
        try:
            plan = build_entry_plan(
                env,
                action=C.ACTION_NO_TRADE,
                decided_by=C.STAGE_PRE_GATE,
                reason_codes=list(pregate["codes"]),
                warnings=list(pregate.get("warnings", ())),
                market_ref=market_ref,
            )
        except (ValueError, ArithmeticError):
            continue
        return _done(plan.model_dump(mode="json"), None)
    raise ValueError("pre-gate plan did not validate")


def _llm_early_exit(
    state: Mapping[str, Any], q: QuantSnapshot, *, generated_at: datetime
) -> Materialized:
    """§2.3 Early Exit after a passed Pre-Gate: a Setup miss → a Trader miss → Risk Gate →
    Critic miss, in order (a Setup grade, no_setup included, a Trader recommendation, NO_TRADE
    included, and a Critic verdict, reject included, never end the run: R2, R3, R4)."""

    def fail() -> Materialized:  # a state no router sends here, or a Risk Gate error
        # The evidence misses ride on it once those nodes ran (R-18); before them (a Setup
        # grade outside SETUP_GRADES) no evidence node has a log entry, so there are none.
        return _fail(state, generated_at=generated_at, codes=[C.VALIDATION_FAILED],
                     market_ref=q.market_ref, note=LLM_FAIL_NOTE,
                     warnings=[*_pregate_warnings(state), *_evidence(state)])

    def decided(stage: str, codes: Sequence[str], note: str, *, extra: Sequence[str] = (),
                counterfactual: tuple[str | None, ...] | None = None) -> Materialized:
        return _decided(state, q, generated_at=generated_at, action=C.ACTION_NO_TRADE,
                        decided_by=stage, codes=codes, extra_warnings=extra,
                        counterfactual=counterfactual, note=note)

    setup = state.get("swing_setup_obj")
    if setup is None:
        return _review_miss(state, q, generated_at=generated_at, role=C.ROLE_SETUP,
                            stage=C.STAGE_SETUP_ANALYST, miss_code=C.SETUP_ANALYST_MISS,
                            extra_warnings=())
    if setup.get("overall_grade") not in C.SETUP_GRADES:  # every grade is advisory (R2)
        return fail()
    evidence = _evidence(state)  # the evidence nodes ran: their misses ride on every outcome
    trader = state.get("swing_trader_obj")
    if trader is None:
        return _review_miss(state, q, generated_at=generated_at, role=C.ROLE_TRADER,
                            stage=C.STAGE_TRADER, miss_code=C.TRADER_MISS,
                            extra_warnings=evidence)
    trader_id = trader.get("bracket_id")
    if trader.get("decision") not in C.TRADER_DECISIONS or not (
        isinstance(trader_id, str) and trader_id
    ):  # the schema requires both, so no router sends such a state here
        return fail()
    gate = state.get("swing_gate") or {}  # either recommendation went through the Risk Gate
    if gate.get("passed") is not True:
        gate_codes = list(gate.get("codes") or ())
        if not gate_codes:  # the Risk Gate node failed without a finding
            return fail()
        note = GATE_NOTE.format(bracket_id=gate.get("bracket_id") or trader_id,
                                codes=", ".join(gate_codes))
        return decided(C.STAGE_RISK_GATE, gate_codes, note, extra=evidence)
    critic = state.get("swing_critic_obj")
    if critic is None:
        return _review_miss(state, q, generated_at=generated_at, role=C.ROLE_CRITIC,
                            stage=C.STAGE_RISK_CRITIC, miss_code=C.CRITIC_MISS,
                            extra_warnings=evidence)
    return fail()  # every Critic verdict reaches the CIO (R4): no router sends such a state here


def materialize_early_exit(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    """§2.3 Early Exit: a failed Pre-Gate, else (standard variant) the LLM stage that stopped
    the run; a passed Pre-Gate on the quant-only variant is VALIDATION_FAILED. Never raises."""
    try:
        q = QuantSnapshot.from_state(state["swing_quant"])
        pregate = state.get("swing_pregate")
        if pregate and pregate.get("passed") is False and pregate.get("codes"):
            return _pregate_exit(state, q, pregate, generated_at=generated_at)
        flags = C.RunFlags.from_state(state["swing_flags"])
        if pregate and pregate.get("passed") is True and not flags.quant_only:
            return _llm_early_exit(state, q, generated_at=generated_at)
        return _fail(
            state,
            generated_at=generated_at,
            codes=[C.VALIDATION_FAILED],
            market_ref=q.market_ref,
            note=_fail_note(state),
        )
    except Exception as exc:
        report_error(state, C.N_EARLY_EXIT, C.VALIDATION_FAILED, exc)
        return _fail(
            state, generated_at=generated_at, codes=[C.VALIDATION_FAILED], note=_fail_note(state)
        )


def bracket_for_eval(final_state: Mapping[str, Any]) -> dict | None:
    """The bracket ``settle`` scores (§6.2).

    ENTER → the top-level bracket keys; SHADOW → ``shadow`` minus ``pm_decision``;
    COUNTERFACTUAL → ``plan_bracket`` of that menu bracket at tier standard; else None.
    """
    ev = final_state.get("swing_eval")
    if not ev:
        return None
    payload = final_state["swing_plan"]
    source = ev["eval_source"]
    if source == C.EVAL_ENTER:
        return {k: payload[k] for k in PLAN_BRACKET_KEYS}
    if source == C.EVAL_SHADOW:
        return {k: v for k, v in payload["shadow"].items() if k != "pm_decision"}
    q = QuantSnapshot.from_state(final_state["swing_quant"])
    item = next(b for b in q.menu if b["bracket_id"] == ev["bracket_id"])
    book = book_from_state(final_state.get("swing_book"))
    return brackets.plan_bracket(
        Bracket.from_state(item),
        market=q.market,
        tier=C.TIER_STANDARD,
        exit_at_close=book.capabilities.exit_at_close if book else None,
        gap_p99_adverse=q.levels["gap_p99_adverse"],
    )


# --- MANAGE (spec §5.6 manage, §3.14; rulings R-10, R-11, R-22, R-42) ----------------------


class ForcedExitError(RuntimeError):
    """A forced EXIT (or its ``--dev`` REVIEW) that could not be built: rc 1, nothing written."""


def manage_envelope_from_state(state: Mapping[str, Any], *, generated_at: datetime,
                               exit_before: date | None) -> dict:
    """Envelope from the snapshot (signal date, sources) and ``swing_position``."""
    q = QuantSnapshot.from_state(state["swing_quant"])
    pos = state["swing_position"]
    ticker = state["company_of_interest"]
    return manage_envelope(
        run_id=state["swing_run_id"], ticker=ticker,
        trade_date=date.fromisoformat(state["trade_date"]),
        signal_date=date.fromisoformat(q.signal_date), generated_at=generated_at,
        sources=dict(q.sources), position_id=pos["position_id"],
        entry_plan_id=pos["entry_plan_id"], position_snapshot_sha=pos["snapshot_sha"],
        previous_stop_price=manage_stop_price(position_from_state(pos), C.market_of(ticker)),
        exit_before=exit_before,
    )


def _manage_done(state: Mapping[str, Any], payload: dict, *,
                 with_facts: bool = True) -> Materialized:
    position = state.get("swing_position") if with_facts else None
    facts = (state.get("swing_quant") or {}).get("manage") if with_facts else None
    return Materialized(
        outcome=payload["action"], payload=payload,
        markdown=render_manage_markdown(payload, position=position, facts=facts),
        swing_eval=None,
    )


def _manage_fallback_envelope(state: Mapping[str, Any], *, generated_at: datetime) -> dict:
    ticker = state["company_of_interest"]
    pos = state["swing_position"]
    market = C.market_of(ticker)
    try:
        e0 = existing_exit_before(pos)
    except Exception:  # noqa: BLE001 — the last rung needs no readable entry plan
        e0 = None
    return manage_envelope(
        run_id=state["swing_run_id"], ticker=ticker,
        trade_date=date.fromisoformat(state["trade_date"]),
        signal_date=last_confirmed_weekday(datetime.fromisoformat(state["swing_as_of"]), market),
        generated_at=generated_at, sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED),
        position_id=pos["position_id"], entry_plan_id=pos["entry_plan_id"],
        position_snapshot_sha=pos["snapshot_sha"],
        previous_stop_price=manage_stop_price(position_from_state(pos), market),
        exit_before=e0,
    )


def _manage_fail(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    """REVIEW(VALIDATION_FAILED) by the VALIDATOR; each rung drops one more input (R-42): rung
    1 the snapshot envelope with the precheck warnings and the Position facts, rung 2 the same
    envelope without warnings or facts (the Position line "(not evaluated)"), rung 3 the
    fallback envelope."""
    try:
        pre = ManagePrecheck.from_state(state["swing_manage_precheck"])
        warnings: tuple[str, ...] = pre.warnings
    except Exception:  # noqa: BLE001
        warnings = ()
    try:
        e0 = existing_exit_before(state["swing_position"])
    except Exception:  # noqa: BLE001
        e0 = None
    last_exc: Exception | None = None
    for rung in range(3):
        try:
            env = (manage_envelope_from_state(state, generated_at=generated_at, exit_before=e0)
                   if rung < 2 else _manage_fallback_envelope(state, generated_at=generated_at))
            plan = build_manage_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_VALIDATOR,
                                     reason_codes=[C.VALIDATION_FAILED],
                                     warnings=list(warnings) if rung == 0 else [])
            return _manage_done(state, plan.model_dump(mode="json"), with_facts=rung == 0)
        except Exception as exc:  # noqa: BLE001 — try the next, smaller envelope
            last_exc = exc
    raise RuntimeError("cannot build a VALIDATION_FAILED manage plan") from last_exc


def _manage_plan(state: Mapping[str, Any], pre: ManagePrecheck, *,
                 generated_at: datetime) -> Materialized:
    flags = C.RunFlags.from_state(state["swing_flags"])
    warnings = list(pre.warnings)
    if not pre.verified and pre.forced_by is None:
        env = manage_envelope_from_state(state, generated_at=generated_at,
                                         exit_before=pre.exit_before)
        plan = build_manage_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_MANAGE_RULES,
                                 reason_codes=list(pre.codes), warnings=warnings)
        return _manage_done(state, plan.model_dump(mode="json"))
    env = manage_envelope_from_state(state, generated_at=generated_at, exit_before=pre.exit_before)
    if pre.forced_by is not None:
        # a verified night names the first forced rule; a band-only night (C-3) every true
        # non-price rule and its PRICE_UNVERIFIED, in contract order
        reason_codes = ([pre.forced_by] if pre.verified else
                        [c for c in C.REASON_CODES if c in {*pre.forced_hits, *pre.codes}])
        computed = {"action": C.ACTION_EXIT, "reason_codes": reason_codes,
                    "forced_by": pre.forced_by, "execution": C.MANAGE_EXEC_NEXT_OPEN,
                    "sell_pct_of_remaining": 100}
    else:
        computed = {"action": C.ACTION_HOLD, "reason_codes": [C.NO_CHANGE]}
    if flags.dev:
        plan = build_manage_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_VALIDATOR,
                                 reason_codes=[C.DEV_MODE], warnings=warnings,
                                 forced_by=pre.forced_by, shadow_action=computed["action"])
    else:
        plan = build_manage_plan(env, decided_by=C.STAGE_MANAGE_RULES, warnings=warnings,
                                 **computed)
    return _manage_done(state, plan.model_dump(mode="json"))


def materialize_manage(state: Mapping[str, Any], *, generated_at: datetime) -> Materialized:
    """The Manage Validator: REVIEW / EXIT / HOLD from the Pre-Check. It raises only
    ``ForcedExitError`` (a forced EXIT that cannot be built) and ``RuntimeError`` (not even the
    fallback VALIDATION_FAILED envelope builds); both are rc 1 (ruling R-10)."""
    forced_by = None
    try:
        pre = ManagePrecheck.from_state(state["swing_manage_precheck"])
        forced_by = pre.forced_by
        return _manage_plan(state, pre, generated_at=generated_at)
    except Exception as exc:
        if forced_by is not None:
            raise ForcedExitError(f"forced {forced_by} EXIT could not be built") from exc
        report_error(state, C.N_MANAGE_VALIDATOR, C.VALIDATION_FAILED, exc)
        return _manage_fail(state, generated_at=generated_at)


def materialize_manage_plan(
    state: Mapping[str, Any], *, generated_at: datetime
) -> tuple[str, dict, str]:
    """§2.2 signature: (outcome, payload, markdown)."""
    m = materialize_manage(state, generated_at=generated_at)
    return m.outcome, m.payload, m.markdown
