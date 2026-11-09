"""P2-06: the §4.3 common prompt blocks, brief slices, analyst headers and message shape
(spec §4.1, §4.3; rulings R-30, R-33, R-47)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from tests.swing._fake_llm import TRADER_B1
from tests.swing._llm_states import full_state, quant_state, with_objs
from tests.swing._prompt_checks import as_pairs, assert_swing_prompt
from tradingagents.agents import structured
from tradingagents.agents.schemas import SentimentBand, SentimentReport, render_sentiment_report
from tradingagents.dataflows.config import run_config
from tradingagents.swing import contract as C
from tradingagents.swing.agents import prompts as P
from tradingagents.swing.quant.brief import BRACKET_TABLE_HEADER, BRACKET_TABLE_RULE

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = REPO_ROOT / "docs" / "superpowers" / "specs" / "2026-10-06-swing-pipeline-design.md"
BLOCK_NAMES = ("SWING_FRAME", "NUMBERS_RULE", "MISSING_DATA_RULE", "HORIZON_RULE", "KR_MECHANICS",
               "US_MECHANICS", "DUPLICATE_SOURCES_RULE", "ID_RULE", "STRUCTURAL_GAPS_NOTE")
KR_B1_ROW = ("| B1 | S1 BREAKOUT | BUY_STOP_LIMIT | 72,400 | 73,000 | 70,800 (ATR_1_0, 1.00×) | "
             "71,700 | 80,300 (HORIZON_CAP) | 2.92 | 5 | — | — |")
US_B1_ROW = ("| B1 | S1 BREAKOUT | BUY_STOP_LIMIT | 121.11 | 121.77 | 119.57 (ATR_1_0, 1.00×) | "
             "120.55 | 129.14 (HORIZON_CAP) | 3.10 | 5 | — | — |")


def _spec_blocks() -> dict[str, str]:
    """The constants as the spec's §4.3 python block defines them."""
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index("### 4.3 "):text.index("### 4.4 ")]
    code = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    blocks = {}
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            blocks[node.targets[0].id] = ast.literal_eval(node.value)
    return blocks


def test_common_blocks_are_the_spec_text():
    assert P.SWING_FRAME.startswith(
        "You work on a short-term swing-trading desk, not an investment committee.")
    assert P.SWING_FRAME.endswith("do not refuse a clean candidate to look prudent.")
    assert P.NUMBERS_RULE.endswith("reason without it.")
    assert "SWING SLEEVE / OPEN SWING POSITION / DECISION FACTS block" in P.NUMBERS_RULE
    assert P.MISSING_DATA_RULE.endswith("is not a signal.")
    assert P.ID_RULE == ("Write ids, enum values and the ticker exactly as given, in English, "
                         "even when the prose is in another language.")
    assert P.NO_EXTERNAL_TOOLS is structured.NO_EXTERNAL_TOOLS


def test_common_blocks_match_the_spec_file_verbatim():
    blocks = _spec_blocks()
    assert set(BLOCK_NAMES) <= set(blocks)
    for name in BLOCK_NAMES:
        assert getattr(P, name) == blocks[name], name


def test_frame_states_every_executed_rule():
    for fact in (
        "one order, valid for the next session only",
        "a BUY_STOP_LIMIT entry (every breakout entry and a pullback's E1) is cancelled when the "
        "session opens above its limit or at or below its stop",
        "a LIMIT entry (a pullback's E2) is cancelled when the session opens at or below its stop",
        "a KR entry session locked at the upper price limit never fills",
        "from the second session an open at or below the stop or at or above the target exits "
        "at that open",
        "the close of the last session before exit_before",
        "from the fill session's close on, a close below the bracket's invalidation level "
        "exits at the next open",
        "the nightly manage run forces the invalidation exit",
    ):
        assert fact in P.SWING_FRAME, fact
    assert "at least 1R" not in P.SWING_FRAME and "executes mechanically" not in P.SWING_FRAME
    assert ("net shares bought (negative when sold) over 1, 5 and 20 sessions as a ratio of "
            "ADV20 shares") in P.KR_MECHANICS
    assert "signed share counts" not in P.KR_MECHANICS
    assert "when the brief has one (a historical run has none)" in P.KR_MECHANICS
    assert ("the Pre-Gate has already refused a halted stock and one under a warning, risk, "
            "short-term-overheating or other active or long-term exchange designation, so none "
            "of those reaches you") in P.KR_MECHANICS
    assert ("a caution designation or a designation notice can remain, and code forces the "
            "reduced tier for it") in P.KR_MECHANICS
    assert "single-price auctions every 30 minutes" not in P.KR_MECHANICS
    assert "change margin and tradability" not in P.KR_MECHANICS
    # design §5.7: the STRUCTURAL note lives in data_status and the Critic / CIO templates only
    assert "STRUCTURAL" not in P.MISSING_DATA_RULE and "STRUCTURAL" not in P.SWING_FRAME


def test_swing_system_by_market():
    kr, us = P.swing_system(C.MARKET_KR), P.swing_system(C.MARKET_US)
    assert P.KR_MECHANICS in kr and P.US_MECHANICS not in kr
    assert P.US_MECHANICS in us and P.KR_MECHANICS not in us
    for text, mechanics in ((kr, P.KR_MECHANICS), (us, P.US_MECHANICS)):
        assert text.startswith(P.SWING_FRAME)
        assert text == "\n".join([P.SWING_FRAME, P.NUMBERS_RULE, P.MISSING_DATA_RULE,
                                  P.HORIZON_RULE, mechanics])
    assert P.DUPLICATE_SOURCES_RULE not in kr and P.ID_RULE not in kr


def test_trend_returns_line():
    assert P.trend_returns_line(quant_state()) == "returns: 5d +0.00% | 20d +0.00% | 60d +4.55%"
    assert P.trend_returns_line(quant_state("ACME")) == (
        "returns: 5d +0.00% | 20d +0.00% | 60d +2.56%")
    state = quant_state()
    gone = {**state, "swing_brief": {
        **state["swing_brief"], "trend_rs": "NOT_EVALUATED: trend_rs — no confirmed stock bars."}}
    assert P.trend_returns_line(gone) == "NOT_EVALUATED: trend_rs — no confirmed stock bars."
    assert P.brief_slice(state, P.TREND_RS_RETURNS) == (
        "<quant_brief>\n### TREND_RS (RETURNS LINE ONLY)\n"
        "returns: 5d +0.00% | 20d +0.00% | 60d +4.55%\n</quant_brief>")


def test_brief_slice_renders_for_kr_and_us():
    for state in (quant_state(), quant_state("ACME")):
        for name in C.BRIEF_SECTIONS:
            expected = f"<quant_brief>\n### {name.upper()}\n{state['swing_brief'][name]}\n"
            assert P.brief_slice(state, name) == expected + "</quant_brief>", name
        two = P.brief_slice(state, "header", "regime")
        assert two.startswith("<quant_brief>\n### HEADER\nQUANT BRIEF — computed by code.")
        assert "\n\n### REGIME\n" in two
        assert two.endswith("\n</quant_brief>")
        with pytest.raises(KeyError):
            P.brief_slice(state, "bogus")
        with pytest.raises(KeyError):
            P.brief_slice(state, "header", "HEADER")


def test_state_accessors():
    kr, us = quant_state(), quant_state("ACME")
    assert (P.market_of_state(kr), P.signal_date_of(kr), P.menu_ids(kr)) == (
        "KR", "2026-09-17", ("B1", "B2"))
    assert (P.market_of_state(us), P.signal_date_of(us), P.menu_ids(us)) == (
        "US", "2026-09-16", ("B1", "B2", "B3"))
    assert P.menu_ids({"swing_quant": {"menu": None}}) == ()


def test_sentiment_header_regex_reads_every_rendered_band():
    for band in SentimentBand:
        for confidence in ("low", "medium", "high"):
            for score in (6.2, 10.0, 0.0):
                report = render_sentiment_report(SentimentReport(
                    overall_band=band, overall_score=score, confidence=confidence,
                    narrative="Narrative line.\nSecond line."))
                assert P.parse_sentiment_header(report) == {
                    "band": band.value, "score": f"{score:.1f}", "confidence": confidence,
                }, report
    header_only = "**Overall Sentiment:** **Mixed** (Score: 5.0/10)\n**Confidence:** Low"
    assert P.parse_sentiment_header(header_only)["band"] == "Mixed"
    for text in ("**전반적 심리:** **강세** (점수: 6/10)", "", " " + header_only,
                 "Plain sentiment prose.", "**Overall Sentiment:** **Bullish** (Score: 6.2/10)"):
        assert P.parse_sentiment_header(text) is None, text
    assert P.parse_sentiment_header(None) is None


def test_sentiment_header_accepts_only_the_rendered_score():
    """Final review M3: the header is read only in the exact form ``render_sentiment_report``
    writes for a valid ``SentimentReport`` -- a score from 0.0 to 10.0 with one decimal -- so a
    free-text reply cannot pass an out-of-range or differently written score as code-built.
    Break: accept ``\\d{1,2}(?:\\.\\d+)?`` -- 'Bullish 99/10' reaches the PM prompt."""
    def header(score: str) -> str:
        return f"**Overall Sentiment:** **Bullish** (Score: {score}/10)\n**Confidence:** High"

    for score in ("0.0", "6.2", "9.9", "10.0"):
        assert P.parse_sentiment_header(header(score))["score"] == score, score
    for score in ("99", "99.0", "10.5", "11.0", "6", "6.25", "06.2", "-1.0", "1e1",
                  "\uff16.\uff12"):
        assert P.parse_sentiment_header(header(score)) is None, score


def test_headers():
    state = full_state()
    assert P.setup_header(state) == "Setup: grade B, preferred B1"
    assert P.catalyst_header(state) == "Catalyst: supportive; flows: accumulation"
    assert P.sentiment_header(state) == "Sentiment: Mildly Bullish 6.2/10, confidence medium"
    assert P.sentiment_header(state, with_score=False) == (
        "Sentiment: Mildly Bullish, confidence medium")
    assert P.analyst_headers(state) == (
        "Setup: grade B, preferred B1 | Catalyst: supportive; flows: accumulation | "
        "Sentiment: Mildly Bullish 6.2/10, confidence medium")
    assert P.analyst_headers(quant_state()) == (
        "Setup: not parsed | Catalyst: not parsed | Sentiment: not parsed")
    no_preference = with_objs(state, setup={"overall_grade": "C", "preferred_bracket_id": None,
                                            "narrative": "n"})
    assert P.setup_header(no_preference) == "Setup: grade C, preferred none"
    historical = {**state, "swing_flags": C.RunFlags("off", historical=True).to_state()}
    assert P.sentiment_header(historical) == "Sentiment: not available (historical run)"
    korean = {**state, "sentiment_report": "**전반적 심리:** **강세** (점수: 6.2/10)"}
    assert P.sentiment_header(korean) == "Sentiment: not parsed"
    malformed = {**state, "swing_setup_obj": {"narrative": "n"}, "swing_catalyst_obj": "x"}
    assert P.analyst_headers(malformed).startswith("Setup: not parsed | Catalyst: not parsed |")


def test_chosen_bracket_row():
    lines = P.chosen_bracket_row(quant_state(), "B1").split("\n")
    assert lines == [BRACKET_TABLE_HEADER, BRACKET_TABLE_RULE, KR_B1_ROW]
    assert P.chosen_bracket_row(quant_state("ACME"), "B1").split("\n")[2] == US_B1_ROW
    assert P.chosen_bracket_row(quant_state(), "B2").split("\n")[2].startswith("| B2 | S1 ")
    assert P.chosen_bracket_row(quant_state(), "B5") == "(bracket B5 is not in this run's table)"
    assert P.chosen_bracket_row(quant_state(), None) == (
        "(bracket None is not in this run's table)")
    assert P.chosen_bracket_row({"swing_brief": {}}, "B1") == (
        "(bracket B1 is not in this run's table)")


def test_language_instruction_is_read_at_call_time():
    assert P.language_instruction() == ""
    with run_config({"output_language": "Korean"}):
        assert P.language_instruction() == " Write your entire response in Korean."
    assert P.language_instruction() == ""


def test_swing_messages_shape():
    messages = P.swing_messages(C.MARKET_US, "the body")
    assert [type(m) for m in messages] == [SystemMessage, HumanMessage]
    assert messages[0].content == P.swing_system(C.MARKET_US)
    assert messages[1].content == "the body"


def test_debate_side_absent():
    state = full_state()
    assert P.debate_side(state, "advocate").startswith("B1 is the bracket")
    empty = {**state, "swing_debate": {"advocate": "  ", "skeptic": "s"}}
    assert P.debate_side(empty, "advocate") == "(absent)" == P.ABSENT
    assert P.debate_side(empty, "skeptic") == "s"


def test_prompt_check_accepts_both_shapes():
    body = "Evidence and instructions." + P.NO_EXTERNAL_TOOLS + " " + P.ID_RULE
    built = P.swing_messages(C.MARKET_KR, body)
    recorded = [("system", P.swing_system(C.MARKET_KR)), ("human", body)]
    assert as_pairs(built) == recorded
    assert assert_swing_prompt(built, market=C.MARKET_KR, structured=True) == body
    assert assert_swing_prompt(recorded, market=C.MARKET_KR, structured=True) == body
    with_tool = [*recorded, ("human", "Give your final answer by calling the `X` tool exactly "
                                      "once, with every required field filled in.")]
    assert assert_swing_prompt(with_tool, market=C.MARKET_KR, structured=True) == body
    with pytest.raises(AssertionError):
        assert_swing_prompt(recorded, market=C.MARKET_KR, structured=False)
    with pytest.raises(AssertionError):
        assert_swing_prompt(recorded, market=C.MARKET_US, structured=True)
    with pytest.raises(AssertionError):
        assert_swing_prompt([recorded[0], ("human", "A valuation case. " + body)],
                            market=C.MARKET_KR, structured=True)


def test_every_swing_prompt_follows_the_rules():
    """Spec §4.1 and the §9 ``test_prompts.py`` row: every swing-built body, KR and US, follows
    the message rules; the Korean pass proves each template carries ``{lang}`` before ``ID_RULE``
    (every other node-level test runs in English, where ``lang`` is "", ruling R-47)."""
    from tests.swing._llm_states import full_state
    from tests.swing._prompt_checks import assert_no_number_table_request, assert_swing_prompt
    from tradingagents.dataflows.config import run_config
    from tradingagents.swing.agents import (
        catalyst_analyst,
        debaters,
        portfolio_manager,
        risk_critic,
        setup_analyst,
        trader,
    )
    from tradingagents.swing.agents.prompts import ID_RULE, NO_EXTERNAL_TOOLS

    structured = {
        "setup": setup_analyst.build_setup_messages,
        "catalyst": catalyst_analyst.build_catalyst_messages,
        "trader": trader.build_trader_messages,
        "critic": risk_critic.build_critic_messages,
        "pm": portfolio_manager.build_pm_messages,
    }
    plain = {
        "advocate": debaters.build_advocate_messages,
        "skeptic": debaters.build_skeptic_messages,
    }
    states = {"KR": full_state(), "US": full_state("ACME")}
    for market, state in states.items():
        for build in structured.values():
            assert_swing_prompt(build(state), market=market, structured=True)
        for build in plain.values():
            assert_swing_prompt(build(state), market=market, structured=False)
    for template in (
        setup_analyst.SETUP_TEMPLATE, catalyst_analyst.CATALYST_TEMPLATE,
        debaters.DEBATE_EVIDENCE, debaters.ADVOCATE_TEMPLATE, debaters.SKEPTIC_TEMPLATE,
        trader.TRADER_TEMPLATE, risk_critic.CRITIC_TEMPLATE, portfolio_manager.PM_TEMPLATE,
        portfolio_manager.SLEEVE_TEMPLATE, portfolio_manager.LONG_TERM_NOTE,
    ):
        assert_no_number_table_request(template)
    lang = " Write your entire response in Korean."
    tails = {
        **dict.fromkeys(structured, NO_EXTERNAL_TOOLS + lang + " " + ID_RULE),
        "advocate": "at most 300 words." + lang + " " + ID_RULE,
        "skeptic": "No headings, at most 300 words." + lang + " " + ID_RULE,
    }
    with run_config({"output_language": "Korean"}):
        bodies = {
            (market, name): build(state)[1].content
            for market, state in states.items()
            for name, build in {**structured, **plain}.items()
        }
    assert len(bodies) == 14
    for (market, name), body in bodies.items():
        assert body.endswith(tails[name]), (market, name)
        assert body.count(lang) == 1, (market, name)


def test_trader_recommendation_and_structural_note():
    state = full_state()
    assert P.trader_recommendation(state) == "PROPOSE B1"
    passed = with_objs(state, trader={**TRADER_B1, "decision": "NO_TRADE",
                                      "no_trade_reason": "skeptic_stronger"})
    assert P.trader_recommendation(passed) == "NO_TRADE B1 (skeptic_stronger)"
    assert P.trader_recommendation({**state, "swing_trader_obj": None}) == "(absent)"
    leftover = with_objs(state, trader={**TRADER_B1, "no_trade_reason": "weak_setup"})
    assert P.trader_recommendation(leftover) == "PROPOSE B1"   # a reason only on NO_TRADE
    assert P.critic_recommendation(full_state()) == "acceptable; concern codes: none"
    assert P.critic_recommendation({**state, "swing_critic_obj": None}) == "(absent)"
    assert P.structural_gaps_note(state) == ""
    hist = {**state, "swing_flags": {**state["swing_flags"], "historical": True}}
    assert P.structural_gaps_note(hist) == " " + P.STRUCTURAL_GAPS_NOTE
    assert P.STRUCTURAL_GAPS_NOTE == (
        "On a historical run some sources are missing on every candidate -- the data status "
        "names them on its STRUCTURAL line: that absence is how the run is built, not a data gap "
        "of this trade, and no reason by itself to lower confidence or the tier.")
