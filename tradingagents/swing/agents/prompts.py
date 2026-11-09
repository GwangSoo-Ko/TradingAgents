"""Common prompt blocks, brief slices and analyst headers of the swing agents (spec §4.1, §4.3).

The §4.3 blocks below are the text of the python block under the spec's ``### 4.3`` heading,
verbatim. Every swing prompt is ``[SystemMessage(swing_system(market)), HumanMessage(body)]``; a
structured body ends with ``{NO_EXTERNAL_TOOLS}{lang} {ID_RULE}``, a debater body with
``.{lang} {ID_RULE}``, and the language instruction is read at call time, inside ``run_config``.
Numbers reach a prompt only inside code-rendered blocks (``brief_slice``,
``chosen_bracket_row``, the CIO's ``decision_facts`` block); the analyst headers are built by
code from the validated picks, so unparsed model prose never becomes a header.

This is the only agents module that imports ``tradingagents.agents.context`` (three pure
formatters), ``tradingagents.agents.structured`` and ``tradingagents.agents.schemas`` (ruling
R-51); the other agent modules take those names from here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from tradingagents.agents import structured
from tradingagents.agents.context import (
    get_language_instruction,
    opponent_argument_or_opening as opponent_argument_or_opening,
    report_or_absent as report_or_absent,
)
from tradingagents.agents.schemas import SentimentBand
from tradingagents.swing import contract as C
from tradingagents.swing.quant.brief import BRACKET_TABLE_HEADER, BRACKET_TABLE_RULE

# §4.3 common blocks, verbatim.
SWING_FRAME = (
    "You work on a short-term swing-trading desk, not an investment committee. Horizon: 2-10 trading sessions "
    "on daily bars. This run happens after the latest session closed, so nothing trades tonight: the output is "
    "a conditional, long-only plan for the next session, and its bracket id fixes every rule below. Entry: "
    "one order, valid for the next session only; a BUY_STOP_LIMIT entry (every breakout entry and a pullback's "
    "E1) is cancelled when the session opens above its limit or at or below its stop, a LIMIT entry (a "
    "pullback's E2) is cancelled when the session opens at or below its stop, and a KR entry session locked "
    "at the upper price limit never fills. Exits, all mechanical: the stop and the target during a session; "
    "from the second session an open at or below the stop or at or above the target exits at that open; the "
    "time stop; the close of the last session before exit_before; and the invalidation -- from the fill "
    "session's close on, a close below the bracket's invalidation level exits at the next open, often before "
    "the stop is reached. In operation the order software executes the stop, the target, the time stop and "
    "exit_before, and the nightly manage run forces the invalidation exit. NO_TRADE is a normal outcome: a "
    "skipped trade costs nothing; a failed one usually costs about 1R -- less when the invalidation exits "
    "first, more when a gap jumps the stop. Judge each candidate on its evidence; do not trade to look "
    "decisive and do not refuse a clean candidate to look prudent.")
NUMBERS_RULE = (
    "Only numbers inside the QUANT BRIEF block, or a SWING SLEEVE / OPEN SWING POSITION / DECISION FACTS block, "
    "were computed by code; they are authoritative. Numbers in analyst reports, the debate or another agent's text are "
    "quotations: trust them only where they match the brief. Never compute, round, extrapolate or propose a "
    "price, percentage, R:R, size, session count or date. Refer to setups, brackets and options only by their "
    "ids (S1, B2, TS1); if a figure you need is not in the brief, write 'not in brief' and reason without it.")
MISSING_DATA_RULE = (
    "A section marked DATA_UNAVAILABLE or UNVERIFIED is an absence, not a neutral finding: name it, lower your "
    "confidence, and never reconstruct it from other evidence (do not infer investor flows from price, or an "
    "event date from news tone). NOT_APPLICABLE means the data does not exist for this market and is not a signal.")
HORIZON_RULE = (
    "Ignore long-horizon arguments -- valuation, moat, multi-quarter growth, multi-month targets -- unless a "
    "dated catalyst inside the holding window makes them move the price now.")
KR_MECHANICS = (
    "Korean market mechanics: the daily price limit is +/-30% of the base price, so a stop can be jumped by a "
    "limit move or a halt. A static volatility interruption fires at +/-10% from the reference single price and a "
    "dynamic one at +/-3% (KOSPI200 members) or +/-6% (others) from the last trade; either pauses trading for a "
    "two-minute single-price auction, so a stop-triggered entry can slip. Prices in the brief are "
    "regular-session (09:00-15:30) prices; the KRX after-market (16:00-20:00) last price, when the brief has "
    "one (a historical run has none), is the best read on the next open. Investor-flow figures are net shares "
    "bought (negative when sold) over 1, 5 and 20 sessions as a ratio of ADV20 shares, and include after-market "
    "trading. Before any model runs, the Pre-Gate has already refused a halted stock and one under a warning, "
    "risk, short-term-overheating or other active or long-term exchange designation, so none of those reaches "
    "you; a caution designation or a designation notice can remain, and code forces the reduced tier for it.")
US_MECHANICS = (
    "US market mechanics: no daily price limit; overnight gaps on earnings and news are the main stop-slippage "
    "risk. Investor-flow, exchange-notice and DART sections are NOT_APPLICABLE here.")
DUPLICATE_SOURCES_RULE = (
    "The catalyst and sentiment reports can cite the same headlines; a headline that appears in both counts as "
    "one piece of evidence, not two.")
ID_RULE = ("Write ids, enum values and the ticker exactly as given, in English, even when the prose is in "
           "another language.")
STRUCTURAL_GAPS_NOTE = (
    "On a historical run some sources are missing on every candidate -- the data status names them on its "
    "STRUCTURAL line: that absence is how the run is built, not a data gap of this trade, and no reason by "
    "itself to lower confidence or the tier.")

NO_EXTERNAL_TOOLS = structured.NO_EXTERNAL_TOOLS  # re-export: the long-term constant itself

NOT_PARSED = "not parsed"
HISTORICAL_SENTIMENT = "not available (historical run)"
ABSENT = "(absent)"
# A pseudo-section for ``brief_slice``: the returns line of ``trend_rs`` only (the Catalyst's diet).
TREND_RS_RETURNS = "trend_rs (returns line only)"
# The first two lines render_sentiment_report writes (agents/schemas.py:663-666) for a valid
# SentimentReport, in exactly that form: a known band (longest first, so "Mildly Bullish" is
# never read as "Bullish"), the score 0.0-10.0 in ASCII digits with one decimal (``:.1f`` of a
# 0-10 float) and a known confidence. The reused node's free-text fallback is not marked as
# such, so a reply that writes this exact header is read like the structured one -- with the
# band, range and confidence the schema validates; any other spelling or score is
# HEADER_UNPARSED (final review M3).
SENTIMENT_HEADER_RE = re.compile(
    r"\A\*\*Overall Sentiment:\*\* \*\*(?P<band>"
    + "|".join(re.escape(b.value) for b in sorted(SentimentBand, key=lambda b: -len(b.value)))
    + r")\*\* \(Score: (?P<score>10\.0|[0-9]\.[0-9])/10\)\n"
    r"\*\*Confidence:\*\* (?P<confidence>Low|Medium|High)(?:\n|\Z)"
)


def swing_system(market: str) -> str:
    """The system message: FRAME, NUMBERS, MISSING_DATA, HORIZON and the market's mechanics."""
    return "\n".join([SWING_FRAME, NUMBERS_RULE, MISSING_DATA_RULE, HORIZON_RULE,
                      KR_MECHANICS if market == C.MARKET_KR else US_MECHANICS])


def trend_returns_line(state: Mapping[str, Any]) -> str:
    """The ``returns: ...`` line of the rendered ``trend_rs`` section, else its first line (the
    section's marker when the section is not rendered)."""
    lines = str(state["swing_brief"]["trend_rs"]).splitlines() or [""]
    return next((line for line in lines if line.startswith("returns: ")), lines[0])


def brief_slice(state: Mapping[str, Any], *sections: str) -> str:
    """The named brief sections inside ``<quant_brief>`` (ruling R-33); ``TREND_RS_RETURNS``
    renders only the returns line of ``trend_rs``; any other unknown name is a KeyError."""
    brief = state["swing_brief"]
    parts = []
    for name in sections:
        if name == TREND_RS_RETURNS:
            parts.append(f"### {name.upper()}\n{trend_returns_line(state)}")
            continue
        if name not in C.BRIEF_SECTIONS:
            raise KeyError(f"{name!r} is not a brief section (contract.BRIEF_SECTIONS)")
        parts.append(f"### {name.upper()}\n{brief[name]}")
    return "<quant_brief>\n" + "\n\n".join(parts) + "\n</quant_brief>"


def language_instruction() -> str:
    """``get_language_instruction()``, read at call time (inside the run's ``run_config``)."""
    return get_language_instruction()


def market_of_state(state: Mapping[str, Any]) -> str:
    return state["swing_quant"]["market"]


def signal_date_of(state: Mapping[str, Any]) -> str:
    return state["swing_quant"]["signal_date"]


def menu_ids(state: Mapping[str, Any]) -> tuple[str, ...]:
    """This run's bracket ids in menu order (empty when the quant layer built no menu)."""
    return tuple(b["bracket_id"] for b in (state["swing_quant"].get("menu") or ()))


def parse_sentiment_header(report: str) -> dict | None:
    """``{"band", "score", "confidence"}`` from the code-rendered header, else ``None``.

    ``score`` stays as written (``"6.2"``); ``confidence`` is lower case.
    """
    if not isinstance(report, str):
        return None
    match = SENTIMENT_HEADER_RE.match(report)
    if match is None:
        return None
    return {"band": match["band"], "score": match["score"],
            "confidence": match["confidence"].lower()}


def _obj(state: Mapping[str, Any], key: str, *fields: str) -> Mapping[str, Any] | None:
    """The node's validated pick when it holds every named field, else ``None``."""
    obj = state.get(key)
    if isinstance(obj, Mapping) and all(obj.get(f) for f in fields):
        return obj
    return None


def setup_header(state: Mapping[str, Any]) -> str:
    obj = _obj(state, "swing_setup_obj", "overall_grade")
    if obj is None:
        return f"Setup: {NOT_PARSED}"
    preferred = obj.get("preferred_bracket_id") or "none"
    return f"Setup: grade {obj['overall_grade']}, preferred {preferred}"


def catalyst_header(state: Mapping[str, Any]) -> str:
    obj = _obj(state, "swing_catalyst_obj", "catalyst_bias", "flow_bias")
    if obj is None:
        return f"Catalyst: {NOT_PARSED}"
    return f"Catalyst: {obj['catalyst_bias']}; flows: {obj['flow_bias']}"


def sentiment_header(state: Mapping[str, Any], *, with_score: bool = True) -> str:
    """The sentiment report's header in one phrase (spec §4.3): ``Sentiment: Mildly Bullish
    6.2/10, confidence medium``, ``not parsed`` or the historical stub. ``with_score=False`` is
    the CIO's decision-facts line, whose numbers are code-computed only: the 0-10 score is the
    sentiment model's own and stays in the quoted sentiment report."""
    if (state.get("swing_flags") or {}).get("historical"):
        return f"Sentiment: {HISTORICAL_SENTIMENT}"
    parsed = parse_sentiment_header(state.get("sentiment_report") or "")
    if parsed is None:
        return f"Sentiment: {NOT_PARSED}"
    score = f" {parsed['score']}/10" if with_score else ""
    return f"Sentiment: {parsed['band']}{score}, confidence {parsed['confidence']}"


def analyst_headers(state: Mapping[str, Any]) -> str:
    return f"{setup_header(state)} | {catalyst_header(state)} | {sentiment_header(state)}"


def debate_side(state: Mapping[str, Any], side: str) -> str:
    """One debate side, or ``ABSENT`` when it is empty (a failed or skipped debater)."""
    text = ((state.get("swing_debate") or {}).get(side) or "").strip()
    return text or ABSENT


def trader_recommendation(state: Mapping[str, Any]) -> str:
    """The Trader's recommendation in one phrase: ``PROPOSE B1``, ``NO_TRADE B1 (skeptic_stronger)``
    (the reason only on a NO_TRADE that has one -- a PROPOSE's leftover reason is not shown),
    ``ABSENT`` when there is no valid Trader object."""
    trader = state.get("swing_trader_obj")
    if not isinstance(trader, Mapping) or not trader.get("decision"):
        return ABSENT
    text = f"{trader['decision']} {trader.get('bracket_id') or ''}".strip()
    reason = trader.get("no_trade_reason")
    if trader["decision"] == C.ACTION_NO_TRADE and reason:
        return f"{text} ({reason})"
    return text


def critic_recommendation(state: Mapping[str, Any]) -> str:
    """The Critic's recommendation in one phrase: ``acceptable; concern codes: none``,
    ``reject; concern codes: gap_risk``, ``ABSENT`` when there is no valid Critic object."""
    critic = state.get("swing_critic_obj")
    if not isinstance(critic, Mapping) or not critic.get("verdict"):
        return ABSENT
    codes = critic.get("concern_codes")
    named = ", ".join(str(c) for c in codes) if isinstance(codes, (list, tuple)) else ""
    return f"{critic['verdict']}; concern codes: {named or 'none'}"


def structural_gaps_note(state: Mapping[str, Any]) -> str:
    """``" " + STRUCTURAL_GAPS_NOTE`` on a historical run, else ``""`` (spliced after the
    Critic's data-gap bullet and the CIO's data rule)."""
    historical = (state.get("swing_flags") or {}).get("historical")
    return " " + STRUCTURAL_GAPS_NOTE if historical else ""


def chosen_bracket_row(state: Mapping[str, Any], bracket_id: str | None) -> str:
    """The brief's own table row of ``bracket_id`` under the table header and rule."""
    prefix = f"| {bracket_id} |"
    for line in ((state.get("swing_brief") or {}).get("brackets") or "").splitlines():
        if line.startswith(prefix):
            return "\n".join([BRACKET_TABLE_HEADER, BRACKET_TABLE_RULE, line])
    return f"(bracket {bracket_id} is not in this run's table)"


def swing_messages(market: str, body: str) -> list[BaseMessage]:
    return [SystemMessage(content=swing_system(market)), HumanMessage(content=body)]
