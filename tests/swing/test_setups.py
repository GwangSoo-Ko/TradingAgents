"""Setup detectors (spec §3.7)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from tests.swing._synthetic import (
    frame_from_columns,
    kr_breakout_frame,
    kr_pullback_frame,
    us_breakout_frame,
    weekdays_ending,
)
from tradingagents.swing import contract as C
from tradingagents.swing.quant import setups as S
from tradingagents.swing.quant.indicators import compute_indicators
from tradingagents.swing.quant.ticks import floor_tick
from tradingagents.swing.quant.types import EntryCandidate, StructureStop

BOTH_KINDS = ("BUY_STOP_LIMIT", "LIMIT")


def _ind(frame: pd.DataFrame) -> pd.DataFrame:
    return compute_indicators(frame)


def _e2_pullback_frame() -> pd.DataFrame:
    """Zig-zag uptrend (+1,200 / −900 from row 100), a two-session thrust (+2,000 ×2) to the
    60-session high, then −700 and −1,100. Doji bars (O = C, H/L = C ± 1,100), pullback volume
    400,000. The close (71,600) stays more than 0.2 ATR above max(EMA10, SMA20), so E2 exists."""
    dates = weekdays_ending(date(2026, 9, 17), 300)
    closes, c = [], 40_000
    tail = (2_000, 2_000, -700, -1_100)
    for i in range(300):
        if 100 <= i < 296:
            c += 1_200 if (i - 100) % 2 == 0 else -900
        elif i >= 296:
            c += tail[i - 296]
        closes.append(c)
    volumes = [580_000 if i < 296 else 400_000 for i in range(300)]
    return frame_from_columns(
        dates, closes, [x + 1_100 for x in closes], [x - 1_100 for x in closes], closes, volumes
    )


def test_structure_buffer():
    assert S.structure_buffer(Decimal(2200), Decimal(70100), "KR") == Decimal("440.00")
    assert S.structure_buffer(Decimal(500), Decimal(70100), "KR") == Decimal(200)  # 2 ticks of 100
    assert S.structure_buffer(Decimal("0.05"), Decimal("118.90"), "US") == Decimal("0.02")


def test_kr_breakout_detected():
    hits, rejected = S.detect_setups(
        _ind(kr_breakout_frame()),
        market="KR",
        rs_state="NEUTRAL",
        regime_gate="OPEN",
        entry_kinds=BOTH_KINDS,
    )
    assert len(hits) == 1
    hit = hits[0]
    assert (hit.setup_id, hit.kind, hit.time_stop) == ("S1", "BREAKOUT", 5)
    assert hit.entries == (EntryCandidate("E1", "BUY_STOP_LIMIT", Decimal(72400), Decimal(73000)),)
    assert hit.structure_stops == (StructureStop("LL10", Decimal(70100), Decimal(69600)),)
    assert hit.invalidation == Decimal(71700)
    assert hit.score == 80
    assert rejected == {"PULLBACK": ("HIGH_BAR_TOO_RECENT", "DEPTH", "RSI")}
    ev = hit.evidence
    assert set(ev) == {
        "close",
        "atr14",
        "sma20",
        "sma50",
        "sma200",
        "slope",
        "near_high_atr",
        "range10_atr",
        "ext_ema10_atr",
        "frac_52w",
        "rs_state",
        "regime_gate",
        "rejection_day",
    }
    assert ev["near_high_atr"] == 0.5
    assert ev["rejection_day"] is False
    assert C.canonical_json(hit.to_state("KR"))  # JSON-native evidence


def test_kr_pullback_detected():
    hits, rejected = S.detect_setups(
        _ind(kr_pullback_frame()),
        market="KR",
        rs_state="STRONG",
        regime_gate="OPEN",
        entry_kinds=BOTH_KINDS,
    )
    assert len(hits) == 1
    hit = hits[0]
    assert (hit.setup_id, hit.kind, hit.time_stop) == ("S1", "PULLBACK", 7)
    assert hit.entries == (
        EntryCandidate("E1", "BUY_STOP_LIMIT", Decimal(72200), Decimal(72800)),
    )  # no E2
    assert hit.structure_stops == (StructureStop("PULLBACK_LOW", Decimal(69900), Decimal(69400)),)
    assert hit.invalidation == Decimal(69500)
    assert hit.score == 100
    assert rejected == {"BREAKOUT": ("NEAR_HIGH",)}
    ev = hit.evidence
    assert ev["high_bar_offset"] == 6
    assert ev["depth_atr"] == 3.5
    assert ev["support_ok"] is True
    assert ev["pullback_volume"] == 400000.0
    assert ev["adv20_shares"] == 535000.0
    assert ev["rsi14"] == pytest.approx(39.350079927890484)


def test_breakout_rejection_day():
    frame = kr_breakout_frame()
    frame.iloc[-1] = [71200.0, 72500.0, 70100.0, 71000.0, 71000.0, 580000.0]  # O H L C Adj V
    hit, reasons = S.detect_breakout(
        _ind(frame), market="KR", rs_state="NEUTRAL", regime_gate="OPEN"
    )
    assert hit is None
    assert (
        "BO_REJECTION_DAY" in reasons
    )  # H 72,500 > hh20_prev 72,300, C 71,000 < 72,300, CLV 0.375


def test_breakout_uses_most_recent_pivot_low():
    frame = kr_breakout_frame()
    frame.iloc[-11, frame.columns.get_loc("Low")] = 69800.0  # pivot low at t−10
    frame.iloc[-6, frame.columns.get_loc("Low")] = 69900.0  # pivot low at t−5
    hit, reasons = S.detect_breakout(
        _ind(frame), market="KR", rs_state="NEUTRAL", regime_gate="OPEN"
    )
    assert reasons == []
    pivot = hit.structure_stops[0]
    assert pivot.label == "PIVOT_LOW"
    assert pivot.level == Decimal(69900)
    assert pivot.price == Decimal(69400)  # floor_tick(69,900 − max(0.2·2,220.08, 200))
    assert [s.label for s in hit.structure_stops] == ["PIVOT_LOW", "LL10"]


def test_breakout_ignores_pivot_lows_older_than_15_sessions():
    frame = kr_breakout_frame()
    frame.iloc[-17, frame.columns.get_loc("Low")] = 69800.0  # t−16: outside [t−14, t−2]
    hit, _ = S.detect_breakout(_ind(frame), market="KR", rs_state="NEUTRAL", regime_gate="OPEN")
    assert [s.label for s in hit.structure_stops] == ["LL10"]


@pytest.mark.parametrize("rows", [294, 295])
def test_pullback_high_bar_on_d_or_d_minus_1_is_not_a_setup(rows):
    # the high bar is row 293: rows=294 puts it on D, rows=295 on D−1
    hit, reasons = S.detect_pullback(
        _ind(kr_pullback_frame().iloc[:rows]),
        market="KR",
        rs_state="STRONG",
        regime_gate="OPEN",
        entry_kinds=BOTH_KINDS,
    )
    assert hit is None
    assert "HIGH_BAR_TOO_RECENT" in reasons


def test_pullback_without_a_recent_high():
    frame = kr_breakout_frame()
    frame.iloc[-21, frame.columns.get_loc("High")] = 80000.0  # the 60-session high sits at t−20
    hit, reasons = S.detect_pullback(
        _ind(frame), market="KR", rs_state="STRONG", regime_gate="OPEN", entry_kinds=BOTH_KINDS
    )
    assert hit is None
    assert "NO_RECENT_HIGH" in reasons
    assert "HIGH_BAR_TOO_RECENT" not in reasons


def test_pullback_low_range_starts_after_high_bar():
    frame = kr_pullback_frame()
    frame.iloc[293, frame.columns.get_loc("Low")] = 69000.0  # L_j below every later low
    hit, reasons = S.detect_pullback(
        _ind(frame), market="KR", rs_state="STRONG", regime_gate="OPEN", entry_kinds=BOTH_KINDS
    )
    assert reasons == []
    stop = hit.structure_stops[0]
    assert stop.level == Decimal(69900)  # min(L[j+1 .. t]); L_j = 69,000 is not used
    atr = Decimal(str(hit.evidence["atr14"]))
    assert stop.price == floor_tick(
        Decimal(69900) - S.structure_buffer(atr, Decimal(69900), "KR"), "KR"
    )


def test_restricted_requires_strong():
    ind = _ind(kr_breakout_frame())
    hit, reasons = S.detect_breakout(ind, market="KR", rs_state="NEUTRAL", regime_gate="RESTRICTED")
    assert hit is None
    assert reasons == ["RS_NOT_STRONG_RESTRICTED"]
    hit, reasons = S.detect_breakout(ind, market="KR", rs_state="STRONG", regime_gate="RESTRICTED")
    assert reasons == []
    assert hit.score == 90  # STRONG +20, no OPEN bonus
    _, weak = S.detect_breakout(ind, market="KR", rs_state="WEAK", regime_gate="OPEN")
    assert weak == ["RS_WEAK"]


def test_pullback_e2_requires_limit_kind():
    ind = _ind(_e2_pullback_frame())
    both, reasons = S.detect_pullback(
        ind, market="KR", rs_state="STRONG", regime_gate="OPEN", entry_kinds=BOTH_KINDS
    )
    assert reasons == []
    assert both.entries == (
        EntryCandidate("E1", "BUY_STOP_LIMIT", Decimal(72800), Decimal(73500)),
        EntryCandidate("E2", "LIMIT", None, Decimal(70800)),
    )
    assert both.structure_stops == (StructureStop("PULLBACK_LOW", Decimal(70500), Decimal(70000)),)
    stop_only, _ = S.detect_pullback(
        ind, market="KR", rs_state="STRONG", regime_gate="OPEN", entry_kinds=("BUY_STOP_LIMIT",)
    )
    assert [e.label for e in stop_only.entries] == ["E1"]


def test_insufficient_data_rejects_both_kinds():
    short = _ind(kr_breakout_frame().iloc[:150])  # sma200 / hh250 are NaN
    hits, rejected = S.detect_setups(
        short, market="KR", rs_state="NEUTRAL", regime_gate="OPEN", entry_kinds=BOTH_KINDS
    )
    assert hits == []
    assert rejected == {"BREAKOUT": ("INSUFFICIENT_DATA",), "PULLBACK": ("INSUFFICIENT_DATA",)}


@pytest.mark.parametrize("gate", ["OPEN", "RESTRICTED"])
def test_best_us_setup_detected_in_open_and_restricted(gate):
    hits, _ = S.detect_setups(
        _ind(us_breakout_frame()),
        market="US",
        rs_state="STRONG",
        regime_gate=gate,
        entry_kinds=BOTH_KINDS,
    )
    assert [(h.setup_id, h.kind) for h in hits] == [("S1", "BREAKOUT")]
    hit = hits[0]
    assert hit.entries == (
        EntryCandidate("E1", "BUY_STOP_LIMIT", Decimal("121.11"), Decimal("121.77")),
    )
    assert hit.structure_stops == (StructureStop("LL10", Decimal("118.90"), Decimal("118.46")),)
    assert hit.invalidation == Decimal("120.55")
    assert hit.score == (100 if gate == "OPEN" else 90)
