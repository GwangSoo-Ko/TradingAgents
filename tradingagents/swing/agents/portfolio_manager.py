"""Swing Portfolio Manager (spec §4.4.8): the desk's CIO, who makes the final decision.

Role ``swing_portfolio_manager`` (deep tier), static schema ``SwingPMPick``, which has no
``bracket_id``: the CIO approves or rejects only the bracket the trader named and code's gates
passed, and changes no number. Every role before it only recommends. It reads every brief
section but ``manage``, the three analyst reports, both debate sides, the Trader's rationale,
the Critic's critique and the code-rendered ``<decision_facts>`` block
(``decision_facts.render_decision_facts``; design §5.4, ruling R7). A miss is
``REVIEW [PM_MISS]``.

The answer is a decision memo (design §5.6). After it parses, ``check_memo`` asks that it
answers every objection and recommendation it must (``memo_coverage_gaps``, rulings P-10 and
P-11); a memo that skips one is asked once more naming only the missing sources
(``llm._after_failed_check``, P4B-3), and a memo that still skips one, or that cannot be
re-asked, is a ``SCHEMA_INVALID`` miss the node names on stderr (R6).

Account isolation (§2.6, I7): this is the only module under ``tradingagents/swing/agents`` that
reads the swing book. The sleeve block below is built from the swing sleeve alone; a long-term
holding of the name appears only as the fixed reference note, never with its figures.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from langchain_core.messages import BaseMessage

from tradingagents.swing import contract as C
from tradingagents.swing.agents.debaters import picked_report
from tradingagents.swing.agents.decision_facts import PM_SECTIONS, render_decision_facts
from tradingagents.swing.agents.llm import (
    SwingCallCounter,
    miss_report,
    run_structured_node,
)
from tradingagents.swing.agents.picks import SwingPMPick, enum_token
from tradingagents.swing.agents.prompts import (
    ABSENT,
    DUPLICATE_SOURCES_RULE,
    ID_RULE,
    NO_EXTERNAL_TOOLS,
    brief_slice,
    chosen_bracket_row,
    debate_side,
    language_instruction,
    market_of_state,
    report_or_absent,
    structural_gaps_note,
    swing_messages,
)
from tradingagents.swing.agents.risk_critic import trader_rationale

_ADVOCATE, _SKEPTIC, _SETUP, _, _, _TRADER, _CRITIC = C.OBJECTION_SOURCES
_ACCEPTABLE, _, _REJECT = C.CRITIC_VERDICTS
_NO_SETUP = C.SETUP_GRADES[-1]
SLEEVE_TEMPLATE = (
    "**SWING SLEEVE** -- {n_open}/{max_positions} positions open, {n_working} working "
    "entries, open risk\n"
    "{open_risk_bps} bps of sleeve against a cap of {max_heat_bps} bps."
)
LONG_TERM_NOTE = (
    "A long-term position in this name exists in a separate sleeve run by another process.\n"
    "It is reference only: it makes this setup neither better nor worse, you cannot resize "
    "or exit it, and its\n"
    "only effect is the reduced risk tier that code applies."
)
NO_BOOK_SLEEVE = (
    "**SWING SLEEVE** -- not provided in this run (no book; sleeve limits were not applied)."
)
PM_TEMPLATE = (
    "As the Swing Portfolio Manager you are the desk's CIO and make the final decision on this "
    "candidate: your\n"
    "ENTER becomes the order. You approve or reject the one bracket the trader named, which "
    "code's gates passed,\n"
    "and you set the risk tier; you cannot pick another bracket or change any number. Review "
    "everything below.\n"
    "{instrument_context}\n"
    "{sleeve_block}\n"
    "{brief}\n"
    "{decision_facts}\n"
    "Chosen bracket: {bracket_row}\n"
    "Setup report: {setup_report}\n"
    "Catalyst and flow report: {catalyst_report}\n"
    "Sentiment report: {sentiment_report}\n"
    "{duplicate_sources_rule}\n"
    "Long-Setup Advocate: {advocate}\n"
    "No-Trade Skeptic: {skeptic}\n"
    "Trader's rationale: {trader_rationale}\n"
    "Risk critic's critique: {critique}\n"
    "\n"
    "How you decide:\n"
    "- Your ENTER becomes the order or, when the facts block's execution line says shadow, a "
    "shadow plan scored by\n"
    "  the same rules. Your memo is stored and judged later against the outcome.\n"
    "- Every role before you only recommends; code's gates are the only vetoes. Answer each "
    "refusal and each\n"
    "  approval on its evidence, never by the order in which the roles spoke.\n"
    "- Passing a condition the brief lists for every candidate of its kind is not evidence, "
    "nor is a score term it\n"
    "  says every candidate earns. The stock's own score terms beyond the scanner are "
    "evidence, and so is how far\n"
    "  inside the scanner limits a value sits (its limits line); the market-regime term is "
    "about tonight, the same\n"
    "  for every candidate on that index, not about this stock. Justify the decision only by "
    "what lies beyond the\n"
    "  scanner. State the pre-signal volume trend as the code line words it. Where a role's "
    "numbers, session order\n"
    "  or trend word differ from the brief, the brief is right: say so; a reading of levels "
    "that the numbers\n"
    "  support is no difference.\n"
    "- ENTER carries the burden of proof: when the edge is unclear, decide NO_TRADE. reduced "
    "is no way out of a\n"
    "  doubt about the edge; use it only for a remaining risk you can name in reduced_for. "
    "When the facts block\n"
    "  says code forces reduced, the tier is reduced already: keep risk_tier standard unless "
    "you name a further risk.\n"
    "- Both are errors: refusing because something is \"not in brief\" when the brief holds "
    "it, and approving because\n"
    "  the scanner passed the candidate.\n"
    "- Respect what each role could see (the facts block lists it): a role's \"not in my "
    "brief\" was true for that\n"
    "  role when its list lacks the section. A DATA_UNAVAILABLE or UNVERIFIED section is an "
    "absence you name.{structural_gaps}\n"
    "- Address the same-level retries, the track record and the quant-only baseline in "
    "TRACK_RECORD; a small sample\n"
    "  is a reason to weigh them lightly, not to skip them. SAME-LEVEL RETRIES lists the "
    "recent plans of the same\n"
    "  setup kind and entry kind near tonight's level (its header names the window), each row "
    "with its own entry\n"
    "  level; a plan the track record shows but that list does not is not a same-level retry: "
    "it was at another\n"
    "  level, of another setup or entry kind, or older than the window.\n"
    "- Judge the chosen bracket on its own -- its invalidation level, stop and time stop "
    "against this setup -- and\n"
    "  compare it in the memo with the menu's other brackets on the invalidation basis; a "
    "chosen bracket that\n"
    "  compares unacceptably is a reason for NO_TRADE.\n"
    "- When you state an exit, use its own number: a close below the bracket's invalidation "
    "level -- not the signal\n"
    "  close, the trigger, a high or the breakout level -- exits at the next open. Neither "
    "the stop nor the\n"
    "  invalidation caps a gap: an open at or below the stop exits at that open, and an "
    "invalidation exit takes the\n"
    "  next open as it comes.\n"
    "Answer through the tool with:\n"
    "- decision: ENTER | NO_TRADE\n"
    "- risk_tier: standard | reduced. reduced_for: with reduced, each remaining risk you "
    "can name, from\n"
    "  gap_risk, event_proximity, data_gap, regime, flow, setup_quality; with standard, "
    "empty (with NO_TRADE\n"
    "  keep standard and empty)\n"
    "- no_trade_reason: with NO_TRADE one of the list below, with ENTER null:\n"
    "  weak_setup | skeptic_stronger | catalyst_risk | extended_or_crowded | "
    "flow_against | regime | data_doubt | other\n"
    "- decisive_evidence: the evidence that decided it, citing brief ids -- never a "
    "condition or score term the\n"
    "  scanner guarantees\n"
    "- objections: one item per objection or recommendation you answer, each with "
    "source, issue and response;\n"
    "  source is one of advocate | skeptic | setup | catalyst | sentiment | trader | "
    "critic. With ENTER answer the\n"
    "  skeptic's strongest objection, each critic concern code (name the code in the "
    "issue) and every refusal\n"
    "  before you (a setup no_setup, a trader NO_TRADE, a critic reject). With NO_TRADE "
    "answer the advocate's\n"
    "  strongest argument and every entry recommendation before you (a trader PROPOSE, a "
    "critic acceptable).\n"
    "- would_be_wrong_if: what would show this decision wrong, and the signal that would "
    "show it\n"
    "- thesis: 2-4 sentences: setup, trigger, why now, what the invalidation level and "
    "the stop protect against\n"
    "{no_external_tools}{lang} {id_rule}"
)


def build_swing_sleeve_block(state: Mapping[str, Any]) -> str:
    """The SWING SLEEVE block (§4.4.8): code-rendered numbers of the swing sleeve only."""
    book = state["swing_book"]
    if not isinstance(book, Mapping):
        return NO_BOOK_SLEEVE  # dev / historical: no book, so no sleeve limits were applied
    sleeve = book["sleeve"]
    block = SLEEVE_TEMPLATE.format(
        n_open=len(book["positions"]),
        max_positions=sleeve["max_positions"],
        n_working=len(book["working_entries"]),
        open_risk_bps=sleeve["open_risk_bps"],
        max_heat_bps=sleeve["max_heat_bps"],
    )
    if state["company_of_interest"] in book["long_term_tickers"]:
        return f"{block}\n{LONG_TERM_NOTE}"
    return block


def _critic_field(state: Mapping[str, Any], key: str) -> str:
    critic = state["swing_critic_obj"]
    value = critic.get(key) if isinstance(critic, Mapping) else None
    return value.strip() if isinstance(value, str) and value.strip() else ABSENT


def build_pm_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    trader = state["swing_trader_obj"]
    bracket_id = trader.get("bracket_id") if isinstance(trader, Mapping) else None
    body = PM_TEMPLATE.format(
        instrument_context=state["instrument_context"],
        sleeve_block=build_swing_sleeve_block(state),
        brief=brief_slice(state, *PM_SECTIONS),
        decision_facts=render_decision_facts(state),
        bracket_row=chosen_bracket_row(state, bracket_id),
        setup_report=report_or_absent(
            picked_report(state, "swing_setup_report", "swing_setup_obj"), "setup"
        ),
        catalyst_report=report_or_absent(
            picked_report(state, "swing_catalyst_report", "swing_catalyst_obj"),
            "catalyst and flow",
        ),
        sentiment_report=report_or_absent(state["sentiment_report"], "sentiment"),
        duplicate_sources_rule=DUPLICATE_SOURCES_RULE,
        advocate=debate_side(state, "advocate"),
        skeptic=debate_side(state, "skeptic"),
        trader_rationale=trader_rationale(state),
        critique=_critic_field(state, "critique"),
        structural_gaps=structural_gaps_note(state),
        no_external_tools=NO_EXTERNAL_TOOLS,
        lang=language_instruction(),
        id_rule=ID_RULE,
    )
    return swing_messages(market_of_state(state), body)


class MemoCoverageError(ValueError):
    """A parsed memo that does not answer an objection or recommendation it must (R6).

    ``gaps`` holds the code-built gap tokens (``memo_coverage_gaps``), which the node's memo
    re-ask names in its correction (design 2026-10-22 §4.2); the message is ``memo misses: ...``.
    """

    def __init__(self, gaps: Sequence[str]) -> None:
        self.gaps = tuple(gaps)
        super().__init__("memo misses: " + ", ".join(self.gaps))


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _side_spoke(state: Mapping[str, Any], side: str) -> bool:
    text = _mapping(state.get("swing_debate")).get(side)
    return isinstance(text, str) and bool(text.strip())


def memo_coverage_gaps(state: Mapping[str, Any], memo: Mapping[str, Any]) -> list[str]:
    """What the memo must answer and does not (design §5.6, rulings P-10 and P-11), in order.

    ENTER: the skeptic (when its debate side spoke), each Critic concern code no ``critic``
    objection names (``critic:<code>``, searched in ``enum_token(issue + " " + response)``), then
    a Setup ``no_setup``, a Trader NO_TRADE and a Critic reject without an objection of that
    source. NO_TRADE: the advocate (when its side spoke), then a Trader PROPOSE and a Critic
    acceptable without one. Extra objections are fine; a missing or malformed role output is
    nothing to answer, so this never raises on a degenerate state.
    """
    objections = [o for o in (memo.get("objections") or []) if isinstance(o, Mapping)]
    answered = {o.get("source") for o in objections}
    setup = _mapping(state.get("swing_setup_obj"))
    trader = _mapping(state.get("swing_trader_obj"))
    critic = _mapping(state.get("swing_critic_obj"))
    gaps: list[str] = []
    if memo.get("decision") == C.ACTION_ENTER:
        if _side_spoke(state, _SKEPTIC) and _SKEPTIC not in answered:
            gaps.append(_SKEPTIC)
        critic_texts = [enum_token(f"{o.get('issue') or ''} {o.get('response') or ''}")
                        for o in objections if o.get("source") == _CRITIC]
        codes = critic.get("concern_codes")
        for code in codes if isinstance(codes, (list, tuple)) else ():
            if isinstance(code, str) and not any(code in text for text in critic_texts):
                gaps.append(f"{_CRITIC}:{code}")
        required = ((_SETUP, setup.get("overall_grade") == _NO_SETUP),
                    (_TRADER, trader.get("decision") == C.ACTION_NO_TRADE),
                    (_CRITIC, critic.get("verdict") == _REJECT))
    else:
        if _side_spoke(state, _ADVOCATE) and _ADVOCATE not in answered:
            gaps.append(_ADVOCATE)
        required = ((_TRADER, trader.get("decision") == C.TRADER_PROPOSE),
                    (_CRITIC, critic.get("verdict") == _ACCEPTABLE))
    gaps += [source for source, due in required if due and source not in answered]
    return gaps


def check_memo(state: Mapping[str, Any], memo: Mapping[str, Any]) -> None:
    """The PM node's ``check``: ``MemoCoverageError`` naming every gap, else nothing."""
    gaps = memo_coverage_gaps(state, memo)
    if gaps:
        raise MemoCoverageError(gaps)


def _objection_line(objection: Any) -> str:
    o = _mapping(objection)
    return f"- {o.get('source')}: {o.get('issue')} -- {o.get('response')}\n"


def render_pm_report(obj: dict | None, miss_code: str | None) -> str:
    """The code-rendered memo, item by item, or the fixed miss marker (raw prose never enters
    state, R-34). Memo fields are read with ``.get``, so an older pick renders none/n/a."""
    if obj is None:
        return miss_report(miss_code)
    objections = obj.get("objections") or []
    lines = "".join(_objection_line(o) for o in objections) or "- none\n"
    return (
        f"**Decision**: {obj['decision']}\n"
        f"**Risk tier**: {obj['risk_tier']}\n"
        f"**Reduced for**: {', '.join(obj.get('reduced_for') or []) or 'none'}\n"
        f"**No-trade reason**: {obj.get('no_trade_reason') or 'n/a'}\n\n"
        f"**Decisive evidence**: {obj.get('decisive_evidence') or 'n/a'}\n\n"
        f"**Objections answered**:\n{lines}\n"
        f"**Would be wrong if**: {obj.get('would_be_wrong_if') or 'n/a'}\n\n"
        f"**Thesis**: {obj.get('thesis') or 'n/a'}"
    )


def make_pm_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    def pm_node(state: Mapping[str, Any]) -> dict:
        return run_structured_node(
            llm, counter, state, role=C.ROLE_PM, schema=SwingPMPick,
            build_messages=build_pm_messages, render=render_pm_report,
            report_key="swing_pm_report", obj_key="swing_pm_obj", check=check_memo,
        )

    return pm_node
