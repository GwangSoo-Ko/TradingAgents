"""KR-only signals: notice/DART classification, designations, flows, the delayed
price cross-check, on-tick history, instrument filter, surge proxy and the
microstructure warnings (spec §3.2, §3.5).

Pure functions. The Naver/DART row objects (``FlowRow``, ``Notice``, ``DartFiling``
from ``tradingagents.dataflows.swing_*``) are duck-typed: this module never imports
dataflows at runtime (P1 cross-cutting rule).

Decisions recorded where the spec is silent:
- ``투자주의환기`` is BLOCK (the spec's long-term designation), checked before ``투자주의``.
- ``유무상증자결정`` is LANDMINE (checked before CORP_ACTION's ``무상증자결정``).
- A DART filing whose name contains ``해제`` is a release and never a landmine (OTHER).
- A REF_PRICE notice is inside the holding window when a date in its title falls in the
  window or, with no date in the title, when it was posted on or after the signal date
  (KOSCOM posts it the session before the ex-date).
- A DART exchange filing (I) about ``매매거래정지`` filed within ``RULES.notice_window_days``
  (the KOSCOM notice window) halts the name unless a newer such filing is a ``해제``; the
  builder ORs it into ``halt_notice`` (§3.5/§6.6: historical runs judge halts from PIT
  sources, DART I included).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.quant.sessions import KST, prev_session, session_dates
from tradingagents.swing.quant.ticks import D, is_on_tick, tick_size
from tradingagents.swing.rules import RULES

if TYPE_CHECKING:
    from tradingagents.dataflows.swing_dart import DartFiling
    from tradingagents.dataflows.swing_naver import FlowRow, Notice

BLOCK, WARN, REF_PRICE, RELEASE, OTHER = C.NOTICE_CLASSES
LANDMINE, CORP_ACTION, EARNINGS, CATALYST, _DART_OTHER = C.DART_CLASSES
FLOW_SUPPORTIVE, FLOW_ADVERSE, FLOW_NEUTRAL = C.FLOW_LABELS

NOTICE_BLOCK_KEYWORDS = (
    "투자경고",
    "투자위험",
    "매매거래정지",
    "단기과열",
    "정리매매",
    "관리종목",
    "투자주의환기",
)
NOTICE_HALT_KEYWORD = "매매거래정지"
NOTICE_WARN_KEYWORDS = ("지정예고", "투자주의")
NOTICE_REF_PRICE_KEYWORDS = ("권리락", "배당락", "기준가")
RELEASE_KEYWORD = "해제"
DART_LANDMINE_KEYWORDS = (
    "유상증자결정",
    "유무상증자결정",
    "전환사채권발행결정",
    "신주인수권부사채권발행결정",
    "교환사채권발행결정",
    "감자결정",
    "회생",
    "감사의견",
    "횡령",
    "배임",
    "상장적격성",
    "관리종목",
    "불성실공시",
    "상장폐지",
)
DART_CORP_ACTION_KEYWORDS = ("무상증자결정", "주식분할결정", "주식병합결정", "합병결정", "분할결정")
DART_EARNINGS_KEYWORDS = ("잠정실적", "매출액또는손익구조")
DART_CATALYST_KEYWORDS = ("자기주식취득결정", "단일판매공급계약")
LONG_TERM_DESIGNATION_KEYWORDS = ("관리종목", "투자주의환기", "상장적격성")
DART_HALT_KEYWORD = "매매거래정지"
WITHDRAWN_MARK = "철"
SPAC_KEYWORD = "스팩"
STOCK_END_TYPE = "stock"
PREFERRED_NAME_RE = re.compile(r"(우|우B|우C|[0-9]우|[0-9]우B)$")
TITLE_DATE_RE = re.compile(r"(20\d{2})[.\-/]?(\d{2})[.\-/]?(\d{2})")
# The cross-check detail when only the signal bar's KRX band test failed (spec §3.2 F1); a
# detail token like "RECENT_OFF_TICK", not contract vocabulary
CROSSCHECK_OUT_OF_BAND = "OUT_OF_BAND"
# The cross-check details of a Naver-verified night (P4B-2 design §5.7, P-10), detail tokens like
# OUT_OF_BAND, not contract vocabulary: an unverifiable session or cell inside the strict window,
# and a signal bar Naver could not verify (no D minute bar or no D list row)
CROSSCHECK_BARS_UNVERIFIED = "BARS_UNVERIFIED"
CROSSCHECK_SIGNAL_BAR_UNVERIFIED = "SIGNAL_BAR_UNVERIFIED"

_STRIP_SOURCE = "()[]{}<>·ㆍ・‧-_/"
# NFKC maps the Hangul middle dot U+318D to U+119E, so both spellings are stripped.
_STRIP = frozenset(_STRIP_SOURCE) | frozenset(
    unicodedata.normalize("NFKC", ch) for ch in _STRIP_SOURCE
)
_INVESTMENT_CAUTION_REMINDER = "투자주의환기"
_DESIGNATION_NOTICE = "지정예고"
_INVESTMENT_CAUTION = "투자주의"


def normalize_title(text: str) -> str:
    """NFKC, then drop whitespace and ()[]{}<>·ㆍ・‧-_/ (applied to names and keywords alike)."""
    normalized = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in normalized if not ch.isspace() and ch not in _STRIP)


def _contains(norm: str, keyword: str) -> bool:
    return normalize_title(keyword) in norm


def _designation_keyword(norm: str) -> str | None:
    """The designation a normalized notice title is about, most specific first."""
    if _contains(norm, _INVESTMENT_CAUTION_REMINDER):
        return _INVESTMENT_CAUTION_REMINDER
    if _contains(norm, _DESIGNATION_NOTICE):
        return _DESIGNATION_NOTICE
    for kw in NOTICE_BLOCK_KEYWORDS:
        if _contains(norm, kw):
            return kw
    if _contains(norm, _INVESTMENT_CAUTION):
        return _INVESTMENT_CAUTION
    return None


def classify_notice(title: str) -> tuple[str, str | None]:
    """KOSCOM notice class and the keyword it adds or removes (§3.5)."""
    norm = normalize_title(title)
    kw = _designation_keyword(norm)
    if kw is not None:
        if _contains(norm, RELEASE_KEYWORD):
            return RELEASE, kw
        return (WARN if kw in NOTICE_WARN_KEYWORDS else BLOCK), kw
    for ref_kw in NOTICE_REF_PRICE_KEYWORDS:
        if _contains(norm, ref_kw):
            return REF_PRICE, ref_kw
    return OTHER, None


def classify_dart(report_nm: str, rm: str = "") -> str | None:
    """DART class of a filing name; None for a withdrawn filing (``'철'`` in ``rm``)."""
    if WITHDRAWN_MARK in (rm or ""):
        return None
    norm = normalize_title(report_nm)
    if _contains(norm, RELEASE_KEYWORD):
        return _DART_OTHER
    for cls, keywords in (
        (LANDMINE, DART_LANDMINE_KEYWORDS),
        (CORP_ACTION, DART_CORP_ACTION_KEYWORDS),
        (EARNINGS, DART_EARNINGS_KEYWORDS),
        (CATALYST, DART_CATALYST_KEYWORDS),
    ):
        if any(_contains(norm, kw) for kw in keywords):
            return cls
    return _DART_OTHER


@dataclass(frozen=True)
class NoticeState:
    active_block: tuple[str, ...]
    halt: bool
    warn: bool
    ref_price_in_window: bool
    rows: tuple[dict, ...]


def _title_dates(title: str) -> list[date]:
    out = []
    for m in TITLE_DATE_RE.finditer(title):
        try:
            out.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            continue
    return out


def _ref_price_in_window(
    title: str, posted: date, signal_date: date, window: tuple[date, date] | None
) -> bool:
    if window is None:
        return False
    dates = _title_dates(title)
    if dates:
        return any(window[0] <= d <= window[1] for d in dates)
    return posted >= signal_date


def notice_state(
    notices: Sequence[Notice],
    *,
    as_of: datetime,
    signal_date: date,
    window: tuple[date, date] | None,
) -> NoticeState:
    """Replay KOSCOM notices oldest → newest: BLOCK/WARN add their keyword, RELEASE removes it."""
    usable = sorted((n for n in notices if n.datetime_kst <= as_of), key=lambda n: n.datetime_kst)
    active: set[str] = set()
    ref_in_window = False
    rows = []
    for n in usable:
        cls, kw = classify_notice(n.title)
        if cls in (BLOCK, WARN):
            active.add(kw)
        elif cls == RELEASE:
            active.discard(kw)
        elif cls == REF_PRICE and _ref_price_in_window(
            n.title, n.datetime_kst.astimezone(KST).date(), signal_date, window
        ):
            ref_in_window = True
        rows.append({"datetime": n.datetime_kst.isoformat(), "class": cls, "title": n.title})
    return NoticeState(
        active_block=tuple(kw for kw in NOTICE_BLOCK_KEYWORDS if kw in active),
        halt=NOTICE_HALT_KEYWORD in active,
        warn=any(kw in active for kw in NOTICE_WARN_KEYWORDS),
        ref_price_in_window=ref_in_window,
        rows=tuple(reversed(rows)),
    )


@dataclass(frozen=True)
class DartState:
    landmine_recent: tuple[str, ...]
    corp_action_recent: tuple[str, ...]
    long_term_designations: tuple[str, ...]
    classified: tuple[dict, ...]
    halt: bool = False


def _newest_first(filings: Sequence[DartFiling]) -> list[DartFiling]:
    return sorted(filings, key=lambda f: (f.rcept_dt, f.rcept_no), reverse=True)


def dart_state(
    b_filings: Sequence[DartFiling], i_filings: Sequence[DartFiling], *, as_of: datetime
) -> DartState:
    """LANDMINE (30 days) and CORP_ACTION (60 days) over B+I; long-term designations over I
    (730 days); a trading halt over I (``RULES.notice_window_days``)."""
    as_of_date = as_of.astimezone(KST).date()
    seen: set[str] = set()
    merged = []
    for f in _newest_first([*b_filings, *i_filings]):
        if f.rcept_dt > as_of_date or f.rcept_no in seen:
            continue
        seen.add(f.rcept_no)
        merged.append(f)
    landmine_from = as_of_date - timedelta(days=RULES.landmine_window_days)
    corp_from = as_of_date - timedelta(days=RULES.corp_action_window_days)
    landmine, corp, classified = [], [], []
    for f in merged:
        cls = classify_dart(f.report_nm, f.rm)
        if cls is None:
            continue
        if cls == LANDMINE and f.rcept_dt >= landmine_from:
            landmine.append(f.report_nm)
        if cls == CORP_ACTION and f.rcept_dt >= corp_from:
            corp.append(f.report_nm)
        if f.rcept_dt >= corp_from:
            classified.append({"date": f.rcept_dt.isoformat(), "class": cls, "title": f.report_nm})
    designation_from = as_of_date - timedelta(days=RULES.designation_window_days)
    i_usable = [
        f
        for f in _newest_first(i_filings)
        if designation_from <= f.rcept_dt <= as_of_date and WITHDRAWN_MARK not in (f.rm or "")
    ]
    long_term = []
    for kw in LONG_TERM_DESIGNATION_KEYWORDS:
        newest = next((f for f in i_usable if _contains(normalize_title(f.report_nm), kw)), None)
        if newest is not None and not _contains(normalize_title(newest.report_nm), RELEASE_KEYWORD):
            long_term.append(kw)
    halt_from = as_of_date - timedelta(days=RULES.notice_window_days)
    newest_halt = next(
        (
            f
            for f in i_usable
            if f.rcept_dt >= halt_from
            and _contains(normalize_title(f.report_nm), DART_HALT_KEYWORD)
        ),
        None,
    )
    halt = newest_halt is not None and not _contains(
        normalize_title(newest_halt.report_nm), RELEASE_KEYWORD
    )
    return DartState(tuple(landmine), tuple(corp), tuple(long_term), tuple(classified), halt)


@dataclass(frozen=True)
class FlowSummary:
    f1: float
    f5: float
    f20: float
    i1: float
    i5: float
    i20: float
    foreign_streak: int
    label: str
    d_row_present: bool

    def to_state(self) -> dict:
        return asdict(self)


def flow_summary(
    rows: Sequence[FlowRow], *, adv20_shares: float, signal_date: date
) -> FlowSummary | None:
    """Investor flows normalized by ``adv20_shares``; evidence only, never a gate (§3.5)."""
    usable = sorted((r for r in rows if r.bizdate <= signal_date), key=lambda r: r.bizdate)
    if not usable or not (adv20_shares > 0) or math.isinf(adv20_shares):
        return None

    def ratio(attr: str, n: int) -> float:
        return sum(getattr(r, attr) for r in usable[-n:]) / adv20_shares

    streak = 0
    for r in reversed(usable):
        if r.foreign_net <= 0:
            break
        streak += 1
    f5, i5 = ratio("foreign_net", 5), ratio("institution_net", 5)
    if f5 > 0 and i5 > 0:
        label = FLOW_SUPPORTIVE
    elif f5 < 0 and i5 < 0:
        label = FLOW_ADVERSE
    else:
        label = FLOW_NEUTRAL
    return FlowSummary(
        f1=ratio("foreign_net", 1),
        f5=f5,
        f20=ratio("foreign_net", 20),
        i1=ratio("institution_net", 1),
        i5=i5,
        i20=ratio("institution_net", 20),
        foreign_streak=streak,
        label=label,
        d_row_present=usable[-1].bizdate == signal_date,
    )


@dataclass(frozen=True)
class CrossCheck:
    verified: bool
    pairs: int
    d_row_present: bool
    detail: str


def kr_crosscheck(
    frame: pd.DataFrame, flow_rows: Sequence[FlowRow], *, signal_date: date
) -> CrossCheck:
    """§3.2 delayed cross-check, counted on Yahoo sessions.

    For each of the last ``RULES.kr_crosscheck_sessions`` Yahoo sessions d ≤ D that has a
    Naver trend row, ``closePrice(d) − compareToPreviousClosePrice(d)`` must match Yahoo
    ``Close(prev(d))`` within ``kr_crosscheck_tol_ticks`` ticks. A missing D row is skipped, and
    so is a row whose close pair Naver has not filled yet (``None``, only ever the newest row:
    ``swing_naver.parse_trend``); it still counts for ``d_row_present``, its flows being there.
    A NaN Yahoo ``Close(prev(d))`` cannot be verified: the check fails as
    ``YAHOO_CLOSE_NAN <prev(d)>`` (PRICE_UNVERIFIED), never with an exception (N1).
    """
    dates = [d for d in session_dates(frame) if d <= signal_date]
    by_date = {r.bizdate: r for r in flow_rows if r.bizdate <= signal_date}
    d_row = signal_date in by_date
    window = dates[-RULES.kr_crosscheck_sessions :]
    if not window:
        return CrossCheck(False, 0, d_row, "TOO_FEW_PAIRS")
    yahoo_dates = set(dates)
    if any(window[0] <= d <= signal_date and d not in yahoo_dates for d in by_date):
        return CrossCheck(False, 0, d_row, "NAVER_DATE_NOT_IN_YAHOO")
    closes = {
        ts.date(): float(c) for ts, c in zip(frame.index, frame["Close"].tolist(), strict=True)
    }
    pairs = 0
    for d in window:
        row = by_date.get(d)
        prev = prev_session(dates, d)
        if row is None or prev is None:
            continue
        close, compare = row.close_price, row.compare_to_prev_close
        if close is None or compare is None:
            continue  # the close pair is not published yet: no pair, like a missing row
        if not math.isfinite(closes[prev]):  # NaN or ±inf: no usable Yahoo close
            return CrossCheck(False, pairs, d_row, f"YAHOO_CLOSE_NAN {prev.isoformat()}")
        yahoo_prev = D(closes[prev])
        base = D(close) - D(compare)
        tol = RULES.kr_crosscheck_tol_ticks * tick_size(yahoo_prev, C.MARKET_KR)
        if abs(base - yahoo_prev) > tol:
            return CrossCheck(False, pairs, d_row, f"BASE_MISMATCH {d.isoformat()}")
        pairs += 1
    if pairs < RULES.kr_crosscheck_min_pairs:
        return CrossCheck(False, pairs, d_row, "TOO_FEW_PAIRS")
    return CrossCheck(True, pairs, d_row, "OK")


def _on_kr_tick(value: float) -> bool:
    if value is None or not math.isfinite(value):  # a non-finite price is never on the grid
        return False
    return is_on_tick(D(value), C.MARKET_KR)


def tick_history_check(frame: pd.DataFrame) -> tuple[bool, bool]:
    """(recent_ok, older_off_tick) over the KR tick grid (§3.2).

    ``recent_ok``: every O/H/L/C of the last ``RULES.kr_recent_on_tick_sessions`` rows is
    on tick and the last row is a well-formed bar (H ≥ max(O, C), L ≤ min(O, C), V > 0).
    ``older_off_tick``: some earlier row is off tick (warning HISTORY_ADJUSTED only).
    """
    if len(frame) == 0:
        return False, False
    prices = frame[["Open", "High", "Low", "Close"]]
    n = RULES.kr_recent_on_tick_sessions
    recent = prices.iloc[-n:]
    older = prices.iloc[:-n] if len(prices) > n else prices.iloc[0:0]
    recent_ok = all(_on_kr_tick(v) for v in recent.to_numpy().ravel().tolist())
    last = frame.iloc[-1]
    o, h, lo, c, v = (float(last[k]) for k in ("Open", "High", "Low", "Close", "Volume"))
    well_formed = h >= max(o, c) and lo <= min(o, c) and v > 0
    older_off = any(not _on_kr_tick(x) for x in older.to_numpy().ravel().tolist())
    return bool(recent_ok and well_formed), bool(older_off)


def instrument_unsupported(stock_end_type: str | None, stock_name: str | None) -> bool:
    """ETF/ETN (stockEndType ≠ stock), SPAC (name contains 스팩) or a preferred share (name suffix)."""
    name = (stock_name or "").strip()
    return (
        stock_end_type != STOCK_END_TYPE
        or SPAC_KEYWORD in name
        or bool(PREFERRED_NAME_RE.search(name))
    )


def surge_proxy(ret_5: float, ret_15: float) -> bool:
    """Investment-warning proxy: +60 % in 5 sessions or +100 % in 15 (NaN never fires)."""
    return bool(ret_5 >= RULES.alert_proxy_ret5 or ret_15 >= RULES.alert_proxy_ret15)


def microstructure_warnings(
    *,
    trigger: Decimal | None,
    limit: Decimal,
    stop: Decimal,
    last_close: Decimal,
    after_market_price: int | None,
) -> list[str]:
    """KR-only warnings for the chosen bracket (§3.5); callers skip it for US listings."""
    out = []
    vi_bound = D(last_close) * (1 + D(RULES.static_vi_warn_pct))
    if max(D(trigger) if trigger is not None else Decimal(0), D(limit)) >= vi_bound:
        out.append(C.STATIC_VI_NEAR)
    if after_market_price is not None:
        after = D(after_market_price)
        if after > D(limit):
            out.append(C.AFTERMARKET_ABOVE_LIMIT)
        if after <= D(stop):
            out.append(C.AFTERMARKET_BELOW_STOP)
    return C.ordered_warnings(out)
