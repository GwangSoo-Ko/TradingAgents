"""The single bracket gate and the Pre-Gate (spec §3.10, §3.11, §3.12)."""

from __future__ import annotations

import dataclasses
import functools
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from tests.swing._book_samples import EXAMPLE_BOOK, book_json
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tradingagents.swing import contract as C, schemas
from tradingagents.swing.book import parse_book
from tradingagents.swing.quant import gates as G
from tradingagents.swing.quant.brackets import build_menu, plan_bracket
from tradingagents.swing.quant.indicators import compute_indicators, confirmed_pivots, levels_at
from tradingagents.swing.quant.regime import compute_regime
from tradingagents.swing.quant.rs import relative_strength
from tradingagents.swing.quant.setups import detect_setups, structure_buffer
from tradingagents.swing.quant.ticks import (
    ceil_tick,
    floor_tick,
    krx_daily_limits,
    tick_size,
    tick_up,
    to_dec,
)
from tradingagents.swing.quant.types import (
    Bracket,
    DataFacts,
    EntryCandidate,
    GateContext,
    KrFacts,
    QuantSnapshot,
    SetupHit,
    StructureStop,
    blank_snapshot,
)

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
SIGNAL = date(2026, 9, 17)
QUANT_ONLY_FLAGS = C.RunFlags(live_level="off", quant_only=True)
EXECUTABLE_FLAGS = C.RunFlags(live_level="entry")
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"


def _book(**overrides):
    return parse_book(book_json(**overrides), required=True, now=None).book


def _menu_for(ind, idx_ind, *, market, index_symbol, day1):
    lv = levels_at(ind)
    reg = compute_regime(idx_ind, index_symbol)
    rsd = relative_strength(ind, idx_ind)
    hits, rejected = detect_setups(
        ind,
        market=market,
        rs_state=rsd["state"],
        regime_gate=reg["gate"],
        entry_kinds=C.ENTRY_KINDS,
    )
    atr = to_dec(lv["atr14"])
    ctx = GateContext(
        market=market,
        last_close=to_dec(lv["close"]),
        atr=atr,
        day1_upper=day1[0],
        day1_lower=day1[1],
        entry_kinds=C.ENTRY_KINDS,
        signal_date=date.fromisoformat(str(ind.index[-1].date())),
        menu_ids=None,
    )
    highs, _ = confirmed_pivots(ind)
    menu, audit = build_menu(
        hits,
        atr=atr,
        market=market,
        pivot_highs=[to_dec(float(ind["High"].iloc[i])) for i in highs],
        hh55=to_dec(lv["hh55"]),
        hh250=to_dec(lv["hh250"]),
        exit_before_by_ts={h.time_stop: (None, None) for h in hits},
        ctx=ctx,
        check=G.check_bracket_ctx,
    )
    return lv, reg, rsd, hits, rejected, menu, audit


@functools.lru_cache(maxsize=1)
def _kr_snapshot() -> QuantSnapshot:
    ind = compute_indicators(kr_breakout_frame())
    lv, reg, rsd, hits, rejected, menu, audit = _menu_for(
        ind,
        compute_indicators(kr_index_frame()),
        market="KR",
        index_symbol="^KS11",
        day1=(Decimal(92500), Decimal(49900)),
    )
    q = blank_snapshot(
        ticker="005930.KS",
        as_of=GOLDEN_NOW,
        signal_date=SIGNAL,
        realtime=True,
        executable=False,
        entry_kinds=C.ENTRY_KINDS,
        long_term_holding=False,
        track_record="",
    )
    kr = KrFacts(
        status_verified=True,
        halted=False,
        unsupported_instrument=False,
        after_market_price=71400,
        local_traded_at="2026-09-17T20:00:00+09:00",
        price_verified=True,
        crosscheck_pairs=5,
        crosscheck_detail="OK",
        flow=None,
        halt_notice=False,
        active_designations=(),
        warn_designation=False,
        long_term_designations=(),
        ref_price_in_window=False,
        landmine_recent=(),
        corp_action_recent=(),
        classified_filings=(),
        notices=(),
    )
    return dataclasses.replace(
        q,
        sources=dict.fromkeys(C.SOURCE_KEYS, "OK"),
        data=DataFacts(
            True, True, "^KS11", "2026-09-17", "2026-09-17", "2026-09-17", False, False, 300
        ),
        kr=kr,
        company_name="삼성전자",
        levels=lv,
        regime=reg,
        rs=rsd,
        setups=tuple(h.to_state("KR") for h in hits),
        rejected_setups=rejected,
        exit_before_by_ts={"5": {"exit_before": None, "reason": None}},
        menu=tuple(b.to_state("KR") for b in menu),
        candidates=tuple(audit),
        liquidity={
            "adv20_value": lv["adv20_value"],
            "adv20_shares": lv["adv20_shares"],
            "zero_volume_days": 0,
        },
        limits={"day1_upper": 92500, "day1_lower": 49900, "locked": False},
        surge_proxy=False,
        zero_volume_last_bar=False,
        price_floor_ok=True,
    )


@functools.lru_cache(maxsize=1)
def _us_snapshot() -> QuantSnapshot:
    ind = compute_indicators(us_breakout_frame())
    lv, reg, rsd, hits, rejected, menu, audit = _menu_for(
        ind,
        compute_indicators(us_index_frame()),
        market="US",
        index_symbol="SPY",
        day1=(None, None),
    )
    q = blank_snapshot(
        ticker="ACME",
        as_of=GOLDEN_NOW,
        signal_date=date(2026, 9, 16),
        realtime=True,
        executable=False,
        entry_kinds=C.ENTRY_KINDS,
        long_term_holding=False,
        track_record="",
    )
    sources = {k: (v if v == "OUT_OF_SCOPE" else "OK") for k, v in q.sources.items()}
    return dataclasses.replace(
        q,
        sources=sources,
        data=DataFacts(
            True, True, "SPY", "2026-09-16", "2026-09-16", "2026-09-16", False, False, 300
        ),
        instrument_quote_type="EQUITY",
        company_name="Acme Corp",
        levels=lv,
        regime=reg,
        rs=rsd,
        setups=tuple(h.to_state("US") for h in hits),
        rejected_setups=rejected,
        menu=tuple(b.to_state("US") for b in menu),
        candidates=tuple(audit),
        liquidity={
            "adv20_value": lv["adv20_value"],
            "adv20_shares": lv["adv20_shares"],
            "zero_volume_days": 0,
        },
        limits={"day1_upper": None, "day1_lower": None, "locked": False},
        surge_proxy=False,
        zero_volume_last_bar=False,
        price_floor_ok=True,
    )


def _edit(q: QuantSnapshot, *, data=None, kr=None, sources=None, **top) -> QuantSnapshot:
    if data:
        q = dataclasses.replace(q, data=dataclasses.replace(q.data, **data))
    if kr:
        q = dataclasses.replace(q, kr=dataclasses.replace(q.kr, **kr))
    if sources:
        q = dataclasses.replace(q, sources={**q.sources, **sources})
    return dataclasses.replace(q, **top) if top else q


def _kr_ctx(**changes) -> GateContext:
    ctx = GateContext(
        market="KR",
        last_close=Decimal(71200),
        atr=Decimal(2200),
        day1_upper=Decimal(92500),
        day1_lower=Decimal(49900),
        entry_kinds=C.ENTRY_KINDS,
        signal_date=SIGNAL,
        menu_ids=frozenset({"B1", "B2"}),
    )
    return dataclasses.replace(ctx, **changes)


def _kr_b1() -> Bracket:
    return Bracket.from_state(_kr_snapshot().menu[0])


def test_kr_breakout_menu_with_real_gate():
    q = _kr_snapshot()
    assert [(b["bracket_id"], b["stop_basis"], b["stop"]) for b in q.menu] == [
        ("B1", "ATR_1_0", 70800),
        ("B2", "ATR_1_5", 69700),
    ]
    structure = [c for c in q.candidates if c["stop_basis"] == "STRUCTURE"]
    assert [c["codes"] for c in structure] == [["RG_RR"]]
    assert [c["codes"] for c in q.candidates if c["stop_basis"] != "STRUCTURE"] == [[], []]


def test_gate_context_reads_the_snapshot():
    ctx = G.gate_context(_kr_snapshot())
    assert ctx == _kr_ctx()
    assert G.gate_context(_kr_snapshot(), with_menu_ids=False).menu_ids is None
    assert G.check_bracket(_kr_b1(), _kr_snapshot()).passed is True
    with pytest.raises(ValueError):
        G.gate_context(_edit(_kr_snapshot(), levels=None))


def test_menu_brackets_pass_with_menu_ids():
    for state in _kr_snapshot().menu:
        result = G.check_bracket_ctx(Bracket.from_state(state), _kr_ctx())
        assert result.passed and result.codes == () and result.degraded is False


@pytest.mark.parametrize(
    ("change", "ctx_change", "code"),
    [
        ({"bracket_id": "B9"}, {}, "RG_UNKNOWN_ID"),
        ({"limit": Decimal(73050)}, {}, "RG_TICK"),
        ({"stop": Decimal(72500)}, {}, "RG_ORDER"),
        ({"stop": Decimal(72000)}, {}, "RG_STOP_ATR"),
        ({"stop": Decimal(72800)}, {"atr": Decimal(150)}, "RG_STOP_TICKS"),
        ({"stop": Decimal(60000)}, {"atr": Decimal(5000)}, "RG_STOP_PCT"),
        ({"trigger": Decimal(76000)}, {}, "RG_TRIGGER_FAR"),
        ({"target": Decimal(77000)}, {}, "RG_RR"),
        ({"target": Decimal(80400)}, {}, "RG_HORIZON"),
        ({"target": Decimal(92600)}, {}, "RG_LIMIT"),
        ({"exit_before": date(2026, 9, 21), "exit_before_reason": "EARNINGS"}, {}, "RG_EVENT"),
        ({"time_stop": 6}, {}, "RG_TIME_STOP"),
        ({}, {"entry_kinds": ("LIMIT",)}, "RG_ENTRY_KIND"),
    ],
)
def test_each_rg_code(change, ctx_change, code):
    result = G.check_bracket_ctx(dataclasses.replace(_kr_b1(), **change), _kr_ctx(**ctx_change))
    assert result.passed is False
    assert code in result.codes
    assert result.degraded is True
    assert list(result.codes) == [c for c in C.RG_CODES if c in result.codes]


def test_malformed_bracket_never_raises():
    b = dataclasses.replace(_kr_b1(), stop=Decimal(73219), time_stop=0)  # limit − stop + c == 0
    result = G.check_bracket_ctx(b, _kr_ctx(atr=Decimal(0)))
    assert {"RG_ORDER", "RG_STOP_ATR", "RG_RR", "RG_HORIZON", "RG_TIME_STOP"} <= set(result.codes)


def test_limit_entry_order_and_trigger_rules():
    b = dataclasses.replace(
        _kr_b1(),
        entry_kind="LIMIT",
        trigger=None,
        limit=Decimal(70000),
        stop=Decimal(67800),
        target=Decimal(77300),
    )
    assert "RG_ORDER" not in G.check_bracket_ctx(b, _kr_ctx()).codes
    far = dataclasses.replace(b, limit=Decimal(67500), stop=Decimal(65300), target=Decimal(74800))
    assert (
        "RG_TRIGGER_FAR" in G.check_bracket_ctx(far, _kr_ctx()).codes
    )  # (71,200 − 67,500)/2,200 = 1.68
    with_trigger = dataclasses.replace(b, trigger=Decimal(69900))
    assert "RG_ORDER" in G.check_bracket_ctx(with_trigger, _kr_ctx()).codes


def test_rg_limit_needs_day1_limits_for_kr_only():
    assert (
        "RG_LIMIT" in G.check_bracket_ctx(_kr_b1(), _kr_ctx(day1_upper=None, day1_lower=None)).codes
    )
    us_b1 = Bracket.from_state(_us_snapshot().menu[0])
    assert G.check_bracket(us_b1, _us_snapshot()).passed is True


def test_pregate_kr_breakout_passes():
    result = G.pregate(_kr_snapshot(), _book(), QUANT_ONLY_FLAGS)
    assert result.passed is True
    assert result.codes == ()
    assert result.warnings == ()
    assert result.flags == {
        "regime_restricted": False,
        "long_term_holding": False,
        "earnings_unknown": False,
        "warn_designation": False,
    }
    assert result.degraded is False
    assert set(result.flags) == set(G.TIER_FLAG_KEYS)


def test_pregate_us_breakout_passes():
    result = G.pregate(_us_snapshot(), _book(), QUANT_ONLY_FLAGS)
    assert (result.passed, result.codes, result.warnings) == (True, (), ())


_POSITION = EXAMPLE_BOOK["positions"][0]
_WORKING = {
    "entry_plan_id": "sw1-0123456789abcdef",
    "ticker": "005930.KS",
    "expires_at": "2026-09-18T15:30:00+09:00",
}

PREGATE_CASES = [
    ("DATA_UNAVAILABLE", "KR", {"data": {"stock_ok": False}}, {}, QUANT_ONLY_FLAGS),
    ("DATA_STALE", "KR", {"data": {"stale": True}}, {}, QUANT_ONLY_FLAGS),
    ("BAR_NAN", "KR", {"data": {"bar_nan": True}}, {}, QUANT_ONLY_FLAGS),
    ("DATA_INSUFFICIENT", "KR", {"data": {"history_sessions": 259}}, {}, QUANT_ONLY_FLAGS),
    ("PRICE_UNVERIFIED", "KR", {"kr": {"price_verified": False}}, {}, QUANT_ONLY_FLAGS),
    ("KR_STATUS_UNVERIFIED", "KR", {"kr": {"status_verified": False}}, {}, QUANT_ONLY_FLAGS),
    ("NOTICES_UNVERIFIED", "KR", {"sources": {"kr_notices": "PARTIAL"}}, {}, QUANT_ONLY_FLAGS),
    ("DISCLOSURES_UNVERIFIED", "KR", {"sources": {"dart": "UNAVAILABLE"}}, {}, QUANT_ONLY_FLAGS),
    ("INSTRUMENT_UNVERIFIED", "US", {"instrument_quote_type": None}, {}, QUANT_ONLY_FLAGS),
    ("QUANT_ERROR", "KR", {"quant_error": "X"}, {}, QUANT_ONLY_FLAGS),
    (
        "UNSUPPORTED_INSTRUMENT",
        "KR",
        {"kr": {"unsupported_instrument": True}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    ("UNSUPPORTED_INSTRUMENT", "US", {"instrument_quote_type": "ETF"}, {}, QUANT_ONLY_FLAGS),
    ("TRADING_HALTED", "KR", {"kr": {"halted": True}}, {}, QUANT_ONLY_FLAGS),
    ("TRADING_HALTED", "KR", {"zero_volume_last_bar": True}, {}, QUANT_ONLY_FLAGS),
    (
        "ALERT_DESIGNATED",
        "KR",
        {"kr": {"active_designations": ("투자경고",)}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    (
        "ALERT_DESIGNATED",
        "KR",
        {"kr": {"long_term_designations": ("관리종목",)}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    ("ALERT_DESIGNATED", "US", {"surge_proxy": True}, {}, QUANT_ONLY_FLAGS),
    (
        "LANDMINE_DISCLOSURE",
        "KR",
        {"kr": {"landmine_recent": ("주요사항보고서(유상증자결정)",)}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    (
        "CORP_ACTION_PENDING",
        "KR",
        {"kr": {"corp_action_recent": ("주요사항보고서(무상증자결정)",)}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    ("REF_PRICE_EVENT", "KR", {"kr": {"ref_price_in_window": True}}, {}, QUANT_ONLY_FLAGS),
    (
        "LIMIT_LOCKED",
        "KR",
        {"limits": {"day1_upper": 92500, "day1_lower": 49900, "locked": True}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    (
        "ILLIQUID",
        "KR",
        {"liquidity": {"adv20_value": 2.9e9, "adv20_shares": 40000.0, "zero_volume_days": 0}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    (
        "ILLIQUID",
        "US",
        {"liquidity": {"adv20_value": 3e8, "adv20_shares": 2.5e6, "zero_volume_days": 1}},
        {},
        QUANT_ONLY_FLAGS,
    ),
    ("PRICE_FLOOR", "KR", {"price_floor_ok": False}, {}, QUANT_ONLY_FLAGS),
    ("REGIME_OFF", "KR", {"regime": {"gate": "CLOSED"}}, {}, QUANT_ONLY_FLAGS),
    ("EVENT_TOO_CLOSE", "KR", {"event_too_close": True}, {}, QUANT_ONLY_FLAGS),
    ("NO_SETUP", "KR", {"setups": (), "menu": None}, {}, QUANT_ONLY_FLAGS),
    ("NO_VALID_BRACKET", "KR", {"menu": ()}, {}, QUANT_ONLY_FLAGS),
    (
        "ALREADY_IN_SWING",
        "KR",
        {},
        {"positions": [{**_POSITION, "ticker": "005930.KS"}]},
        QUANT_ONLY_FLAGS,
    ),
    ("ENTRY_PENDING", "KR", {}, {"working_entries": [_WORKING]}, QUANT_ONLY_FLAGS),
    (
        "SLEEVE_FULL",
        "KR",
        {},
        {"sleeve": {**EXAMPLE_BOOK["sleeve"], "max_positions": 1}},
        QUANT_ONLY_FLAGS,
    ),
    (
        "HEAT_FULL",
        "KR",
        {},
        {"sleeve": {**EXAMPLE_BOOK["sleeve"], "open_risk_bps": 260}},
        QUANT_ONLY_FLAGS,
    ),
    (
        "SUB_LEDGER_REQUIRED",
        "KR",
        {},
        {"sleeve": {**EXAMPLE_BOOK["sleeve"], "sub_ledger_enforced": False}},
        EXECUTABLE_FLAGS,
    ),
    (
        "EXECUTION_UNSUPPORTED",
        "KR",
        {},
        {"capabilities": {**EXAMPLE_BOOK["capabilities"], "intraday_stop": False}},
        EXECUTABLE_FLAGS,
    ),
]


@pytest.mark.parametrize(
    ("code", "market", "edits", "book_overrides", "flags"),
    PREGATE_CASES,
    ids=[f"{c[0]}-{i}" for i, c in enumerate(PREGATE_CASES)],
)
def test_each_pregate_code(code, market, edits, book_overrides, flags):
    base = _kr_snapshot() if market == "KR" else _us_snapshot()
    edits = dict(edits)
    if "regime" in edits:
        edits["regime"] = {**base.regime, **edits["regime"]}
    q = _edit(base, **edits)
    result = G.pregate(q, _book(**book_overrides), flags)
    assert result.passed is False
    assert code in result.codes
    assert list(result.codes) == [c for c in C.REASON_CODES if c in result.codes]


def test_every_pregate_code_is_covered():
    assert {case[0] for case in PREGATE_CASES} == set(C.PREGATE_CODES)


def test_halt_keyword_alone_is_a_halt_not_an_alert():
    q = _edit(_kr_snapshot(), kr={"active_designations": ("매매거래정지",), "halt_notice": True})
    codes = G.pregate(q, _book(), QUANT_ONLY_FLAGS).codes
    assert "TRADING_HALTED" in codes
    assert "ALERT_DESIGNATED" not in codes


def test_data_codes_are_degraded():
    stale = G.pregate(_edit(_kr_snapshot(), data={"stale": True}), _book(), QUANT_ONLY_FLAGS)
    assert stale.degraded is True
    no_setup = G.pregate(_edit(_kr_snapshot(), setups=(), menu=None), _book(), QUANT_ONLY_FLAGS)
    assert no_setup.codes == ("NO_SETUP",)
    assert no_setup.degraded is False


def test_rules_needing_valid_data_are_skipped():
    q = _edit(
        _kr_snapshot(),
        data={"stock_ok": False},
        setups=None,
        menu=None,
        liquidity=None,
        price_floor_ok=None,
    )
    assert G.pregate(q, _book(), QUANT_ONLY_FLAGS).codes == ("DATA_UNAVAILABLE",)
    stale = _edit(_kr_snapshot(), data={"stale": True}, setups=None, menu=None)
    assert G.pregate(stale, _book(), QUANT_ONLY_FLAGS).codes == ("DATA_STALE",)


def test_non_executable_capabilities_warn_once():
    book = _book(
        sleeve={**EXAMPLE_BOOK["sleeve"], "sub_ledger_enforced": False},
        capabilities={**EXAMPLE_BOOK["capabilities"], "intraday_stop": False},
    )
    shadow = G.pregate(_kr_snapshot(), book, QUANT_ONLY_FLAGS)
    assert shadow.codes == ()
    assert shadow.warnings == ("CAPABILITY_NOT_DECLARED",)
    live = G.pregate(_kr_snapshot(), book, EXECUTABLE_FLAGS)
    assert live.codes == ("SUB_LEDGER_REQUIRED", "EXECUTION_UNSUPPORTED")
    assert live.warnings == ()
    us_live = G.pregate(_us_snapshot(), book, EXECUTABLE_FLAGS)  # US is shadow-only (live_markets)
    assert us_live.codes == ()
    assert us_live.warnings == ("CAPABILITY_NOT_DECLARED",)


def test_no_book_skips_sleeve_rules():
    q = _edit(_kr_snapshot(), warnings=("EARNINGS_DATE_UNKNOWN",), earnings_unknown=True)
    result = G.pregate(q, None, EXECUTABLE_FLAGS)
    assert result.codes == ()
    assert result.warnings == ("EARNINGS_DATE_UNKNOWN",)
    assert result.flags["earnings_unknown"] is True


def test_pregate_flags_feed_quant_tier():
    q = _edit(
        _kr_snapshot(),
        regime={**_kr_snapshot().regime, "gate": "RESTRICTED"},
        long_term_holding=True,
        kr={"warn_designation": True},
    )
    flags = G.pregate(q, _book(), QUANT_ONLY_FLAGS).flags
    assert flags == {
        "regime_restricted": True,
        "long_term_holding": True,
        "earnings_unknown": False,
        "warn_designation": True,
    }
    assert G.quant_tier(flags) == (
        "reduced",
        ("TIER_REDUCED_REGIME", "TIER_REDUCED_LONG_TERM", "TIER_REDUCED_WARN_DESIGNATION"),
    )


def test_quant_tier():
    assert G.quant_tier(dict.fromkeys(G.TIER_FLAG_KEYS, False)) == ("standard", ())
    flags = {
        "regime_restricted": True,
        "long_term_holding": False,
        "earnings_unknown": False,
        "warn_designation": True,
    }
    assert G.quant_tier(flags) == (
        "reduced",
        ("TIER_REDUCED_REGIME", "TIER_REDUCED_WARN_DESIGNATION"),
    )
    assert G.quant_tier({"earnings_unknown": True}) == (
        "reduced",
        ("TIER_REDUCED_EARNINGS_UNKNOWN",),
    )


def _random_setup(rng: np.random.Generator, market: str, close: Decimal, atr: Decimal) -> SetupHit:
    def at(x: float) -> Decimal:
        return to_dec(float(x))

    if rng.random() < 0.5:
        hh20 = ceil_tick(close + at(rng.uniform(0.0, 1.0)) * atr, market)
        trigger = tick_up(hh20, market)
        entries = (
            EntryCandidate(
                "E1",
                "BUY_STOP_LIMIT",
                trigger,
                max(trigger, floor_tick(trigger + Decimal("0.3") * atr, market)),
            ),
        )
        ll10 = floor_tick(close - at(rng.uniform(0.3, 3.0)) * atr, market)
        stops = (
            StructureStop(
                "LL10", ll10, floor_tick(ll10 - structure_buffer(atr, ll10, market), market)
            ),
        )
        return SetupHit(
            "S1",
            "BREAKOUT",
            5,
            entries,
            stops,
            floor_tick(hh20 - Decimal("0.25") * atr, market),
            int(rng.integers(0, 101)),
            {},
        )
    high = ceil_tick(close + at(rng.uniform(0.1, 1.0)) * atr, market)
    trigger = tick_up(high, market)
    entries = [
        EntryCandidate(
            "E1",
            "BUY_STOP_LIMIT",
            trigger,
            max(trigger, floor_tick(trigger + Decimal("0.3") * atr, market)),
        )
    ]
    if rng.random() < 0.6:
        entries.append(
            EntryCandidate(
                "E2", "LIMIT", None, floor_tick(close - at(rng.uniform(0.2, 1.4)) * atr, market)
            )
        )
    low = floor_tick(close - at(rng.uniform(0.2, 2.0)) * atr, market)
    stops = (
        StructureStop(
            "PULLBACK_LOW", low, floor_tick(low - structure_buffer(atr, low, market), market)
        ),
    )
    return SetupHit(
        "S1",
        "PULLBACK",
        7,
        tuple(entries),
        stops,
        floor_tick(close - at(rng.uniform(0.5, 3.0)) * atr, market),
        int(rng.integers(0, 101)),
        {},
    )


def test_menu_brackets_always_pass_and_materialize():
    rng = np.random.default_rng(20260917)
    checked = 0
    for i in range(200):
        market = "KR" if i % 2 == 0 else "US"
        ticker = "005930.KS" if market == "KR" else "ACME"
        if market == "KR":
            close = floor_tick(to_dec(float(rng.uniform(2_000, 400_000))), market)
        else:
            close = floor_tick(to_dec(float(rng.uniform(5, 500))), market)
        atr = to_dec(float(close) * float(rng.uniform(0.005, 0.05)))
        setup = _random_setup(rng, market, close, atr)
        highs = [
            ceil_tick(close + to_dec(float(rng.uniform(-1.0, 12.0))) * atr, market)
            for _ in range(3)
        ]
        hh55 = max(highs)
        hh250 = ceil_tick(hh55 + to_dec(float(rng.uniform(0.0, 4.0))) * atr, market)
        lower, upper = krx_daily_limits(close) if market == "KR" else (None, None)
        signal = SIGNAL - timedelta(days=int(rng.integers(0, 3)))
        exit_before = (
            None if rng.random() < 0.6 else signal + timedelta(days=int(rng.integers(1, 15)))
        )
        kinds = (C.ENTRY_KINDS, ("BUY_STOP_LIMIT",), ("LIMIT",))[int(rng.integers(0, 3))]
        ctx = GateContext(
            market=market,
            last_close=close,
            atr=atr,
            day1_upper=upper,
            day1_lower=lower,
            entry_kinds=kinds,
            signal_date=signal,
            menu_ids=None,
        )
        menu, _audit = build_menu(
            [setup],
            atr=atr,
            market=market,
            pivot_highs=highs,
            hh55=hh55,
            hh250=hh250,
            exit_before_by_ts={
                setup.time_stop: (exit_before, None if exit_before is None else "EARNINGS")
            },
            ctx=ctx,
            check=G.check_bracket_ctx,
        )
        ids = frozenset(b.bracket_id for b in menu)
        envelope = schemas.entry_envelope(
            run_id=RUN_ID,
            ticker=ticker,
            trade_date=SIGNAL,
            signal_date=signal,
            generated_at=GOLDEN_NOW,
            long_term_holding=False,
            sources=dict.fromkeys(C.SOURCE_KEYS, "OK"),
        )
        market_ref = {
            "last_close": int(close) if market == "KR" else float(close),
            "atr14": float(atr),
            "adv20_shares": 580000,
            "adv20_value": 4.1e10,
            "tick_size": float(tick_size(close, market)),
            "day1_upper": None if upper is None else int(upper),
            "day1_lower": None if lower is None else int(lower),
            "after_market_price": None,
            "price_basis": "NOMINAL",
        }
        for b in menu:
            result = G.check_bracket_ctx(b, dataclasses.replace(ctx, menu_ids=ids))
            assert result.passed, (i, b, result.codes)
            plan = plan_bracket(
                b,
                market=market,
                tier=("standard", "reduced")[int(rng.integers(0, 2))],
                exit_at_close=(None, True, False)[int(rng.integers(0, 3))],
                gap_p99_adverse=float(rng.uniform(0.0, 0.2)),
            )
            schemas.build_entry_plan(
                envelope,
                action="NO_TRADE",
                decided_by="QUANT_ONLY",
                reason_codes=["QUANT_ONLY", "ENTRY_DISABLED"],
                warnings=[],
                market_ref=market_ref,
                shadow={**plan, "pm_decision": None},
                setup_score=b.setup_score,
            )
            checked += 1
    assert checked >= 100  # the property is exercised, not vacuous
