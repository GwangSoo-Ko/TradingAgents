"""Swing Long Advocate and No-Trade Skeptic (spec §4.4.4, §4.4.5): one round, plain calls.

The advocate argues for one bracket of the table, the skeptic (whose default is NO_TRADE)
answers it and speaks last; both read the same evidence block. Each is one plain request
(``invoke_plain``); a failed call leaves that side ``""``, which the validator reports as the
evidence warning ``DEBATE_INCOMPLETE``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.messages import BaseMessage

from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import (
    MISS_LLM_ERROR,
    PlainResult,
    SwingCallCounter,
    invoke_plain,
    llm_log_entry,
    report_result_error,
    trace_raw,
)
from tradingagents.swing.agents.prompts import (
    DUPLICATE_SOURCES_RULE,
    ID_RULE,
    brief_slice,
    language_instruction,
    market_of_state,
    opponent_argument_or_opening,
    report_or_absent,
    swing_messages,
)

DEBATE_SECTIONS = (
    "header", "regime", "trend_rs", "setups", "brackets", "events", "kr_flow", "kr_status",
    "track_record",
)
DEBATE_EVIDENCE = (
    "{instrument_context}\n{brief}\nSetup report: {setup_report}\nCatalyst and flow report: "
    "{catalyst_report}\nSentiment report: {sentiment_report}\n{duplicate_sources_rule}"
)
ADVOCATE_TEMPLATE = (
    "You are the Long-Setup Advocate in a one-round debate; the No-Trade Skeptic answers you "
    "and speaks last.\n"
    "{evidence}\n"
    "\n"
    "Make the strongest honest case for ONE bracket from the table. Name its id in your "
    "first sentence. Then argue:\n"
    "why the setup is valid now (structure, relative strength, regime, the pre-signal volume "
    "lines and their code-stated\n"
    "trend in TREND_RS); why "
    "the catalysts and flows support rather than threaten a hold to the time stop; whether "
    "the stock is crowded --\n"
    "judge any run-up from the TREND_RS returns and read the sentiment report only for what "
    "the crowd says\n"
    "(euphoric chatter after a run-up is reversal risk you must answer; capitulation near "
    "support can help); and\n"
    "why ordinary noise will not close the stock below the setup's invalidation level after "
    "the fill (such a close\n"
    "exits at the next open). End with the single fact that would make you drop the trade. "
    "If no bracket deserves\n"
    "capital, say so in one sentence -- conceding beats a weak case.\n"
    "Speak to the skeptic directly, no headings, at most 300 words.{lang} {id_rule}"
)
SKEPTIC_TEMPLATE = (
    "You are the No-Trade Skeptic in a one-round debate; you speak last.\n"
    "{evidence}\n"
    "Advocate's argument: {advocate}\n"
    "\n"
    "Your default is NO_TRADE; your job is to test whether the advocate's bracket has an "
    "edge over doing nothing.\n"
    "Answer point by point: Is the setup marginal by the brief's own evidence (loose base, "
    "extension, weak\n"
    "relative strength, or -- only for a RESISTANCE target -- resistance close to the "
    "target)? What inside the\n"
    "window could gap through the stop or close the stock below the invalidation level (a "
    "dated event, a filing,\n"
    "the after-market move, limit or VI dynamics)? Is the flow or sentiment picture "
    "distributive, crowded or\n"
    "simply missing? Would the entry trigger only on a chase? If the brief's track-record "
    "section gives this\n"
    "setup type's settled record or its same-level retries, weigh them; otherwise do not "
    "invoke generic base\n"
    "rates. Concede a clean setup; do not invent risks the evidence does not show.\n"
    "Finish with exactly one sentence: \"NO_TRADE because ...\" or \"The trade survives "
    "scrutiny; the remaining risk is ...\".\n"
    "No headings, at most 300 words.{lang} {id_rule}"
)


def picked_report(state: Mapping[str, Any], report_key: str, obj_key: str) -> str:
    """An analyst's report when its node left a valid object, else ``""``.

    A miss keeps ruling R-34's fixed marker in the report key for the report tree; the
    debaters and the CIO read it as an absent report (spec §4.4.4, §4.4.8), never as the
    diagnostic code.
    """
    return state[report_key] if state.get(obj_key) is not None else ""


def debate_evidence(state: Mapping[str, Any]) -> str:
    """The block both debaters read: instrument, brief slices, the three analyst reports."""
    return DEBATE_EVIDENCE.format(
        instrument_context=state["instrument_context"],
        brief=brief_slice(state, *DEBATE_SECTIONS),
        setup_report=report_or_absent(
            picked_report(state, "swing_setup_report", "swing_setup_obj"), "setup"
        ),
        catalyst_report=report_or_absent(
            picked_report(state, "swing_catalyst_report", "swing_catalyst_obj"),
            "catalyst and flow",
        ),
        sentiment_report=report_or_absent(state["sentiment_report"], "sentiment"),
        duplicate_sources_rule=DUPLICATE_SOURCES_RULE,
    )


def build_advocate_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    body = ADVOCATE_TEMPLATE.format(
        evidence=debate_evidence(state), lang=language_instruction(), id_rule=ID_RULE
    )
    return swing_messages(market_of_state(state), body)


def build_skeptic_messages(state: Mapping[str, Any]) -> list[BaseMessage]:
    body = SKEPTIC_TEMPLATE.format(
        evidence=debate_evidence(state),
        advocate=opponent_argument_or_opening(
            state["swing_debate"]["advocate"], "long-setup advocate"
        ),
        lang=language_instruction(),
        id_rule=ID_RULE,
    )
    return swing_messages(market_of_state(state), body)


def _with_side(state: Mapping[str, Any], side: str, text: str) -> dict:
    """The debate with ``side`` set; the other side is kept as it is in the state."""
    debate = state["swing_debate"]
    return {"advocate": "", "skeptic": "", **(debate if isinstance(debate, Mapping) else {}),
            side: text}


def _make_debater_node(
    llm: Any, counter: SwingCallCounter, *, role: str, side: str,
    build: Callable[[Mapping[str, Any]], list[BaseMessage]],
) -> Callable[[Mapping[str, Any]], dict]:
    def debater_node(state: Mapping[str, Any]) -> dict:
        before = counter.requests
        try:
            result = invoke_plain(llm, build(state), role=role, counter=counter)
        except Exception as exc:  # a node never raises (ruling R-24): the side stays empty
            result = PlainResult("", MISS_LLM_ERROR, counter.requests - before, exc)
        if result.error is None:  # no raw header for a reply that never came (N-2)
            trace_raw(state, role, result.text)
        report_result_error(state, role, result)  # the exception behind LLM_ERROR, on stderr
        return {
            "swing_debate": _with_side(state, side, result.text),
            "swing_llm_log": [llm_log_entry(role, result.requests, result.miss_code)],
        }

    return debater_node


def make_advocate_node(
    llm: Any, counter: SwingCallCounter
) -> Callable[[Mapping[str, Any]], dict]:
    return _make_debater_node(
        llm, counter, role=C.ROLE_ADVOCATE, side="advocate", build=build_advocate_messages
    )


def make_skeptic_node(llm: Any, counter: SwingCallCounter) -> Callable[[Mapping[str, Any]], dict]:
    return _make_debater_node(
        llm, counter, role=C.ROLE_SKEPTIC, side="skeptic", build=build_skeptic_messages
    )
