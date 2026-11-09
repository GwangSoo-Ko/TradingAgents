"""Quant brief rendering (spec §3.13): the twelve BRIEF_SECTIONS as deterministic text.

Every number comes from the QuantSnapshot; nothing here computes a level, a price or a gate.
Markers: a failed source is ``DATA_UNAVAILABLE: <source> — <status>``, a partial one
``UNVERIFIED: …``, a point-in-time skip ``NOT_PIT: …`` and a step that did not run because
earlier checks failed ``NOT_EVALUATED: …``.

Fetched titles (KOSCOM notices, DART filings) reach the brief, which the prompts call computed
by code and authoritative; ``_title`` renders each on one line, so a title can never open a
brief line of its own nor close the ``<quant_brief>`` block (final review M6).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from tradingagents.swing import contract as C
from tradingagents.swing.quant.kr_bars import BARS_PATH_FALLBACK, BARS_PATH_VERIFIED
from tradingagents.swing.quant.kr_signals import microstructure_warnings
from tradingagents.swing.quant.rs import setup_score_terms
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.quant.ticks import D
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.rules import (
    RULES,
    RULES_VERSION,
    SAME_LEVEL_LOOKBACK_SESSIONS,
    SAME_LEVEL_TRIGGER_ATR,
)

__all__ = [
    "BRACKET_TABLE_HEADER",
    "BRACKET_TABLE_RULE",
    "HEADER_TEMPLATE",
    "KR_BARS_FALLBACK_LINE",
    "KR_BARS_SAME_SOURCE_NOTE",
    "KR_BARS_VERIFIED_LINE",
    "NOT_APPLICABLE_ENTRY_MANAGE",
    "NOT_APPLICABLE_US",
    "QuantSnapshot",
    "STRUCTURAL_SOURCE_KEYS",
    "fmt_price",
    "render_bracket_row",
    "render_brief",
    "render_kr_bars_report",
    "same_level_retries",
    "scanner_conditions",
    "scanner_guarantees_term",
    "scanner_headroom",
    "volume_trend_text",
]

NOT_APPLICABLE_US = (
    "NOT_APPLICABLE: US listing — investor-flow, exchange-notice and DART sections do not exist "
    "for this market; their absence is not a signal."
)
NOT_APPLICABLE_ENTRY_MANAGE = "NOT_APPLICABLE: entry run — there is no open position to manage."
HEADER_TEMPLATE = (
    "QUANT BRIEF — computed by code. As of {as_of_kst} KST; signal session {signal_date} "
    "({market}); price basis\n"
    "NOMINAL (regular-session prices); rules {rules_version}. Every number in this block is "
    "authoritative. The\n"
    "signal session's own volume is provisional and is never used by any rule below."
)
BRACKET_TABLE_HEADER = (
    "| id | setup | entry | trigger | limit | stop (basis, ×ATR from limit) | "
    "invalidation (close below, from the fill) | target (basis) | R:R net | time stop | "
    "exit before | flags |"
)
BRACKET_TABLE_RULE = "|" + "---|" * 12
# The sources a historical (non-realtime) build cannot fill point-in-time; the data status names
# the ones that are NOT_PIT or PARTIAL as structural (design §5.1, §5.7).
STRUCTURAL_SOURCE_KEYS = ("kr_quote", "news")
# P4B-2 (design §5.12, P-17): the one data-status line of a KR build whose bars were checked
# against Naver; the not-a-signal sentence is inside each line, which every role reads through
# ``data_status`` (final review F6: the fallback line too, since only nights that passed the
# stricter Yahoo-only rule reach a model). ``unverified`` counts sessions, not cells. The full
# audit goes to ``kr_bars.md`` and the store only.
KR_BARS_VERIFIED_LINE = (
    "KR bars: checked against Naver ({corrected} cells corrected, {unverified} sessions "
    "unconfirmed) -- data normalization, not a signal, and no reason by itself to lower "
    "confidence or the tier."
)
KR_BARS_FALLBACK_LINE = (
    "KR bars: the Naver check was unavailable ({detail}); the stricter Yahoo-only tick rule "
    "applied -- a data-source note, not a signal, and no reason by itself to lower confidence "
    "or the tier."
)
# design §5.14 #14: in ``kr_bars.md`` on the verified path only
KR_BARS_SAME_SOURCE_NOTE = (
    "After correction the delayed cross-check compares Naver trend with Naver-corrected closes; "
    "it is not an independent source check."
)
_DASH = "—"
# Every str.splitlines() boundary ("\r\n" as one), and the angle brackets of the block tags.
_TITLE_BREAK_RE = re.compile("\r\n|[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
_TITLE_ANGLES = str.maketrans({"<": "‹", ">": "›"})


def _title(text: object) -> str:
    """A fetched title on one line: each line boundary a space, ``<``/``>`` as ``‹``/``›``.
    A title without either is unchanged."""
    return _TITLE_BREAK_RE.sub(" ", str(text)).translate(_TITLE_ANGLES)


def fmt_price(p: int | float | Decimal | None, market: str) -> str:
    """KR: whole won with thousands separators; US: two decimals; None: an em dash.

    A non-finite level (NaN/inf: a young listing's hh250, a NaN bar) renders ``n/a`` in both
    markets; KR would otherwise raise in ``ticks.D`` and crash the quant node.
    """
    if p is None:
        return _DASH
    if not math.isfinite(p):
        return "n/a"
    if market == C.MARKET_KR:
        return f"{int(D(p)):,}"
    return f"{float(p):,.2f}"


def _num(x: float | None, nd: int = 2) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return f"{x:,.{nd}f}"


def _pct(x: float | None) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return f"{x * 100:+.2f}%"


def _below_high(dd: float | None) -> str:
    """The distance under the 250-session high, unsigned (``1 - close/hh250``)."""
    if dd is None or not math.isfinite(dd):
        return "distance to the 250-session high n/a"
    return f"{dd * 100:.2f}% below the 250-session high"


def _yes(flag: bool | None) -> str:
    if flag is None:
        return "n/a"
    return "yes" if flag else "no"


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return _yes(v)
    if isinstance(v, float):
        return _num(v, 4)
    if v is None:
        return "n/a"
    return str(v)


def _source_marker(source: str, status: str) -> str | None:
    if status == C.SRC_UNAVAILABLE:
        return f"DATA_UNAVAILABLE: {source} — {status}"
    if status == C.SRC_PARTIAL:
        return f"UNVERIFIED: {source} — {status} (the source did not cover its whole window)"
    if status == C.SRC_NOT_PIT:
        return f"NOT_PIT: {source} — point-in-time fields were not used (historical run)"
    return None


def _markers(q: QuantSnapshot, keys: Sequence[str]) -> list[str]:
    return [m for m in (_source_marker(k, q.sources[k]) for k in keys) if m]


def render_bracket_row(b: Mapping[str, Any], *, market: str, flags: Sequence[str] = ()) -> str:
    """One menu row from a ``Bracket.to_state`` mapping (spec §3.13 table)."""
    exit_before = b.get("exit_before")
    if exit_before:
        exit_before = f"{exit_before} ({b.get('exit_before_reason')})"
    multiple = float(b["stop_atr_multiple"])
    stop = f"{fmt_price(b['stop'], market)} ({b['stop_basis']}, {multiple:.2f}×)"
    cells = [
        b["bracket_id"],
        f"{b['setup_id']} {b['setup']}",
        b["entry_kind"],
        fmt_price(b.get("trigger"), market),
        fmt_price(b["limit"], market),
        stop,
        fmt_price(b.get("invalidation_close_below"), market),
        f"{fmt_price(b['target'], market)} ({b['target_basis']})",
        f"{float(b['rr_net']):.2f}",
        str(b["time_stop"]),
        exit_before or _DASH,
        ", ".join(flags) if flags else _DASH,
    ]
    return "| " + " | ".join(cells) + " |"


def _row_flags(q: QuantSnapshot, b: Mapping[str, Any]) -> list[str]:
    if q.market != C.MARKET_KR or not q.levels or not math.isfinite(q.levels["close"]):
        return []
    return microstructure_warnings(
        trigger=None if b.get("trigger") is None else D(b["trigger"]),
        limit=D(b["limit"]),
        stop=D(b["stop"]),
        last_close=D(q.levels["close"]),
        after_market_price=q.kr.after_market_price if q.kr else None,
    )


def _header(q: QuantSnapshot) -> str:
    as_of = datetime.fromisoformat(q.as_of).astimezone(KST).strftime("%Y-%m-%d %H:%M")
    return HEADER_TEMPLATE.format(
        as_of_kst=as_of, signal_date=q.signal_date, market=q.market, rules_version=RULES_VERSION
    )


def _crosscheck_line(q: QuantSnapshot) -> str:
    k = q.kr
    if k is None or k.price_verified is None:
        return "KR delayed cross-check: not evaluated (no stock bars)"
    if k.price_verified:
        d_row = "present" if (k.flow or {}).get("d_row_present") else "missing"
        return (
            f"KR delayed cross-check: verified ({k.crosscheck_pairs} pairs; "
            f"signal-day flow row {d_row})"
        )
    detail = k.crosscheck_detail or "recent bar off the tick grid"
    return f"UNVERIFIED: KR delayed cross-check — {detail} ({k.crosscheck_pairs} pairs)"


def _band_line(q: QuantSnapshot) -> str:
    """F1 (spec §3.2): the signal-bar prices outside the KRX daily band of the previous close."""
    names = ", ".join(q.kr.out_of_band) if q.kr is not None else ""
    return (f"UNVERIFIED: KR signal-bar price band — {names or 'n/a'} outside the KRX daily "
            "limits of the previous close")


def _kr_bars_line(q: QuantSnapshot) -> str | None:
    """The KR-bars data-status line (P-17), None when the Naver check is not configured."""
    k = q.kr
    if k is None or k.bars_path is None:
        return None
    if k.bars_path == BARS_PATH_VERIFIED:
        audit = k.bars_audit or {}
        return KR_BARS_VERIFIED_LINE.format(corrected=audit.get("corrected", 0),
                                            unverified=len(audit.get("unverified") or ()))
    return KR_BARS_FALLBACK_LINE.format(detail=k.bars_detail or k.bars_path)


def _audit_number(x: Any) -> str:
    """An audit cell value: a whole number with thousands separators, else four decimals."""
    if x is None or isinstance(x, bool) or not isinstance(x, (int, float)):
        return _DASH if x is None else str(x)
    if not math.isfinite(x):
        return "n/a"
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.4f}"


def render_kr_bars_report(q: QuantSnapshot) -> str | None:
    """The ``kr_bars.md`` report of the Naver KR bar check (design §5.12, P-18): the path and
    its detail, the corrections by kind, the strict-window audit rows, the unconfirmed sessions
    and the corporate actions; None when the check is not configured (US, or no ``kr_daily``)."""
    k = q.kr
    if k is None or k.bars_path is None:
        return None
    audit = k.bars_audit or {}
    lines = ["## KR Bars (Naver check)", "", f"Path: {k.bars_path}"]
    if k.bars_path == BARS_PATH_FALLBACK:
        lines.append(f"Detail: {k.bars_detail or 'n/a'} -- the Yahoo bars were used as served "
                     "and the stricter Yahoo-only tick rule applied.")
    lines.append(f"Signal session {q.signal_date}; Naver basePrice of that session: "
                 f"{fmt_price(audit.get('base_price'), C.MARKET_KR)}")
    lines.append(f"Corrected cells: {audit.get('corrected', 0)}")
    lines += ["", "### Corrections by kind", ""]
    kinds = audit.get("corrections") or {}
    lines += [f"- {kind}: {n}" for kind, n in sorted(kinds.items())] or ["none"]
    lines += ["", f"### Strict window (the last {RULES.kr_recent_on_tick_sessions} sessions)", ""]
    recent = audit.get("recent") or []
    if recent:
        lines += ["| session | column | kind | Yahoo | written | source | verified |",
                  "|" + "---|" * 7]
        lines += [
            f"| {a.get('session')} | {a.get('column') or _DASH} | {a.get('kind')} | "
            f"{_audit_number(a.get('yahoo'))} | {_audit_number(a.get('value'))} | "
            f"{a.get('source')} | {_yes(a.get('verified'))} |"
            for a in recent
        ]
    else:
        lines.append("no audited cell in the window")
    lines += ["", "### Unconfirmed sessions", ""]
    lines.append(", ".join(audit.get("unverified") or ()) or "none")
    lines += ["", "### Corporate actions (factors up to the signal session)", ""]
    events = audit.get("events") or []
    if events:
        lines += ["| session | factor | method |", "|" + "---|" * 3]
        lines += [f"| {e.get('session')} | {e.get('factor')} | {e.get('method')} |"
                  for e in events]
    else:
        lines.append("none")
    if k.bars_path == BARS_PATH_VERIFIED:
        lines += ["", KR_BARS_SAME_SOURCE_NOTE]
    return "\n".join(lines) + "\n"


def _data_status(q: QuantSnapshot) -> str:
    d = q.data
    lines = [f"- {k}: {q.sources[k]}" for k in C.SOURCE_KEYS]
    lines.append(
        f"expected last session: {d.expected_last_session or 'n/a'}; stock last session: "
        f"{d.stock_last_session or 'n/a'}; index {d.index_symbol or 'n/a'} last session: "
        f"{d.index_last_session or 'n/a'}"
    )
    lines.append(
        f"stale: {_yes(d.stale)}; last-bar NaN: {_yes(d.bar_nan)}; confirmed history: "
        f"{d.history_sessions} sessions (minimum {RULES.min_history_sessions})"
    )
    if q.market == C.MARKET_KR:
        lines.append(_crosscheck_line(q))
        if q.kr is not None and q.kr.in_band is False:
            lines.append(_band_line(q))
        bars_line = _kr_bars_line(q)
        if bars_line is not None:
            lines.append(bars_line)
    lines.append("data warnings: " + (", ".join(q.warnings) if q.warnings else "none"))
    if d.unevaluable:
        lines.append(
            "DATA_UNAVAILABLE: indicator inputs — not finite: " + ", ".join(d.unevaluable)
        )
    if q.quant_error:
        lines.append(f"QUANT_ERROR: {q.quant_error}")
    lines += _markers(q, C.SOURCE_KEYS)
    if not q.realtime:
        items = [f"{k} {q.sources[k]}" for k in STRUCTURAL_SOURCE_KEYS
                 if q.sources[k] in (C.SRC_NOT_PIT, C.SRC_PARTIAL)]
        items.append("sentiment (a fixed stub)")
        lines.append(
            "STRUCTURAL (historical run): " + ", ".join(items) + " -- missing on every historical "
            "run by how the run is built, not a signal about this candidate, and no reason by "
            "itself to lower confidence or the tier."
        )
    return "\n".join(lines)


def _regime(q: QuantSnapshot) -> str:
    r = q.regime
    if not r:
        if "regime" in q.data.unevaluable:
            return "DATA_UNAVAILABLE: regime — an index input is not a finite number."
        return "NOT_EVALUATED: regime — the data checks did not pass, so no regime was computed."
    return "\n".join(
        [
            f"index {r['index_symbol']}: trend {r['trend_state']}, gate {r['gate']}, "
            f"20-session realized-vol percentile {_num(r['vol_pct'], 1)}",
            f"close {_num(r['close'])}; SMA20 {_num(r['sma20'])}; SMA50 {_num(r['sma50'])}; "
            f"SMA200 {_num(r['sma200'])}; SMA50 10-session slope {_pct(r['slope'])}; "
            + _below_high(r["drawdown"]),
        ]
    )


def _atr_above_close(lv: Mapping[str, Any]) -> str:
    """``(hh250 − close) / atr14`` for the 250-session-high distance, ``n/a`` when not finite."""
    try:
        d = (float(lv["hh250"]) - float(lv["close"])) / float(lv["atr14"])
    except (TypeError, ValueError, ZeroDivisionError):
        return "n/a"
    return f"{d:.2f}" if math.isfinite(d) else "n/a"


# P4B-5: the pre-signal sessions print oldest to newest with the order named, and code states
# their trend and count (P4B-1 roles read the old D−1-first list left to right as time)
VOLUME_ORDER = "oldest to newest; D−1 is the session before the signal"
VOLUME_TREND_WORDS = {
    "rising": "rising (each session above the one before)",
    "falling": "falling (each session below the one before)",
    # not "neither rising nor falling": a fall then a flat session is mixed too (P4B-5 review)
    "mixed": "mixed (not each session above, nor each below, the one before)",
}


def _shown_ratio(x: float | None) -> float | None:
    """The ratio at the brief's shown precision (2 places), ``None`` when not finite."""
    return None if x is None or not math.isfinite(x) else round(x, 2)


def volume_trend_text(ratios: Sequence[float | None]) -> str:
    """``D−3→D−1 falling (...); 3 of 5 sessions above ADV20`` from the D−1-first ratios.

    Read at the shown precision so the words agree with the printed numbers: rising or
    falling only when each of D−3, D−2, D−1 is strictly above (below) the one before, a tie is
    mixed, a missing one of them makes the trend ``n/a``; the count is of shown ratios above
    1.00 among the sessions that have one, and the whole text is ``n/a`` when none has.
    """
    shown = [_shown_ratio(x) for x in ratios]
    known = [x for x in shown if x is not None]
    if not known:
        return "n/a"
    d1, d2, d3 = (shown + [None, None, None])[:3]
    if None in (d1, d2, d3):
        trend = "n/a"
    elif d3 < d2 < d1:
        trend = VOLUME_TREND_WORDS["rising"]
    elif d3 > d2 > d1:
        trend = VOLUME_TREND_WORDS["falling"]
    else:
        trend = VOLUME_TREND_WORDS["mixed"]
    above = sum(1 for x in known if x > 1.0)
    return f"D−3→D−1 {trend}; {above} of {len(known)} sessions above ADV20"


def _volume_lines(vp: Mapping[str, Any] | None) -> list[str]:
    """The pre-signal volume line, its code-stated trend and the up/down-session volume line
    (``volume_profile``)."""
    if not vp:
        return ["pre-signal volume vs ADV20 shares: n/a",
                "pre-signal volume trend (code): n/a",
                "up/down-session volume, D−20..D−1: n/a"]

    def times(x: float | None) -> str:
        return "n/a" if x is None or not math.isfinite(x) else f"{x:.2f}×"

    ratios = vp["prior_vs_adv20"]
    prior = " | ".join(
        f"D−{k} {times(x)}" for k, x in reversed(list(enumerate(ratios, 1)))
    )
    head = [f"pre-signal volume vs ADV20 shares ({VOLUME_ORDER}): {prior}",
            f"pre-signal volume trend (code): {volume_trend_text(ratios)}"]
    if vp["up_sessions"] is None:
        return [*head, "up/down-session volume, D−20..D−1: n/a"]
    ratio = vp["up_down_ratio"]
    ratio_text = "n/a" if ratio is None or not math.isfinite(ratio) else f"{ratio:.2f}"
    return [
        *head,
        "up/down-session volume, D−20..D−1 (close vs the previous close): "
        f"{vp['up_sessions']} up {_num(vp['up_volume'], 0)} / {vp['down_sessions']} down "
        f"{_num(vp['down_volume'], 0)} shares → {ratio_text}",
    ]


def _trend_rs(q: QuantSnapshot) -> str:
    lv, m = q.levels, q.market
    if not lv:
        return "NOT_EVALUATED: trend_rs — no confirmed stock bars."
    lines = [
        f"stock {q.ticker}: close {fmt_price(lv['close'], m)} (O {fmt_price(lv['open'], m)} "
        f"H {fmt_price(lv['high'], m)} L {fmt_price(lv['low'], m)}; signal-day volume "
        f"{_num(lv['volume'], 0)}, provisional)",
        f"SMA20 {_num(lv['sma20'])} | SMA50 {_num(lv['sma50'])} | SMA200 {_num(lv['sma200'])} | "
        f"EMA10 {_num(lv['ema10'])}",
        f"ATR14 {_num(lv['atr14'])} | 20-session high (incl. today) "
        f"{fmt_price(lv['hh20_incl'], m)} | 250-session high {fmt_price(lv['hh250'], m)} "
        f"({_atr_above_close(lv)} ATR above the close) | "
        f"10-session low {fmt_price(lv['ll10'], m)}",
        f"range10 {_num(lv['range10_atr'])} ATR | close vs EMA10 {_num(lv['ext_ema10_atr'])} ATR | "
        f"CLV {_num(lv['clv'])} | RSI14 {_num(lv['rsi14'])}",
        f"returns: 5d {_pct(lv['ret_5'])} | 20d {_pct(lv['ret_20'])} | 60d {_pct(lv['ret_60'])}",
        f"ADV20 (sessions D−20..D−1): value {_num(lv['adv20_value'], 0)}, "
        f"shares {_num(lv['adv20_shares'], 0)}",
        *_volume_lines(q.volume_profile),
    ]
    r = q.rs
    if not r:
        lines.append("NOT_EVALUATED: relative strength — the data checks did not pass.")
    else:
        lines.append(
            f"RS vs {q.data.index_symbol}: rel5 {_pct(r['rel5'])} | rel20 {_pct(r['rel20'])} | "
            f"rel60 {_pct(r['rel60'])} | rs_line {_num(r['rs_line'], 4)} vs SMA "
            f"{_num(r['rs_sma'], 4)} → {r['state']}"
        )
    return "\n".join(lines)


def _invalidation_line(s: Mapping[str, Any], m: str, levels: Mapping[str, Any] | None) -> str:
    """The setup's after-the-fill invalidation rule and the signal close's ATR distance to it."""
    inv = s["invalidation"]
    if inv is None:
        return "  invalidation: none for this setup"
    lv = levels or {}
    close, atr = lv.get("close"), lv.get("atr14")
    head = (f"  invalidation: after the fill, a close below {fmt_price(inv, m)} exits at the "
            "next open")
    if (close is None or atr is None or not math.isfinite(close) or not math.isfinite(atr)
            or atr <= 0):
        return f"{head} (signal close {fmt_price(close, m)}, distance n/a)"
    d = (close - float(inv)) / atr
    side = "above" if d >= 0 else "below"
    return f"{head} (signal close {fmt_price(close, m)}, {abs(d):.2f} ATR {side} it)"


def scanner_conditions(kind: str) -> str:
    """What every candidate of this setup kind passed, from the scanner's ``RULES`` values.

    The words follow ``setups.detect_breakout`` / ``detect_pullback``; ``""`` for a kind the
    scanner does not detect.
    """
    r = RULES
    not_weak = "relative strength not WEAK (STRONG under a RESTRICTED regime)"
    if kind == C.SETUP_BREAKOUT:
        return (
            "close above SMA50 above SMA200 and a rising SMA50; the 20-session high (incl. "
            f"today) at most {r.bo_near_high_atr:g} ATR above the close; range10 at most "
            f"{r.bo_range10_atr_max:g} ATR; close at most {r.bo_ext_ema10_atr_max:g} ATR above "
            f"EMA10; close at least {r.bo_min_frac_52w_high:g} of the 250-session high; "
            f"{not_weak}; no rejection day"
        )
    if kind == C.SETUP_PULLBACK:
        depth_lo, depth_hi = r.pb_depth_atr
        rsi_lo, rsi_hi = r.pb_rsi14
        return (
            "SMA20 above SMA50 above SMA200 and a rising SMA50; a "
            f"{r.pb_high_window}-session high set 2 to {r.pb_recent_high_lookback - 1} sessions "
            f"ago; close {depth_lo:g} to {depth_hi:g} ATR below the {r.pb_recent_high_lookback}"
            "-session high; close at or above SMA50 and a low of the last two sessions at most "
            f"{r.pb_ma_touch_atr:g} ATR above the higher of EMA10 and SMA20; average volume "
            "after that high, before the signal session, at most ADV20 shares; "
            f"RSI14 {rsi_lo} to {rsi_hi}; {not_weak}"
        )
    return ""


def _finite(x: Any) -> float:
    """``x`` as a float, NaN when it is missing or not a number (a comparison with it is false)."""
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def _score_terms(s: Mapping[str, Any], levels: Mapping[str, Any] | None) -> tuple:
    ev = s["evidence"]
    return setup_score_terms(
        rs=ev.get("rs_state"),
        gate=ev.get("regime_gate"),
        range10_atr=_finite(ev.get("range10_atr")),
        ext_ema10_atr=_finite(ev.get("ext_ema10_atr")),
        close=_finite(ev.get("close")),
        hh250=_finite((levels or {}).get("hh250")),
    )


def _term_text(label: str, value: int) -> str:
    return f"{label} {value}" if label == "base" else f"{label} {value:+d}"


def _score_terms_line(s: Mapping[str, Any], levels: Mapping[str, Any] | None) -> str:
    """``  score terms: base 50, gate OPEN +10, ... = 80`` from the setup's evidence."""
    terms = _score_terms(s, levels)
    total = sum(value for _, value in terms)
    shown = ", ".join(_term_text(label, value) for label, value in terms)
    clamp = ", capped at 100" if total > 100 else ", floored at 0" if total < 0 else ""
    return f"  score terms: {shown} = {total}{clamp}"


def scanner_guarantees_term(label: str, kind: str, gate: str | None) -> bool:
    """Whether every candidate the scanner passes as ``kind`` under ``gate`` earns this term.

    The base always; the range10 term for a BREAKOUT (the scanner's own range10 bound is the
    term's); relative strength STRONG under a RESTRICTED gate (the scanner's not-WEAK rule
    asks STRONG there); the 250-session-high term only when the scanner's own floor already
    reaches it. The gate term and the extension penalty are never guaranteed.
    """
    r = RULES
    if label == "base":
        return True
    if label == f"range10 at most {r.bo_range10_atr_max:g} ATR":
        return kind == C.SETUP_BREAKOUT
    if label == f"relative strength {C.RS_STRONG}":
        return gate == C.GATE_RESTRICTED
    if label == f"within {r.setup_score_near_high_frac:.0%} of the 250-session high":
        return kind == C.SETUP_BREAKOUT and (
            r.bo_min_frac_52w_high >= 1 - r.setup_score_near_high_frac
        )
    return False


def _score_split_lines(
    s: Mapping[str, Any], levels: Mapping[str, Any] | None, index_symbol: str | None
) -> list[str]:
    """The score terms every candidate of this kind earns, the stock's own terms beyond the
    scanner, and the market-regime term (the gate of the ticker's benchmark index is the same for
    every candidate on that index that night: not a scanner condition, not this stock's evidence
    either)."""
    gate = s["evidence"].get("regime_gate")
    index = index_symbol or "index"
    earned, own, market = [], [], []
    for label, value in _score_terms(s, levels):
        if scanner_guarantees_term(label, s["kind"], gate):
            earned.append(_term_text(label, value))
        elif label == f"gate {C.GATE_OPEN}":
            market.append(_term_text(label, value))
        else:
            own.append(_term_text(label, value))
    return [
        f"  score terms every {s['kind']} candidate earns (not evidence): "
        + (", ".join(earned) or "none"),
        "  score terms beyond the scanner, this stock's own (evidence for this one): "
        + (", ".join(own) or "none"),
        f"  score term from tonight's {index} regime (the same for every candidate on {index} "
        "tonight; not a scanner condition): " + (", ".join(market) or "none"),
    ]


def _fixed(x: Any, places: int) -> str:
    v = _finite(x)
    return "n/a" if not math.isfinite(v) else f"{v:.{places}f}"


def scanner_headroom(s: Mapping[str, Any]) -> str:
    """How far inside each scanner limit this setup's values sit, from its evidence and
    ``RULES`` (``""`` for a kind the scanner does not detect)."""
    r, ev = RULES, s["evidence"]
    if s["kind"] == C.SETUP_BREAKOUT:
        return (
            f"range10 {_fixed(ev.get('range10_atr'), 2)} ATR (limit {r.bo_range10_atr_max:g}); "
            f"close {_fixed(ev.get('ext_ema10_atr'), 2)} ATR above EMA10 "
            f"(limit {r.bo_ext_ema10_atr_max:g}); 20-session high "
            f"{_fixed(ev.get('near_high_atr'), 2)} ATR above the close "
            f"(limit {r.bo_near_high_atr:g}); close at {_fixed(ev.get('frac_52w'), 2)} of the "
            f"250-session high (floor {r.bo_min_frac_52w_high:g})"
        )
    if s["kind"] == C.SETUP_PULLBACK:
        depth_lo, depth_hi = r.pb_depth_atr
        rsi_lo, rsi_hi = r.pb_rsi14
        vol, adv = _finite(ev.get("pullback_volume")), _finite(ev.get("adv20_shares"))
        ratio = vol / adv if math.isfinite(vol) and math.isfinite(adv) and adv > 0 else math.nan
        return (
            f"close {_fixed(ev.get('depth_atr'), 2)} ATR below the {r.pb_recent_high_lookback}"
            f"-session high (range {depth_lo:g} to {depth_hi:g}); RSI14 "
            f"{_fixed(ev.get('rsi14'), 1)} (range {rsi_lo} to {rsi_hi}); volume after the high "
            f"{_fixed(ratio, 2)}× ADV20 shares (limit 1.00)"
        )
    return ""


def _setup_lines(
    s: Mapping[str, Any], m: str, levels: Mapping[str, Any] | None, index_symbol: str | None
) -> list[str]:
    entries = "; ".join(
        f"{e['label']} {e['kind']} trigger {fmt_price(e['trigger'], m)} / "
        f"limit {fmt_price(e['limit'], m)}"
        for e in s["entries"]
    )
    stops = "; ".join(
        f"{x['label']} {fmt_price(x['price'], m)} (from low {fmt_price(x['level'], m)})"
        for x in s["structure_stops"]
    )
    evidence = ", ".join(f"{k}={_value(v)}" for k, v in s["evidence"].items())
    conditions = scanner_conditions(s["kind"])
    return [
        f"{s['setup_id']} {s['kind']} — time stop {s['time_stop']} sessions; "
        f"setup score {s['score']}",
        _score_terms_line(s, levels),
        *_score_split_lines(s, levels, index_symbol),
        f"  entries: {entries}",
        f"  structure stops: {stops or 'none'}",
        _invalidation_line(s, m, levels),
        *(
            [
                f"  every {s['kind']} candidate passed (scanner conditions: passing them is not "
                f"evidence for this one; how far inside a threshold a value sits can be): "
                f"{conditions}",
                f"  how far inside the scanner limits (evidence): {scanner_headroom(s)}",
            ]
            if conditions
            else []
        ),
        f"  values the scanner and the score read: {evidence}",
    ]


def _setups(q: QuantSnapshot) -> str:
    if q.setups is None:
        return "NOT_EVALUATED: setups — the data checks did not pass, so no setup detection ran."
    lines: list[str] = []
    if not q.setups:
        lines.append("NO_SETUP: no breakout or pullback setup was detected.")
    for s in q.setups:
        lines += _setup_lines(s, q.market, q.levels, getattr(q.data, "index_symbol", None))
    for kind in C.SETUP_KINDS:
        if kind in q.rejected_setups:
            lines.append(f"not detected {kind}: " + ", ".join(q.rejected_setups[kind]))
    return "\n".join(lines)


def _brackets(q: QuantSnapshot) -> str:
    m = q.market
    if q.menu is None:
        return "NOT_EVALUATED: brackets — no setup detection ran, so no menu was built."
    lines: list[str] = []
    if not q.menu:
        lines.append("NO_VALID_BRACKET: no candidate passed the risk gate")
    else:
        lines += [BRACKET_TABLE_HEADER, BRACKET_TABLE_RULE]
        lines += [render_bracket_row(b, market=m, flags=_row_flags(q, b)) for b in q.menu]
    lines.append(f"candidates: {len(q.candidates)} evaluated, {len(q.menu)} on the menu")
    for c in q.candidates:
        if c["codes"]:
            lines.append(
                f"- not offered: {c['setup_id']} {c['entry_label']} stop "
                f"{fmt_price(c['stop'], m)} ({c['stop_basis']}) — {', '.join(c['codes'])}"
            )
    return "\n".join(lines)


def _events(q: QuantSnapshot) -> str:
    lines = _markers(q, ("earnings",))
    for e in q.events:
        blocking = "blocking" if e["blocking"] else "not blocking"
        lines.append(
            f"- {e['kind']} ({e['confidence']}, {e['source']}): event date {e['date_local']}; "
            f"reaction date {e['reaction_date']}; {blocking}"
        )
    if not q.events:
        lines.append("no blocking events found")
    for ts in sorted(q.exit_before_by_ts, key=int):
        eb = q.exit_before_by_ts[ts]
        when = f"{eb['exit_before']} ({eb['reason']})" if eb["exit_before"] else "none"
        lines.append(f"exit_before for a {ts}-session time stop: {when}")
    if q.earnings_unknown:
        lines.append(
            f"{C.EARNINGS_DATE_UNKNOWN}: the next earnings date could not be estimated; "
            "the tier is reduced (this never blocks)."
        )
    if q.event_too_close:
        lines.append(
            f"{C.EVENT_TOO_CLOSE}: a blocking event leaves fewer than {RULES.min_hold_sessions} "
            "sessions before exit_before."
        )
    return "\n".join(lines)


def _kr_flow(q: QuantSnapshot) -> str:
    if q.market != C.MARKET_KR:
        return NOT_APPLICABLE_US
    lines = _markers(q, ("kr_flow",))
    fl = q.kr.flow if q.kr else None
    if fl:
        lines.append(
            f"investor flow (net shares / ADV20 shares): foreign f1 {fl['f1']:+.4f}, "
            f"f5 {fl['f5']:+.4f}, f20 {fl['f20']:+.4f}; institution i1 {fl['i1']:+.4f}, "
            f"i5 {fl['i5']:+.4f}, i20 {fl['i20']:+.4f}"
        )
        d_row = "present" if fl["d_row_present"] else "missing"
        lines.append(
            f"foreign buying streak: {fl['foreign_streak']} sessions; label {fl['label']}; "
            f"signal-day row: {d_row}"
        )
    elif not lines:
        lines.append("no investor-flow rows")
    if C.SIGNAL_DAY_FLOW_MISSING in q.warnings:
        lines.append(f"{C.SIGNAL_DAY_FLOW_MISSING}: Naver trend has no signal-day row yet.")
    lines.append("Flows are evidence only; they never gate a trade.")
    return "\n".join(lines)


def _kr_status(q: QuantSnapshot) -> str:
    if q.market != C.MARKET_KR:
        return NOT_APPLICABLE_US
    k, m = q.kr, q.market
    lim = q.limits or {}
    lines = _markers(q, ("kr_quote", "kr_notices"))
    lines += [
        f"halted (quote status): {_yes(k.halted)}; halt notice: {_yes(k.halt_notice)}",
        f"unsupported instrument (ETF/ETN/SPAC/preferred): {_yes(k.unsupported_instrument)}",
        f"after-market price: {fmt_price(k.after_market_price, m)} "
        f"(local traded at {k.local_traded_at or 'n/a'})",
        _crosscheck_line(q),
        f"day-1 price limits: {fmt_price(lim.get('day1_lower'), m)} – "
        f"{fmt_price(lim.get('day1_upper'), m)}; limit-locked: {_yes(lim.get('locked'))}",
        f"surge proxy (ret5 ≥ 60% or ret15 ≥ 100%): {_yes(q.surge_proxy)}",
        "active exchange designations: " + (", ".join(k.active_designations) or "none"),
        f"caution designation (투자주의/지정예고): {_yes(k.warn_designation)}",
        f"reference-price event in the holding window: {_yes(k.ref_price_in_window)}",
    ]
    if k.notices:
        lines.append("exchange notices (30-day window, newest first):")
        lines += [f"- {n['datetime']} [{n['class']}] {_title(n['title'])}" for n in k.notices]
    else:
        lines.append("exchange notices (30-day window): none")
    return "\n".join(lines)


def _disclosures(q: QuantSnapshot) -> str:
    if q.market != C.MARKET_KR:
        return NOT_APPLICABLE_US
    k = q.kr
    lines = _markers(q, ("dart",))
    lines += [
        f"landmine filings within {RULES.landmine_window_days} days: "
        + ("; ".join(map(_title, k.landmine_recent)) or "none"),
        f"corporate-action decisions within {RULES.corp_action_window_days} days: "
        + ("; ".join(map(_title, k.corp_action_recent)) or "none"),
        "active long-term designations: " + (", ".join(k.long_term_designations) or "none"),
    ]
    if k.classified_filings:
        lines.append("classified filings (60 days, newest first):")
        lines += [f"- {f['date']} {f['class']} {_title(f['title'])}"
                  for f in k.classified_filings]
    else:
        lines.append("classified filings (60 days): none")
    return "\n".join(lines)


# The entry field a same-level retry compares, which is also its word in the block.
_ENTRY_LEVEL = {C.ENTRY_BUY_STOP_LIMIT: "trigger", C.ENTRY_LIMIT: "limit"}
_SAME_LEVEL_HEADER = (
    "SAME-LEVEL RETRIES (code-computed: this ticker and variant, the same setup kind with an "
    "entry level within {atr} ATR of tonight's, signal sessions in the last {sessions} weekdays; "
    "only plans with a scored bracket are listed -- entered, shadow, or a NO_TRADE scored as a "
    "counterfactual -- so gate refusals, degraded refusals and REVIEWs are not; outcomes only "
    "of plans that were taken, never counterfactuals; each row names its own entry level, "
    "tonight's are in the setup's parentheses):"
)


def _finite_level(row: Mapping[str, Any]) -> float | None:
    """The row's ``level`` as a finite float, else ``None`` (missing, a bool, text, NaN, an
    infinity, or an int too large for a float)."""
    level = row.get("level")
    if isinstance(level, bool) or not isinstance(level, (int, float)):
        return None
    try:
        value = float(level)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _retry_matches(row: Mapping[str, Any], kind: str, entries: Sequence[Mapping[str, Any]],
                   band: float) -> bool:
    """Same setup kind, and an entry of the row's entry kind whose level is within ``band`` of
    the row's (a non-finite band, or a level that is not a finite number, matches nothing)."""
    level = _finite_level(row)
    if row.get("setup") != kind or not math.isfinite(band) or level is None:
        return False
    return any(
        row.get("entry_kind") == e["kind"]
        and abs(level - _finite(e[_ENTRY_LEVEL[e["kind"]]])) <= band
        for e in entries
    )


def _retry_level(row: Mapping[str, Any], market: str) -> str:
    """``at {trigger|limit} {price}``: the row's own entry level under the setup line's word for
    its entry kind (a level that is not a finite number renders ``n/a``, never a raise)."""
    kind = row.get("entry_kind")
    word = _ENTRY_LEVEL.get(kind, "level") if isinstance(kind, str) else "level"
    level = _finite_level(row)
    try:
        price = "n/a" if level is None else fmt_price(level, market)
    except (ArithmeticError, ValueError):   # a finite level beyond the KR tick decimal
        price = "n/a"
    return f"at {word} {price}"


def _retry_item(row: Mapping[str, Any], market: str) -> str:
    """``{date} {ENTER|SHADOW|NO_TRADE} ({decided_by}[: codes]) {bracket} at {word} {level}``
    plus, for a taken plan, its result by tonight (settled, void or pending)."""
    label = C.EVAL_SHADOW if row.get("shadow") else str(row.get("action"))
    codes = ", ".join(str(code) for code in row.get("reason_codes") or ())
    who = f"{row.get('decided_by')}: {codes}" if codes else str(row.get("decided_by"))
    item = (f"{row.get('signal_date')} {label} ({who}) {row.get('bracket_id')} "
            f"{_retry_level(row, market)}")
    if label not in (C.EVAL_ENTER, C.EVAL_SHADOW):
        return item
    out = row.get("outcome") or {}
    if out.get("status") == C.SIM_SETTLED:
        return (f"{item} {out.get('exit_class')} {out.get('r')} in "
                f"{out.get('sessions_held')} sessions")
    if out.get("status") == C.SIM_VOID:
        return f"{item} void"
    return f"{item} pending"


def same_level_retries(q: QuantSnapshot, prior_plans: Sequence[Mapping[str, Any]]) -> str | None:
    """The same-level retry block of the track-record section (design §5.5); None without a
    setup. ``prior_plans`` are ``store.prior_entry_plans`` rows, newest first."""
    if not q.setups:
        return None
    band = SAME_LEVEL_TRIGGER_ATR * _finite((q.levels or {}).get("atr14"))
    lines = [_SAME_LEVEL_HEADER.format(atr=SAME_LEVEL_TRIGGER_ATR,
                                       sessions=SAME_LEVEL_LOOKBACK_SESSIONS)]
    for s in q.setups:
        entries = "; ".join(
            f"{e['label']} {_ENTRY_LEVEL[e['kind']]} "
            f"{fmt_price(e[_ENTRY_LEVEL[e['kind']]], q.market)}"
            for e in s["entries"]
        )
        items = [_retry_item(row, q.market) for row in prior_plans
                 if _retry_matches(row, s["kind"], s["entries"], band)]
        lines.append(f"- {s['setup_id']} {s['kind']} (tonight: {entries}): "
                     + ("; ".join(items) if items else "none"))
    return "\n".join(lines)


def render_brief(
    q: QuantSnapshot, *, prior_plans: Sequence[Mapping[str, Any]] = ()
) -> dict[str, str]:
    """Exactly the twelve ``C.BRIEF_SECTIONS`` keys, each a non-empty deterministic text; the
    track record ends with the same-level retry block when there is a setup."""
    track_record = q.track_record or "(no settled swing plans yet)"
    retries = same_level_retries(q, prior_plans)
    if retries is not None:
        track_record += "\n" + retries
    out = {
        "header": _header(q),
        "data_status": _data_status(q),
        "regime": _regime(q),
        "trend_rs": _trend_rs(q),
        "setups": _setups(q),
        "brackets": _brackets(q),
        "events": _events(q),
        "kr_flow": _kr_flow(q),
        "kr_status": _kr_status(q),
        "disclosures": _disclosures(q),
        "manage": NOT_APPLICABLE_ENTRY_MANAGE,
        "track_record": track_record,
    }
    return {name: out[name] for name in C.BRIEF_SECTIONS}
