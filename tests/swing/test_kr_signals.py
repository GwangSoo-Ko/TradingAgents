"""KR signals (spec §3.2 cross-check, §3.5 flows / notices / DART / microstructure)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tests.swing._synthetic import kr_breakout_frame
from tradingagents.dataflows.swing_dart import DartFiling
from tradingagents.dataflows.swing_naver import FlowRow, Notice
from tradingagents.swing.quant import kr_signals as K

KST = ZoneInfo("Asia/Seoul")
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
SIGNAL = date(2026, 9, 17)


def _notice(day: date, title: str, hour: int = 17) -> Notice:
    return Notice(
        datetime_kst=datetime(day.year, day.month, day.day, hour, 0, tzinfo=KST), title=title
    )


def _filing(no: str, day: date, name: str, rm: str = "") -> DartFiling:
    return DartFiling(rcept_no=no, rcept_dt=day, report_nm=name, rm=rm, corp_name="삼성전자")


def _flow_rows(
    frame: pd.DataFrame, n: int = 5, *, foreign: int = 12_000, institution: int = -3_000
) -> list[FlowRow]:
    """Naver trend rows for the last n sessions, built like the live payload (base = prev close)."""
    closes = frame["Close"].tolist()
    dates = [ts.date() for ts in frame.index]
    rows = []
    for k in range(len(dates) - n, len(dates)):
        rows.append(
            FlowRow(
                bizdate=dates[k],
                foreign_net=foreign,
                institution_net=institution,
                individual_net=-(foreign + institution),
                close_price=int(closes[k]),
                compare_to_prev_close=int(closes[k] - closes[k - 1]),
            )
        )
    return rows


def test_normalize_title_strips_brackets_spaces_and_both_middot_forms():
    assert (
        K.normalize_title(" [기재정정] 주요사항보고서 (유상증자결정) ")
        == "기재정정주요사항보고서유상증자결정"
    )
    # U+318D (Hangul middle dot) becomes U+119E under NFKC; both must be stripped
    assert K.normalize_title("단일판매ㆍ공급계약체결") == "단일판매공급계약체결"
    assert K.normalize_title("단일판매·공급계약체결") == "단일판매공급계약체결"
    assert K.normalize_title("（잠정）실적") == "잠정실적"  # full-width parentheses fold via NFKC


@pytest.mark.parametrize(
    ("name", "rm", "expected"),
    [
        ("연결재무제표기준영업(잠정)실적(공정공시)", "", "EARNINGS"),
        ("[기재정정]주요사항보고서(유상증자결정)", "", "LANDMINE"),
        ("단일판매ㆍ공급계약체결", "", "CATALYST"),
        ("주요사항보고서(전환사채권발행결정)", "", "LANDMINE"),
        ("주요사항보고서(회사분할결정)", "", "CORP_ACTION"),
        ("매출액또는손익구조30%(대규모법인은15%)이상변경", "", "EARNINGS"),
        ("관리종목지정해제", "", "OTHER"),
        ("주요사항보고서(유상증자결정)", "철", None),
        ("유무상증자결정", "", "LANDMINE"),
        ("주요사항보고서(무상증자결정)", "", "CORP_ACTION"),
        ("주요사항보고서(자기주식취득결정)", "유", "CATALYST"),
        ("임원ㆍ주요주주특정증권등소유상황보고서", "", "OTHER"),
    ],
)
def test_classify_dart_normalizes_parentheses_and_middots(name, rm, expected):
    assert K.classify_dart(name, rm) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("투자경고종목 지정", ("BLOCK", "투자경고")),
        ("투자경고종목 지정예고", ("WARN", "지정예고")),
        ("투자주의종목 지정", ("WARN", "투자주의")),
        ("투자주의환기종목 지정", ("BLOCK", "투자주의환기")),
        ("투자경고종목 지정해제", ("RELEASE", "투자경고")),
        ("[권리락] 2026-09-25", ("REF_PRICE", "권리락")),
        ("매매거래정지 (기업설명회)", ("BLOCK", "매매거래정지")),
        ("매매거래정지 해제", ("RELEASE", "매매거래정지")),
        ("삼성전자(주) 주주총회소집결의", ("OTHER", None)),
    ],
)
def test_classify_notice_and_release(title, expected):
    assert K.classify_notice(title) == expected


def test_notice_state_release_cancels_designation():
    window = (date(2026, 9, 18), date(2026, 9, 30))
    released = K.notice_state(
        [
            _notice(date(2026, 9, 10), "투자경고종목 지정해제"),
            _notice(date(2026, 9, 1), "투자경고종목 지정"),
        ],
        as_of=AS_OF,
        signal_date=SIGNAL,
        window=window,
    )
    assert released.active_block == ()
    assert released.halt is False
    assert [r["class"] for r in released.rows] == ["RELEASE", "BLOCK"]  # newest first

    designated = K.notice_state(
        [_notice(date(2026, 9, 1), "투자경고종목 지정")],
        as_of=AS_OF,
        signal_date=SIGNAL,
        window=window,
    )
    assert designated.active_block == ("투자경고",)

    halted = K.notice_state(
        [_notice(date(2026, 9, 17), "매매거래정지")], as_of=AS_OF, signal_date=SIGNAL, window=window
    )
    assert halted.halt is True
    assert halted.active_block == ("매매거래정지",)

    warned = K.notice_state(
        [_notice(date(2026, 9, 10), "투자주의종목 지정")],
        as_of=AS_OF,
        signal_date=SIGNAL,
        window=window,
    )
    assert warned.warn is True
    assert warned.active_block == ()

    # a notice posted after as_of is ignored
    later = K.notice_state(
        [_notice(date(2026, 9, 17), "투자경고종목 지정", hour=23)],
        as_of=datetime(2026, 9, 17, 22, 0, tzinfo=KST),
        signal_date=SIGNAL,
        window=window,
    )
    assert later.active_block == ()
    assert later.rows == ()


def test_notice_state_ref_price_window():
    window = (date(2026, 9, 18), date(2026, 9, 30))

    def ref(notices):
        return K.notice_state(
            notices, as_of=AS_OF, signal_date=SIGNAL, window=window
        ).ref_price_in_window

    assert ref([_notice(date(2026, 9, 10), "[권리락] 2026-09-25")]) is True
    assert ref([_notice(date(2026, 9, 10), "[배당락] 2026.10.15")]) is False
    assert ref([_notice(date(2026, 9, 17), "기준가 변경 안내")]) is True
    assert ref([_notice(date(2026, 9, 10), "기준가 변경 안내")]) is False
    assert (
        K.notice_state(
            [_notice(date(2026, 9, 17), "기준가 변경 안내")],
            as_of=AS_OF,
            signal_date=SIGNAL,
            window=None,
        ).ref_price_in_window
        is False
    )


def test_dart_state_windows_and_designations():
    d0 = date(2026, 9, 17)
    b = [
        _filing("1", d0 - timedelta(days=20), "주요사항보고서(유상증자결정)"),
        _filing("2", d0 - timedelta(days=40), "주요사항보고서(전환사채권발행결정)"),
        _filing("3", d0 - timedelta(days=50), "주요사항보고서(무상증자결정)"),
        _filing("4", d0 - timedelta(days=5), "주요사항보고서(감자결정)", rm="철"),
        _filing("5", d0 + timedelta(days=1), "주요사항보고서(유상증자결정)"),
    ]
    st = K.dart_state(b, [], as_of=AS_OF)
    assert st.landmine_recent == ("주요사항보고서(유상증자결정)",)
    assert st.corp_action_recent == ("주요사항보고서(무상증자결정)",)
    assert [c["date"] for c in st.classified] == ["2026-08-28", "2026-08-08", "2026-07-29"]
    assert st.classified[0] == {
        "date": "2026-08-28",
        "class": "LANDMINE",
        "title": "주요사항보고서(유상증자결정)",
    }

    released = K.dart_state(
        [],
        [
            _filing("10", date(2026, 3, 2), "관리종목지정"),
            _filing("11", date(2026, 6, 1), "관리종목지정해제"),
        ],
        as_of=AS_OF,
    )
    assert released.long_term_designations == ()
    designated = K.dart_state([], [_filing("10", date(2026, 3, 2), "관리종목지정")], as_of=AS_OF)
    assert designated.long_term_designations == ("관리종목",)
    stale = K.dart_state([], [_filing("12", date(2024, 9, 1), "투자주의환기종목지정")], as_of=AS_OF)
    assert stale.long_term_designations == ()  # older than the 730-day window


def test_dart_state_halt_from_exchange_filings():
    """§3.5/§6.6: an I-filed 매매거래정지 halts the name (no newer 해제, inside the notice window)."""
    halt = _filing("20", date(2026, 9, 16), "[기재정정]주권매매거래정지(풍문또는보도)")
    assert K.dart_state([], [halt], as_of=AS_OF).halt is True
    release = _filing("21", date(2026, 9, 17), "주권매매거래정지해제")
    assert K.dart_state([], [halt, release], as_of=AS_OF).halt is False
    old = _filing("22", date(2026, 8, 1), "주권매매거래정지(풍문또는보도)")
    assert K.dart_state([], [old], as_of=AS_OF).halt is False  # older than 30 days
    withdrawn = _filing("23", date(2026, 9, 16), "주권매매거래정지(풍문또는보도)", rm="철")
    assert K.dart_state([], [withdrawn], as_of=AS_OF).halt is False
    future = _filing("24", date(2026, 9, 18), "주권매매거래정지(풍문또는보도)")
    assert K.dart_state([], [future], as_of=AS_OF).halt is False  # after as_of: not PIT
    assert K.dart_state([halt], [], as_of=AS_OF).halt is False  # B filings never halt


def test_flow_summary_labels():
    frame = kr_breakout_frame()
    rows = _flow_rows(frame, 21, foreign=58_000, institution=29_000)
    s = K.flow_summary(rows, adv20_shares=580_000.0, signal_date=SIGNAL)
    assert s.label == "FLOW_SUPPORTIVE"
    assert s.f1 == pytest.approx(0.1)
    assert s.f5 == pytest.approx(0.5)
    assert s.f20 == pytest.approx(2.0)
    assert s.i5 == pytest.approx(0.25)
    assert s.foreign_streak == 21
    assert s.d_row_present is True
    assert set(s.to_state()) == {
        "f1",
        "f5",
        "f20",
        "i1",
        "i5",
        "i20",
        "foreign_streak",
        "label",
        "d_row_present",
    }

    adverse = K.flow_summary(
        _flow_rows(frame, 5, foreign=-1, institution=-1), adv20_shares=580_000.0, signal_date=SIGNAL
    )
    assert adverse.label == "FLOW_ADVERSE"
    assert adverse.foreign_streak == 0
    mixed = K.flow_summary(
        _flow_rows(frame, 5, foreign=10, institution=-10),
        adv20_shares=580_000.0,
        signal_date=SIGNAL,
    )
    assert mixed.label == "FLOW_NEUTRAL"

    no_d = K.flow_summary(rows[:-1], adv20_shares=580_000.0, signal_date=SIGNAL)
    assert no_d.d_row_present is False
    streak_rows = rows[:-2] + [FlowRow(SIGNAL - timedelta(days=1), -5, 0, 5, 71200, 0), rows[-1]]
    assert (
        K.flow_summary(streak_rows, adv20_shares=580_000.0, signal_date=SIGNAL).foreign_streak == 1
    )
    assert K.flow_summary([], adv20_shares=580_000.0, signal_date=SIGNAL) is None
    assert K.flow_summary(rows, adv20_shares=0.0, signal_date=SIGNAL) is None


def test_crosscheck_with_and_without_d_row():
    frame = kr_breakout_frame()
    rows = _flow_rows(frame, 5)
    full = K.kr_crosscheck(frame, rows, signal_date=SIGNAL)
    assert full == K.CrossCheck(verified=True, pairs=5, d_row_present=True, detail="OK")

    no_d = K.kr_crosscheck(frame, rows[:-1], signal_date=SIGNAL)
    assert no_d == K.CrossCheck(verified=True, pairs=4, d_row_present=False, detail="OK")

    too_few = K.kr_crosscheck(frame, rows[:-2], signal_date=SIGNAL)
    assert too_few.verified is False
    assert too_few.pairs == 3
    assert too_few.detail == "TOO_FEW_PAIRS"

    # Yahoo is missing 09-15 but Naver has a row for it
    holed = frame.drop(index=pd.Timestamp("2026-09-15"))
    gap = K.kr_crosscheck(holed, rows, signal_date=SIGNAL)
    assert gap.verified is False
    assert gap.detail == "NAVER_DATE_NOT_IN_YAHOO"

    # base off by 2 ticks (tick 100 at 71,200) fails; 1 tick is within tolerance
    two = list(rows)
    two[2] = FlowRow(
        two[2].bizdate, 1, 1, 1, two[2].close_price, two[2].compare_to_prev_close - 200
    )
    bad = K.kr_crosscheck(frame, two, signal_date=SIGNAL)
    assert bad.verified is False
    assert bad.detail == "BASE_MISMATCH 2026-09-15"
    one = list(rows)
    one[2] = FlowRow(
        one[2].bizdate, 1, 1, 1, one[2].close_price, one[2].compare_to_prev_close - 100
    )
    assert K.kr_crosscheck(frame, one, signal_date=SIGNAL).verified is True


def test_crosscheck_skips_a_d_row_without_its_close_pair():
    """A D row whose close pair Naver has not filled yet (``None``) gives no pair, like a
    missing D row, but the flow row is there."""
    frame = kr_breakout_frame()
    rows = _flow_rows(frame, 5)
    d = rows[-1]
    rows[-1] = FlowRow(d.bizdate, d.foreign_net, d.institution_net, d.individual_net, None, None)
    assert K.kr_crosscheck(frame, rows, signal_date=SIGNAL) == K.CrossCheck(
        verified=True, pairs=4, d_row_present=True, detail="OK"
    )
    # the pair floor is unchanged: one older row fewer leaves 3 pairs
    short = K.kr_crosscheck(frame, rows[1:], signal_date=SIGNAL)
    assert (short.verified, short.pairs, short.detail) == (False, 3, "TOO_FEW_PAIRS")
    # the flows of that row still count
    summary = K.flow_summary(rows, adv20_shares=580_000.0, signal_date=SIGNAL)
    assert summary is not None and summary.d_row_present is True


def test_crosscheck_nan_yahoo_close_is_unverified():
    """N1: a NaN Yahoo close in the window is an unverified check, never an exception."""
    clean = kr_breakout_frame()
    rows = _flow_rows(clean, 5)  # the Naver rows carry the real closes
    holed = clean.copy()
    holed.loc[pd.Timestamp("2026-09-16"), "Close"] = float("nan")
    assert K.kr_crosscheck(holed, rows, signal_date=SIGNAL) == K.CrossCheck(
        verified=False, pairs=4, d_row_present=True, detail="YAHOO_CLOSE_NAN 2026-09-16"
    )
    first = clean.copy()
    first.loc[pd.Timestamp("2026-09-10"), "Close"] = float("nan")  # prev of the window's first day
    assert K.kr_crosscheck(first, rows, signal_date=SIGNAL) == K.CrossCheck(
        verified=False, pairs=0, d_row_present=True, detail="YAHOO_CLOSE_NAN 2026-09-10"
    )


def test_crosscheck_ignores_rows_after_signal_and_before_window():
    frame = kr_breakout_frame()
    rows = _flow_rows(frame, 8)
    future = FlowRow(date(2026, 9, 18), 0, 0, 0, 72400, 1200)
    out = K.kr_crosscheck(frame, [*rows, future], signal_date=SIGNAL)
    assert out == K.CrossCheck(True, 5, True, "OK")


def test_tick_history_check():
    frame = kr_breakout_frame()
    assert K.tick_history_check(frame) == (True, False)

    off_last = frame.copy()
    off_last.iloc[-1, off_last.columns.get_loc("High")] = 72350.0
    assert K.tick_history_check(off_last) == (False, False)

    malformed = frame.copy()
    malformed.iloc[-1, malformed.columns.get_loc("Volume")] = 0.0
    assert K.tick_history_check(malformed)[0] is False

    adjusted = frame.copy()
    adjusted.iloc[-41, adjusted.columns.get_loc("Close")] = 70050.0
    assert K.tick_history_check(adjusted) == (True, True)


@pytest.mark.parametrize(
    ("end_type", "name", "expected"),
    [
        ("etf", "KODEX 200", True),
        ("stock", "OO스팩1호", True),
        ("stock", "삼성전자우", True),
        ("stock", "현대차2우B", True),
        ("stock", "삼성전자", False),
        (None, "삼성전자", True),
    ],
)
def test_instrument_filter(end_type, name, expected):
    assert K.instrument_unsupported(end_type, name) is expected


def test_surge_proxy():
    assert K.surge_proxy(0.6, 0.1) is True
    assert K.surge_proxy(0.1, 1.0) is True
    assert K.surge_proxy(0.59, 0.99) is False
    assert K.surge_proxy(float("nan"), float("nan")) is False


def test_microstructure_warnings():
    base = {
        "trigger": Decimal(72400),
        "limit": Decimal(73000),
        "stop": Decimal(70800),
        "last_close": Decimal(71200),
    }
    assert K.microstructure_warnings(**base, after_market_price=71400) == []
    vi = {**base, "limit": Decimal(77000)}
    assert K.microstructure_warnings(**vi, after_market_price=71400) == [
        "STATIC_VI_NEAR"
    ]  # bound 76,896
    edge = {**base, "limit": Decimal(76896)}
    assert K.microstructure_warnings(**edge, after_market_price=None) == ["STATIC_VI_NEAR"]
    assert K.microstructure_warnings(**base, after_market_price=73100) == [
        "AFTERMARKET_ABOVE_LIMIT"
    ]
    assert K.microstructure_warnings(**base, after_market_price=70800) == ["AFTERMARKET_BELOW_STOP"]
    assert K.microstructure_warnings(**vi, after_market_price=None) == ["STATIC_VI_NEAR"]
    limit_only = {**base, "trigger": None, "limit": Decimal(70000)}
    assert K.microstructure_warnings(**limit_only, after_market_price=None) == []
