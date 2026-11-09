"""Realistic entry states for the swing LLM tests and the one home of the golden constants.

``quant_state`` runs the P1 quant and Pre-Gate nodes on the in-memory breakout fakes (KR
``005930.KS`` or US ``ACME``, the §5.8 example book, 2026-09-17 23:00 KST); ``with_objs`` adds
pick objects and reports written exactly in the render format of the node modules (P2-08,
P2-11 and P2-12 pin their ``render_*_report`` against these texts); ``full_state`` is the clean
ENTER path through B1. The golden plan ids are defined here and only here (ruling R-58), and
P1's ``GOLDEN_SHADOW`` / ``MARKET_REF`` are re-exported, so no test redefines them.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from tests.swing._book_samples import book_json
from tests.swing._fake_llm import (
    ADVOCATE_TEXT,
    CATALYST_OK,
    CRITIC_OK,
    PM_ENTER,
    SENTIMENT_OK,
    SETUP_B1,
    SKEPTIC_TEXT,
    TRADER_B1,
)
from tests.swing._fakes import kr_breakout_fetchers, us_breakout_fetchers
from tests.swing.test_quant_only_graph import (
    GOLDEN_SHADOW as GOLDEN_SHADOW,
    MARKET_REF as MARKET_REF,
)
from tradingagents.agents.context import build_instrument_context
from tradingagents.agents.schemas import SentimentReport, render_sentiment_report
from tradingagents.swing import contract as C
from tradingagents.swing.book import ParsedBook, book_to_state, parse_book
from tradingagents.swing.quant.builder import QuantFetchers
from tradingagents.swing.setup import make_quant_node, pregate_node
from tradingagents.swing.state import initial_state
from tradingagents.swing.store import render_track_record

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
BOOK: ParsedBook = parse_book(book_json(), required=True, now=None)
OFF_FLAGS = C.RunFlags(C.LIVE_OFF)  # the default flags of quant_state (frozen, so shareable)

# Golden plan ids (skeleton conventions table; plan_id excludes run_id, generated_at and
# code_version, so they hold for any run id). The only definition: every test imports them.
KR_ENTER_PLAN_ID = "sw1-31e56697eb88e44d"
KR_SHADOW_PLAN_ID = "sw1-8e979da84cb004ee"
KR_DEGRADED_SHADOW_PLAN_ID = "sw1-56f68e6cf2c17d34"
US_SHADOW_PLAN_ID = "sw1-d12d3265e509989c"
US_DEGRADED_SHADOW_PLAN_ID = "sw1-7236692826bfbde1"
KR_SETUP_NONE_PLAN_ID = "sw1-cf62962ef7e46d46"
KR_PM_MISS_PLAN_ID = "sw1-8ab3961385cc81f4"
KR_CRITIC_REJECT_PLAN_ID = "sw1-dc8299e41dd000c6"

SENTIMENT_TEXT = render_sentiment_report(SentimentReport(**SENTIMENT_OK))

# role -> the state keys with_objs fills for it, in C.ROLE_* order
_ROLE_ORDER = (C.ROLE_SETUP, C.ROLE_CATALYST, C.ROLE_SENTIMENT, C.ROLE_ADVOCATE, C.ROLE_SKEPTIC,
               C.ROLE_TRADER, C.ROLE_CRITIC, C.ROLE_PM)


def quant_state(
    ticker: str = "005930.KS",
    *,
    flags: C.RunFlags = OFF_FLAGS,
    as_of: datetime = GOLDEN_NOW,
    trade_date: str = "2026-09-17",
    book: ParsedBook | None = BOOK,
    fetchers: QuantFetchers | None = None,
) -> dict:
    """``initial_state`` with the Swing Quant and Swing Pre-Gate updates applied."""
    state = initial_state(
        ticker=ticker,
        trade_date=trade_date,
        mode=C.MODE_ENTRY,
        run_id=RUN_ID,
        as_of=as_of,
        flags=flags,
        book=book_to_state(book.book) if book else None,
        position=None,
        manage_since=None,
        track_record=render_track_record([], {}, as_of=as_of, ticker=ticker),
        instrument_context=build_instrument_context(ticker),
    )
    if fetchers is None:
        kr = C.market_of(ticker) == C.MARKET_KR
        fetchers = kr_breakout_fetchers() if kr else us_breakout_fetchers()
    state.update(make_quant_node(fetchers)(state))
    state.update(pregate_node(state))
    return state


def _setup_report(obj: Mapping[str, Any]) -> str:
    return (f"**Setup grade**: {obj['overall_grade']}\n"
            f"**Preferred bracket**: {obj.get('preferred_bracket_id') or 'none'}\n\n"
            f"{obj['narrative']}")


def _catalyst_report(obj: Mapping[str, Any]) -> str:
    return (f"**Catalyst bias**: {obj['catalyst_bias']}\n**Flow bias**: {obj['flow_bias']}\n\n"
            f"{obj['narrative']}")


def _trader_report(obj: Mapping[str, Any]) -> str:
    return (f"**Decision**: {obj['decision']}\n**Bracket**: {obj.get('bracket_id') or 'none'}\n"
            f"**No-trade reason**: {obj.get('no_trade_reason') or 'n/a'}\n\n{obj['rationale']}")


def _critic_report(obj: Mapping[str, Any]) -> str:
    codes = ", ".join(obj.get("concern_codes") or []) or "none"
    return f"**Verdict**: {obj['verdict']}\n**Concerns**: {codes}\n\n{obj['critique']}"


def _pm_report(obj: Mapping[str, Any]) -> str:
    return (f"**Decision**: {obj['decision']}\n**Risk tier**: {obj['risk_tier']}\n"
            f"**No-trade reason**: {obj.get('no_trade_reason') or 'n/a'}\n\n{obj['thesis']}")


_PICKS = {
    "setup": (C.ROLE_SETUP, "swing_setup_obj", "swing_setup_report", _setup_report),
    "catalyst": (C.ROLE_CATALYST, "swing_catalyst_obj", "swing_catalyst_report",
                 _catalyst_report),
    "trader": (C.ROLE_TRADER, "swing_trader_obj", "swing_trader_report", _trader_report),
    "critic": (C.ROLE_CRITIC, "swing_critic_obj", "swing_critic_report", _critic_report),
    "pm": (C.ROLE_PM, "swing_pm_obj", "swing_pm_report", _pm_report),
}
_PARTS = frozenset({*_PICKS, "sentiment_report", "debate", "gate", "log"})


def with_objs(state: Mapping[str, Any], **parts: Any) -> dict:
    """A copy of ``state`` with the given node outputs filled in.

    ``setup``/``catalyst``/``trader``/``critic``/``pm`` take a pick dict (stored as the
    ``*_obj``, its ``*_report`` in the render format) or ``None`` (obj ``None``, report ``""``);
    ``sentiment_report`` a string; ``debate`` ``{"advocate", "skeptic"}``. ``gate`` defaults to
    ``{"passed": True, "codes": [], "bracket_id": <trader bracket>}`` when a trader dict is
    given; ``log`` defaults to one ``{"role", "requests": 1, "miss_code": None}`` entry per role
    given a value (``C.ROLE_*`` order).
    """
    unknown = sorted(set(parts) - _PARTS)
    if unknown:
        raise TypeError(f"with_objs got unknown parts: {unknown}")
    out = copy.deepcopy(dict(state))
    present: set[str] = set()
    for name, (role, obj_key, report_key, render) in _PICKS.items():
        if name not in parts:
            continue
        obj = parts[name]
        out[obj_key] = None if obj is None else copy.deepcopy(dict(obj))
        out[report_key] = "" if obj is None else render(obj)
        if obj is not None:
            present.add(role)
    if "sentiment_report" in parts:
        out["sentiment_report"] = parts["sentiment_report"]
        present.add(C.ROLE_SENTIMENT)
    if "debate" in parts:
        debate = parts["debate"]
        out["swing_debate"] = {"advocate": debate.get("advocate", ""),
                               "skeptic": debate.get("skeptic", "")}
        present |= {C.ROLE_ADVOCATE, C.ROLE_SKEPTIC}
    if "gate" in parts:
        out["swing_gate"] = copy.deepcopy(dict(parts["gate"]))
    elif isinstance(parts.get("trader"), Mapping):
        out["swing_gate"] = {"passed": True, "codes": [],
                             "bracket_id": parts["trader"].get("bracket_id")}
    if "log" in parts:
        out["swing_llm_log"] = copy.deepcopy(list(parts["log"]))
    else:
        out["swing_llm_log"] = [{"role": role, "requests": 1, "miss_code": None}
                                for role in _ROLE_ORDER if role in present]
    return out


def full_state(ticker: str = "005930.KS", **kwargs: Any) -> dict:
    """``quant_state`` with every standard object of ``_fake_llm`` (the clean ENTER via B1)."""
    return with_objs(
        quant_state(ticker, **kwargs),
        setup=SETUP_B1,
        catalyst=CATALYST_OK,
        sentiment_report=SENTIMENT_TEXT,
        debate={"advocate": ADVOCATE_TEXT, "skeptic": SKEPTIC_TEXT},
        trader=TRADER_B1,
        critic=CRITIC_OK,
        pm=PM_ENTER,
    )


# P3 plan ids: each is appended by the task that first pins it (lines 51-60 above never change)
KR_SENTIMENT_DOUBLE_CALL_PLAN_ID = "sw1-eac32222c99970f8"
KR_MANAGE_HOLD_PLAN_ID = "sw1-8a3fba2a390a92bd"
KR_MANAGE_STOP_EXIT_PLAN_ID = "sw1-0503aeb3f47bc8c3"
KR_MANAGE_TIME_STOP_EXIT_PLAN_ID = "sw1-3ad141ca1d69aac4"
KR_MANAGE_HALT_EXIT_PLAN_ID = "sw1-23e24c02c8066af6"
KR_MANAGE_CORP_ACTION_EXIT_PLAN_ID = "sw1-a662e3aa9a1c59bd"
KR_MANAGE_LANDMINE_EXIT_PLAN_ID = "sw1-fa781bf6a157cd1d"
KR_MANAGE_DEV_HOLD_PLAN_ID = "sw1-a3344810bd993456"
KR_MANAGE_DEV_EXIT_PLAN_ID = "sw1-ee2b96a941649eed"
KR_MANAGE_ADVANCED_HOLD_PLAN_ID = "sw1-0178d1cb3832cc45"
KR_MANAGE_UNAVOIDABLE_HOLD_PLAN_ID = "sw1-73a537287f58ecac"
KR_MANAGE_DEGRADED_HOLD_PLAN_ID = "sw1-a095ccd9a66dc64d"
KR_MANAGE_MISMATCH_PLAN_ID = "sw1-774cfb799c10db39"
KR_MANAGE_STALE_PLAN_ID = "sw1-067d90aca1e0c1f5"
US_MANAGE_HOLD_PLAN_ID = "sw1-e8e9d095796bdb89"
KR_MANAGE_BAD_PLAN_PLAN_ID = "sw1-0195119668c112bc"
KR_MANAGE_NO_BARS_PLAN_ID = "sw1-4a88dba94a5feef3"
KR_MANAGE_DEV_ADVANCED_PLAN_ID = "sw1-675f54cfa91e620e"
KR_MANAGE_DEV_UNVERIFIED_PLAN_ID = "sw1-49109dc6dac56453"
KR_MANAGE_VALIDATION_FAILED_PLAN_ID = "sw1-bf127ce0df384e82"
KR_MANAGE_PARTIAL_NOTICES_EXIT_PLAN_ID = "sw1-a2a873b2b1453e7b"
KR_MANAGE_PASSED_EXIT_BEFORE_PLAN_ID = "sw1-8e52166310c0df56"
KR_MANAGE_NEXT_SESSION_EXIT_BEFORE_PLAN_ID = "sw1-a13c0a4ef4c3dc61"
KR_MANAGE_ALREADY_DECIDED_PLAN_ID = "sw1-cbce79c151aaeafc"
KR_MANAGE_NEXT_NIGHT_LANDMINE_EXIT_PLAN_ID = "sw1-b08f760df4df7bc7"
KR_MANAGE_ALREADY_DECIDED_E0_PLAN_ID = "sw1-6f3ffa323373993e"
KR_MANAGE_DEGRADED_ADVANCED_HOLD_PLAN_ID = "sw1-470c16aa67315606"
# P3-13: the N3 manage of the position opened from P3-02's degraded, reduced ENTER
KR_MANAGE_ON_DEGRADED_ENTER_PLAN_ID = "sw1-d19b3f004b3a7ebf"
# P3-13: the timeline's other nights of the night walk (N3 and 2026-09-24 are pinned above)
KR_MANAGE_N1_HOLD_PLAN_ID = "sw1-831f0225e5deef1a"  # 2026-09-18, session 1
KR_MANAGE_N2_HOLD_PLAN_ID = "sw1-e0de3aa893e13c4c"  # 2026-09-21, session 2
KR_MANAGE_N4_HOLD_PLAN_ID = "sw1-5d82bc23014a6010"  # 2026-09-23, session 4
KR_MANAGE_N6_TIME_STOP_EXIT_PLAN_ID = "sw1-54daaa4041230ccc"  # 2026-09-25, session 6
# P3-15: executable KR ENTRY proofs 1 (capability gates, declared kinds, NEXT_OPEN time exit)
KR_SUB_LEDGER_PLAN_ID = "sw1-b7c29832e14a9204"
KR_SUB_LEDGER_SHADOW_PLAN_ID = "sw1-4d9cb8b9d366ea24"
KR_EXECUTION_UNSUPPORTED_PLAN_ID = "sw1-93adbbb487c6f94f"
KR_CAPABILITIES_OFF_PLAN_ID = "sw1-dc17d19e8fb40fe9"
KR_LIMIT_ONLY_PLAN_ID = "sw1-079470259854a980"
KR_NEXT_OPEN_ENTER_PLAN_ID = "sw1-123cee11e536a17a"
# P3-16: executable KR ENTRY proofs 2 (TOO_LATE and the early ENTER, the long-term overlap)
KR_TOO_LATE_PLAN_ID = "sw1-0cf857eb1f96769d"
KR_EARLY_ENTER_PLAN_ID = "sw1-48ebcfdb2166af62"
KR_LONG_TERM_ENTER_PLAN_ID = "sw1-a564d23e321b353a"
# P3-17 (controller ruling C-9): a Naver quote older than the signal session ends ENTRY at the
# Pre-Gate (NO_TRADE [KR_STATUS_UNVERIFIED], degraded, before any model call)
KR_STALE_QUOTE_NO_TRADE_PLAN_ID = "sw1-bfe7996feaa88d7d"
# P4A-02 (P3-06, K13): a raising Naver basic on the N3 MANAGE night is a degraded HOLD
# [NO_CHANGE] with KR_STATUS_UNVERIFIED (the same id as at HEAD)
KR_MANAGE_QUOTE_DOWN_HOLD_PLAN_ID = "sw1-0c0bf3a83bad4eec"
# P4A-03 (F1, ruling R-12): a signal-day bar outside the KRX daily band of the previous close
KR_OUT_OF_BAND_NO_TRADE_PLAN_ID = "sw1-48f4f481f25ef65f"  # 2026-09-17 O=H=L=C=40,000
KR_HIGH_OUT_OF_BAND_NO_TRADE_PLAN_ID = "sw1-62ddc08eeeb71e1e"  # 2026-09-17 High=95,000 only
KR_MANAGE_BAND_REVIEW_PLAN_ID = "sw1-8dd1d18b138078a8"  # N3 close out of band, nothing else
# P4A-04 (C-3, ruling R-15): a band-only MANAGE night still runs the non-price forced rules
KR_MANAGE_BAND_HALT_EXIT_PLAN_ID = "sw1-cc768377786f0564"  # N3 정리매매 notice, complete list
KR_MANAGE_BAND_HALT_PARTIAL_EXIT_PLAN_ID = "sw1-0f5fdf358c0cc16e"  # the same, a partial list
KR_MANAGE_BAND_TIME_STOP_EXIT_PLAN_ID = "sw1-fe93782d996080da"  # N5, the time stop reached
KR_MANAGE_BAND_HALT_TIME_STOP_EXIT_PLAN_ID = "sw1-4d0c905a12aefc78"  # N5, notice + time stop
KR_MANAGE_BAND_LANDMINE_EXIT_PLAN_ID = "sw1-4c146d6402e6a7b5"  # N3, a 유상증자결정 B filing
KR_MANAGE_BAND_CORP_ACTION_EXIT_PLAN_ID = "sw1-f2c6e3862a9739f8"  # N3, a 주식분할결정 B filing
KR_MANAGE_BAND_STALE_REVIEW_PLAN_ID = "sw1-bbabbfc51e93282a"  # N3, band + DATA_STALE
KR_MANAGE_BAND_EDGE_STOP_EXIT_PLAN_ID = "sw1-fd241fec3dc32b23"  # N3 close 52,300 or 52,400
KR_MANAGE_BAND_DEV_EXIT_PLAN_ID = "sw1-15c23a2983718e4e"  # N3 notice night under --dev
# P4A-11 (spec §6.6, rulings R-38 … R-44): the quant-only backtest cells of 005930.KS and ACME
# on the fakes, keyed by the KST grid date (the plan id moves with neither the run nor its clock)
KR_BT_QUANT_PLAN_IDS = {
    # KR-E: before 2026-07-23 every cell is NO_TRADE [DATA_INSUFFICIENT] (claimed, no bracket)
    "2026-06-29": "sw1-0983596486a2dbe4",
    "2026-06-30": "sw1-27602c7dc36a8e13",
    "2026-07-01": "sw1-a8e9bbcd668c3e87",
    "2026-07-02": "sw1-bdaeb3bbb5867c5a",
    "2026-07-03": "sw1-e185bae044245321",
    "2026-07-06": "sw1-b47188f24bea4358",
    "2026-07-07": "sw1-3bca01cb42551ee2",
    "2026-07-08": "sw1-63a9542deb907a86",
    "2026-07-09": "sw1-a1be2c5e50453c74",
    "2026-07-10": "sw1-6f8c1d36fa1185d6",
    # KR-D: NO_TRADE [DATA_UNAVAILABLE] (degraded, unclaimed), then B1 BREAKOUT shadows
    "2026-08-06": "sw1-0dfc48d27d79ec36",
    "2026-08-07": "sw1-570df40231551c08",
    "2026-08-10": "sw1-2c84a15af56d534f",
    "2026-08-11": "sw1-e089c33aef1b1b28",
    "2026-08-12": "sw1-7137ac553a418e06",
    "2026-08-13": "sw1-bb059682e4b369f2",
    "2026-08-14": "sw1-e54a1b21fa8b9279",
    # KR-B (KR-A = 09-14 … 09-17): B1 BREAKOUT shadows, then NO_TRADE [NO_SETUP] (claimed)
    "2026-09-01": "sw1-d698f4a03e5ebcdd",
    "2026-09-02": "sw1-9467cdb03a66d95b",
    "2026-09-03": "sw1-a6c8bb5cc99c1104",
    "2026-09-04": "sw1-7df7288499d568f1",
    "2026-09-07": "sw1-ee56aca1d239fae0",
    "2026-09-08": "sw1-4cb09bda936a6e12",
    "2026-09-09": "sw1-5a73882946dc7268",
    "2026-09-10": "sw1-09adc26c29092712",
    "2026-09-11": "sw1-6bec94e3a618b37a",
    "2026-09-14": "sw1-2576fe7619246cb9",
    "2026-09-15": "sw1-36679f888e80577b",
    "2026-09-16": "sw1-6cc6d947d19c5db1",
    "2026-09-17": "sw1-2a31789857e05119",
    "2026-09-23": "sw1-83ca7499e21cdc8a",
    "2026-09-24": "sw1-241d887c24e2e0d8",
    "2026-09-25": "sw1-35d06759c53a8ea0",
}
# a US cell on KST date d analyses the US session before d (2026-09-14 -> 2026-09-11, ruling R-63)
US_BT_QUANT_PLAN_IDS = {
    "2026-09-14": "sw1-74de7d169b7f4162",
    "2026-09-15": "sw1-7231f2280cdef5bd",
    "2026-09-16": "sw1-933efbcfffc316e7",
    "2026-09-17": "sw1-26c24f88b513dbea",
    "2026-09-18": "sw1-b897adb1a8e34f0b",
}
# P4A-14 (spec §6.6, rulings R-39, R-45, R-51): the standard cells of an --llm backtest of
# 005930.KS on the fakes (ENTER_ROLES unless named), keyed by the KST grid date
KR_BT_STANDARD_PLAN_IDS = {  # a PM ENTER turned shadow: NO_TRADE [ENTRY_DISABLED, HISTORICAL]
    "2026-09-14": "sw1-c204287443cbfa9e",
    "2026-09-15": "sw1-9a632e35c20c9d81",
    "2026-09-16": "sw1-b3d1ec65b19cc356",
    "2026-09-17": "sw1-64a7a5800a39804b",
}
KR_BT_SETUP_LLM_ERROR_PLAN_IDS = {  # a raising Setup Analyst: REVIEW [SETUP_ANALYST_MISS]
    "2026-09-14": "sw1-3d27458dcad94fb8",
    "2026-09-15": "sw1-197efc20d77d7d2a",
    "2026-09-16": "sw1-748d9d3767a88ab7",
    "2026-09-17": "sw1-e184fa5b82791d0f",
}
KR_BT_PM_MISS_PLAN_IDS = {  # a PM answering in prose: REVIEW [PM_MISS] (NO_TOOL_CALL)
    "2026-09-17": "sw1-d093880ae3475642",
    "2026-09-18": "sw1-a06d9f6b0da86b69",
}
KR_BT_PM_PASS_PLAN_IDS = {  # a PM NO_TRADE (regime): NO_TRADE [PM_REGIME], COUNTERFACTUAL
    "2026-09-17": "sw1-618368cf8f92779d",
    "2026-09-18": "sw1-435310081a3e86df",
    "2026-09-21": "sw1-f5cee350b4944925",
}

# P4B-1: plan ids of the advisory paths (spec §12.7)
KR_NO_SETUP_SHADOW_PLAN_ID = "sw1-3b079c1991323d8f"  # no_setup -> CIO ENTER, LIVE off: shadow
KR_PM_PASS_PLAN_ID = "sw1-6bc4e775403b2dc0"  # CIO NO_TRADE [PM_REGIME], COUNTERFACTUAL B1
KR_CRITIC_REJECT_SHADOW_PLAN_ID = "sw1-e45f20e5ac1ee54d"  # critic reject -> CIO ENTER, LIVE off: shadow, [TIER_REDUCED_CRITIC]

# P4B-1: the PM report renders the memo (spec §12.7), so full_state's report is the production render
from tradingagents.swing.agents.portfolio_manager import render_pm_report  # noqa: E402


def _pm_memo_report(obj: Mapping[str, Any]) -> str:
    return render_pm_report(dict(obj), None)


_PICKS["pm"] = (C.ROLE_PM, "swing_pm_obj", "swing_pm_report", _pm_memo_report)
