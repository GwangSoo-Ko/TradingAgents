"""Swing reports (spec §6.1): the full report tree, the role/model header and the state log.

Path grammar: ``<swing_root>/reports/<SAFE_TICKER>_<YYYYmmdd_HHMMSS>_<entry|manage>/complete_report.md``
(stamp in KST). A directory that already exists is never reused: the stamp moves on one
second at a time. Headings are fixed English and no line carries a ``Rating:`` label, so
nothing in a swing report reads like a long-term decision. Without a label the long-term reader
takes a text that names exactly one five-tier word as that rating (a manage EXIT's "sell 100%"
read as Sell), so every report file ends with ``TIER_WORDS_LINE``, which names all five and
carries no label (spec §5.6 step 8, final review F6). ``write_swing_report_tree`` writes the
full §6.1 tree (present sections only; a manage run writes ``4_manage/precheck.md`` and
``5_decision/manage.md``) and ``write_state_log`` the best-effort JSON state log;
``write_minimal_report`` keeps the P0 title/decision/reason-table form.

From P2 on, model prose (every ``*_report``, the debate sides, the plan's **Thesis**) and fetched
titles reach these files, so every section text and the header pass through
``neutralize_report_text`` before they are written (rulings R-55, P4A R-20): text UTF-8 cannot
encode becomes U+FFFD, every ``str.splitlines`` boundary becomes ``\n``, other control
characters are dropped, a label value anywhere in a line that the long-term reader would take as
a tier word (``rating: Buy`` in mid-line, after a dash, in fullwidth) is wrapped in backticks
(again in the reader's NFKC form while a wrap makes another one visible there, final review M1),
the long-term plan token loses its underscores and a line that would open with a rating label
-- read as the long-term rating reader reads it, in NFKC form -- is quoted with ``"> "``. So
every report file reads ``REVIEW`` through all three long-term reader passes (a label opening
its own line, a label anywhere, a single tier word). Code-written text contains none of these
and is left unchanged. The JSON state logs keep the raw prose (no rating reader reads them).
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from tradingagents.agents.rating import RATINGS_5_TIER
from tradingagents.dataflows.symbols import safe_ticker_component
from tradingagents.swing import contract as C, output
from tradingagents.swing.quant import sessions
from tradingagents.swing.quant.brief import fmt_price, render_kr_bars_report
from tradingagents.swing.quant.manage import existing_exit_before
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.reason_text import reason_table_markdown

REPORTS_DIRNAME = "reports"
REPORT_FILENAME = "complete_report.md"
REPORT_TITLE = "# Swing Trading Report: {label} — {mode} {signal_date}"
_STAMP_FORMAT = "%Y%m%d_%H%M%S"
_MAX_DIR_TRIES = 60
# Suffixes a backtest cell's report directory may take (spec §6.6; ruling R-47)
BACKTEST_REPORT_MAX_SUFFIX = 1000
QUOTE_PREFIX = "> "
# A line that opens with a rating label: the shape of P1's NO_RATING_RE and the long-term
# rating reader, matched inside one line ([^\S\n] is whitespace other than a newline), so the
# label line itself is quoted and a blank line before it is not.
RATING_LABEL_LINE_RE = re.compile(r"(?im)^(?=(?:[^\S\n]|[*_#])*(?:\w+[^\S\n]+)?rating\b)")
_SPACED_PLAN_TOKEN = output.GUARD_LONG_TERM_PLAN_TOKEN.replace("_", " ")
# Every str.splitlines() boundary (output.GUARD_LINE_BREAKERS plus VT, FF and FS/GS/RS), "\r\n"
# first so it stays one break; the other C0 controls and DEL are dropped (tab is kept).
_LINE_BOUNDARY_RE = re.compile("\r\n|[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
_CONTROL_RE = re.compile("[\x00-\x08\x0e-\x1b\x1f\x7f]")
# The last line of every swing report file: it names all five long-term tier words, so the
# long-term reader's single-word fallback never returns one, and it holds no label (no "rating"
# word at all), so no label reader matches it (final review F6).
TIER_WORDS_LINE = ("_Long-term decision tiers (Buy, Overweight, Hold, Underweight, Sell) do not "
                   "apply to a swing report._")
# The long-term reader's label-anywhere pattern (agents/rating.py ``_RATING_LABEL_RE``), copied
# and never imported: a rename of an upstream private name must not stop every swing run. A
# drift test compares the pattern and the flags (ruling R-20).
LABEL_ANYWHERE_RE = re.compile(
    r"(?<![a-z])rating\b[^:\-\u2010-\u2015]*[:\-\u2010-\u2015][\s*]*(\w+)", re.IGNORECASE
)
_TIER_WORDS = frozenset(word.lower() for word in RATINGS_5_TIER)


def _tier_label(line: str) -> re.Match | None:
    """The first label in ``line`` whose value the long-term reader takes as a tier word."""
    return next((m for m in LABEL_ANYWHERE_RE.finditer(line)
                 if m.group(1).lower() in _TIER_WORDS), None)


def _defuse_labels(line: str) -> str:
    """``line`` with every label value that is a tier word wrapped in backticks, leftmost first:
    after the separator the reader skips only whitespace and ``*`` before the word, so a
    backtick leaves no label for any reader pass (ruling R-20)."""
    match = _tier_label(line)
    while match is not None:
        start, end = match.span(1)
        line = f"{line[:start]}`{line[start:end]}`{line[end:]}"
        match = _tier_label(line)
    return line


def _reader_form(line: str) -> str:
    """A line as the long-term rating reader sees it (``extract_rating`` reads NFKC text) when
    that form would open with a rating label, carry a tier-word label anywhere or carry the
    plan token; else the line as is."""
    norm = unicodedata.normalize("NFKC", line)
    if norm != line and (RATING_LABEL_LINE_RE.match(norm) or _tier_label(norm)
                         or output.GUARD_LONG_TERM_PLAN_TOKEN in norm):
        return norm
    return line


def _defuse_line(line: str) -> str:
    """``_defuse_labels`` as a fixpoint over the reader's form (final review M1): wrapping a
    tier word can change how NFKC composes the line (a combining mark after the word composed
    into it, "Buy" + U+0301, and no longer does after the backtick), so the reader's NFKC form
    may then show a label the line did not. While it does, the line takes that form and is
    defused again. A line in NFKC form keeps it when backticks go in, so this ends after at
    most one switch."""
    line = _defuse_labels(_reader_form(line))
    norm = _reader_form(line)
    while norm != line:
        line = _defuse_labels(norm)
        norm = _reader_form(line)
    return line


def neutralize_report_text(text: str) -> str:
    """Model prose and fetched titles as display text that no rating or plan reader can parse.

    1. text UTF-8 cannot encode (a lone surrogate) becomes U+FFFD, so the write never raises;
    2. every ``str.splitlines`` boundary becomes ``"\n"`` and the other control characters
       are dropped;
    3. a line whose NFKC form (fullwidth, mathematical letters) would open with a rating label,
       carries a tier-word label anywhere or carries the plan token is written in that form,
       so the later steps see what the long-term reader sees, and every label value in it that
       is a tier word is wrapped in backticks (``Rating: `Buy```), so no label pass reads it;
       when the wrapping changes the line's NFKC form so that it shows such a label (a
       combining mark after a tier word), the line takes that form and is wrapped again;
    4. the long-term plan token becomes the same words with spaces;
    5. a line that would open with a rating label gets the prefix ``QUOTE_PREFIX``.
    """
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    text = _CONTROL_RE.sub("", _LINE_BOUNDARY_RE.sub("\n", text))
    text = "\n".join(_defuse_line(line) for line in text.split("\n"))
    text = text.replace(output.GUARD_LONG_TERM_PLAN_TOKEN, _SPACED_PLAN_TOKEN)
    return RATING_LABEL_LINE_RE.sub(QUOTE_PREFIX, text)


def _with_tier_words(text: str) -> str:
    """``text`` (ending in a newline) with ``TIER_WORDS_LINE`` as its last line."""
    return f"{text}\n{TIER_WORDS_LINE}\n"


def report_label(ticker: str, company: str | None) -> str:
    return f"{company} ({ticker})" if company else ticker


def report_dir_for(swing_root: Path, ticker: str, mode: str, now: datetime) -> Path:
    """Create and return a new report directory; never an existing one."""
    if mode not in C.MODES:
        raise ValueError(f"reports exist for {C.MODES}, not {mode!r}")
    safe = safe_ticker_component(ticker)
    parent = Path(swing_root) / REPORTS_DIRNAME
    parent.mkdir(parents=True, exist_ok=True)
    moment = now.astimezone(sessions.KST)
    for _ in range(_MAX_DIR_TRIES):
        stamp = moment.strftime(_STAMP_FORMAT)
        candidate = parent / f"{safe}_{stamp}_{mode}"
        try:
            candidate.mkdir(exist_ok=False)
        except FileExistsError:
            moment += timedelta(seconds=1)
            continue
        return candidate
    raise RuntimeError(f"no free report directory for {safe} {mode} near {now.isoformat()}")


def backtest_report_dir(run_dir: Path, ticker: str, trade_date: str, variant: str) -> Path:
    """Create and return ``<run_dir>/reports/<SAFE_TICKER>_<trade_date>_<variant>/`` (spec
    §6.6; ruling R-47): one directory per backtest cell, named without the clock, never an
    existing one -- the orphan of a cell interrupted after its report and before its store
    record gives the next free ``-2`` … ``-BACKTEST_REPORT_MAX_SUFFIX`` suffix."""
    safe = safe_ticker_component(ticker)
    parent = Path(run_dir) / REPORTS_DIRNAME
    parent.mkdir(parents=True, exist_ok=True)
    stem = f"{safe}_{trade_date}_{variant}"
    for n in range(1, BACKTEST_REPORT_MAX_SUFFIX + 1):
        candidate = parent / (stem if n == 1 else f"{stem}-{n}")
        try:
            candidate.mkdir(exist_ok=False)
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"no free backtest report directory for {stem}")


def write_minimal_report(*, swing_root: Path, ticker: str, company: str | None, mode: str,
                         signal_date: str, payload: Mapping[str, Any], now: datetime,
                         note: str | None = None, report_dir: Path | None = None) -> Path:
    """Write ``complete_report.md`` for one entry/manage result and return its path: in
    ``report_dir`` when given (a backtest cell), else in a new ``report_dir_for`` directory."""
    directory = (report_dir if report_dir is not None
                 else report_dir_for(swing_root, ticker, mode, now))
    degraded = "yes" if payload["degraded"] else "no"
    action = payload["action"]
    decided_by = payload["decided_by"]
    plan_id = payload["plan_id"]
    lines = [
        REPORT_TITLE.format(label=report_label(ticker, company), mode=mode,
                            signal_date=signal_date),
        "",
        f"**Swing Decision**: {action} (decided by {decided_by}; degraded: {degraded})",
        "",
        f"**Plan ID**: {plan_id}",
    ]
    if note:
        lines += ["", f"**Note**: {note}"]
    lines += [
        "",
        "**Reason Codes**",
        "",
        reason_table_markdown(list(payload.get("reason_codes") or [])).rstrip("\n"),
        "",
        "**Warnings**",
        "",
        reason_table_markdown(list(payload.get("warnings") or [])).rstrip("\n"),
    ]
    path = directory / REPORT_FILENAME
    path.write_text(_with_tier_words("\n".join(lines) + "\n"), encoding="utf-8")
    return path


STATE_LOGS_DIRNAME = "state_logs"
SWING_ROLE_ORDER = (
    C.ROLE_SETUP,
    C.ROLE_CATALYST,
    C.ROLE_SENTIMENT,
    C.ROLE_ADVOCATE,
    C.ROLE_SKEPTIC,
    C.ROLE_TRADER,
    C.ROLE_CRITIC,
    C.ROLE_PM,
    C.ROLE_MANAGE_CATALYST,
    C.ROLE_REVIEWER,
    C.ROLE_REFLECTOR,
)
STATE_LOG_MAX_SUFFIX = 1000


def build_swing_report_header(
    ticker: str, cfg: Mapping[str, Any], *, company: str | None, mode: str, signal_date: str
) -> str:
    """Title plus the swing role/model table, built here (never from ``cli.report_meta``)."""
    rows = ["| Role | Provider | Model | Effort |", "|---|---|---|---|"]
    role_models = cfg.get("role_models") or {}
    for role in SWING_ROLE_ORDER:
        spec = role_models.get(role) if role in C.SWING_DEEP_ROLES else None
        if spec:
            provider, model, effort = (
                spec.get("provider"),
                spec.get("model"),
                spec.get("anthropic_effort"),
            )
        else:
            provider, model, effort = (
                cfg.get("llm_provider"),
                cfg.get("quick_think_llm"),
                cfg.get("anthropic_effort"),
            )
        rows.append(f"| {role} | {provider or '—'} | {model or '—'} | {effort or '—'} |")
    title = REPORT_TITLE.format(
        label=report_label(ticker, company), mode=mode, signal_date=signal_date
    )
    return title + "\n\n" + "\n".join(rows) + "\n"


def _codes_block(title: str, codes: list) -> str:
    return f"**{title}**\n\n{reason_table_markdown(codes)}\n"


def _sections(final_state: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(relative path, markdown) for every present section, in §6.1 tree order."""
    if final_state.get("swing_mode") == C.MODE_MANAGE:
        return [(path, neutralize_report_text(text)) for path, text in _manage_sections(final_state)]
    out: list[tuple[str, str]] = []
    brief = final_state.get("swing_brief") or {}
    if brief:
        body = "\n".join(
            f"### {name}\n\n{brief[name]}\n" for name in C.BRIEF_SECTIONS if name in brief
        )
        out.append(("1_quant/brief.md", f"## Quant Brief\n\n{body}"))
    kr_bars = _kr_bars_report(final_state)
    if kr_bars is not None:
        out.append(("1_quant/kr_bars.md", kr_bars))
    pregate = final_state.get("swing_pregate") or {}
    if pregate:
        flags = ", ".join(
            f"{k}={'yes' if v else 'no'}" for k, v in sorted((pregate.get("flags") or {}).items())
        )
        out.append(
            (
                "1_quant/pregate.md",
                f"## Pre-Gate\n\nPassed: {'yes' if pregate.get('passed') else 'no'} (degraded: "
                f"{'yes' if pregate.get('degraded') else 'no'})\n\n"
                + _codes_block("Reason Codes", list(pregate.get("codes") or []))
                + "\n"
                + _codes_block("Warnings", list(pregate.get("warnings") or []))
                + f"\nTier flags: {flags or 'none'}\n",
            )
        )
    debate = final_state.get("swing_debate") or {}
    gate = final_state.get("swing_gate") or {}
    texts = (
        ("2_analysts/setup.md", "Setup Analyst", final_state.get("swing_setup_report")),
        (
            "2_analysts/catalyst_flow.md",
            "Catalyst & Flow Analyst",
            final_state.get("swing_catalyst_report"),
        ),
        ("2_analysts/sentiment.md", "Sentiment Analyst", final_state.get("sentiment_report")),
        ("3_debate/advocate.md", "Long Advocate", debate.get("advocate")),
        ("3_debate/skeptic.md", "No-Trade Skeptic", debate.get("skeptic")),
        ("4_trade/trader.md", "Trader", final_state.get("swing_trader_report")),
    )
    out += [(path, f"## {title}\n\n{text}\n") for path, title, text in texts if text]
    if gate:
        out.append(
            (
                "4_trade/risk_gate.md",
                f"## Risk Gate\n\nBracket: {gate.get('bracket_id') or '(none)'}; passed: "
                f"{'yes' if gate.get('passed') else 'no'}\n\n"
                + _codes_block("Reason Codes", list(gate.get("codes") or [])),
            )
        )
    for path, title, text in (
        ("4_trade/risk_critic.md", "Risk Critic", final_state.get("swing_critic_report")),
        (
            "5_decision/portfolio_manager.md",
            "Portfolio Manager",
            final_state.get("swing_pm_report"),
        ),
        ("5_decision/plan.md", "Decision", final_state.get("swing_final_md")),
    ):
        if text:
            out.append((path, f"## {title}\n\n{text}\n"))
    return [(path, neutralize_report_text(text)) for path, text in out]


def _plain(x: Any) -> str:
    """A fact as stored (R values are already rounded to 4 dp by ``quant.manage``); n/a for
    None."""
    return "n/a" if x is None else f"{x}"


def _px(x: Any, market: Any) -> str:
    """A price of the precheck file; ``n/a`` when the value or its market is missing."""
    return "n/a" if x is None or market not in C.MARKETS else fmt_price(x, market)


def _precheck_md(final_state: Mapping[str, Any]) -> str:
    """``4_manage/precheck.md``: the Pre-Check result and the facts behind it (R-36, R-38).

    Every value is read with ``.get`` (§6.1): a missing key renders ``n/a`` (an unreadable E0
    ``unknown``). A value of the wrong type can still raise; the state comes from the builder
    and the Pre-Check, never from input.
    """
    pre = final_state.get("swing_manage_precheck") or {}
    pos = final_state.get("swing_position") or {}
    facts = (final_state.get("swing_quant") or {}).get("manage")
    hits = list(pre.get("forced_hits") or [])
    lines = [
        "## Manage Pre-Check",
        "",
        f"Verified: {'yes' if pre.get('verified') is True else 'no'}; "
        f"forced: {pre.get('forced_by') or 'none'}",
        "",
        _codes_block("Reason Codes", list(pre.get("codes") or [])),
        _codes_block("Warnings", list(pre.get("warnings") or [])),
    ]
    try:
        found = existing_exit_before(pos)
        existing = found.isoformat() if found else "none"
    except (AttributeError, KeyError, TypeError, ValueError):
        existing = "unknown"  # E0 cannot be read (K20)
    lines.append(f"Exit before: {pre.get('exit_before') or 'none'} (existing: {existing})")
    kr = (final_state.get("swing_quant") or {}).get("kr")
    if isinstance(kr, Mapping) and kr.get("in_band") is False:  # F1 / C-3 (spec §3.2, §3.14)
        lines.append("Signal-bar price band: "
                     f"{', '.join(kr.get('out_of_band') or ()) or 'n/a'} outside the KRX daily "
                     "limits of the previous close; no price rule was evaluated")
    if not isinstance(facts, Mapping) or not facts or not pos:
        lines.append("Facts: (not evaluated)")
        return "\n".join(lines) + "\n"
    plan = pos.get("entry_plan") or {}
    market = plan.get("market")
    rules = plan.get("exit_rules") or {}
    inv = rules.get("invalidation_close_below")
    candidate = facts.get("event_candidate")
    kind = next((e.get("kind") for e in facts.get("events") or []
                 if isinstance(e, Mapping) and e.get("blocking")
                 and e.get("reaction_date") == candidate), None)
    lines += [
        f"Sessions held: {_plain(facts.get('sessions_held'))} of "
        f"{_plain(rules.get('time_stop_sessions'))} (book: {_plain(pos.get('sessions_held'))})",
        f"Close: {_px(facts.get('close'), market)}; stop: {_px(pos.get('current_stop'), market)}; "
        f"target: {_px((plan.get('target') or {}).get('price'), market)}; "
        f"invalidation: {_px(inv, market) if inv is not None else 'none'}",
        f"R: open {_plain(facts.get('open_r'))}, MFE {_plain(facts.get('mfe_r'))}, "
        f"MAE {_plain(facts.get('mae_r'))}, to target {_plain(facts.get('to_target_r'))}",
        f"Other forced conditions: {', '.join(hits[1:]) or 'none'}",
        f"Next blocking event in the holding window (ends {facts.get('window_end') or 'n/a'}): "
        + (f"{candidate} ({kind})" if candidate else "none"),
    ]
    return "\n".join(lines) + "\n"


def _kr_bars_report(final_state: Mapping[str, Any]) -> str | None:
    """The Naver KR bar check report (P-18): only when the run's snapshot has ``bars_path``."""
    kr = (final_state.get("swing_quant") or {}).get("kr") or {}
    if kr.get("bars_path") is None:
        return None
    return render_kr_bars_report(QuantSnapshot.from_state(final_state["swing_quant"]))


def _manage_sections(final_state: Mapping[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    kr_bars = _kr_bars_report(final_state)
    if kr_bars is not None:
        out.append(("4_manage/kr_bars.md", kr_bars))
    if final_state.get("swing_manage_precheck"):
        out.append(("4_manage/precheck.md", _precheck_md(final_state)))
    if final_state.get("swing_final_md"):
        out.append(("5_decision/manage.md", f"## Decision\n\n{final_state['swing_final_md']}\n"))
    return out


def write_swing_report_tree(
    final_state: Mapping[str, Any],
    *,
    swing_root: Path,
    ticker: str,
    company: str | None,
    mode: str,
    signal_date: str,
    now: datetime,
    cfg: Mapping[str, Any],
    report_dir: Path | None = None,
) -> Path:
    """§6.1 tree under a fresh report directory (``report_dir`` when given, a backtest cell's;
    else a new ``report_dir_for`` one); returns its ``complete_report.md``."""
    if report_dir is None:
        report_dir = report_dir_for(swing_root, ticker, mode, now)
    sections = _sections(final_state)
    for rel, text in sections:
        path = report_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_with_tier_words(text), encoding="utf-8")
    header = neutralize_report_text(  # the company label is a fetched name
        build_swing_report_header(ticker, cfg, company=company, mode=mode, signal_date=signal_date)
    )
    complete = report_dir / "complete_report.md"
    complete.write_text(_with_tier_words(header + "".join("\n" + text for _, text in sections)),
                        encoding="utf-8")
    return complete


def write_state_log(
    final_state: Mapping[str, Any],
    *,
    swing_root: Path,
    ticker: str,
    mode: str,
    signal_date: str,
    now: datetime,
    run_id: str,
) -> Path | None:
    """Best-effort JSON state log; never overwrites (exclusive create, then -2, -3 …)."""
    try:
        log_dir = swing_root / STATE_LOGS_DIRNAME / safe_ticker_component(ticker)
        log_dir.mkdir(parents=True, exist_ok=True)
        stem = f"swing_{mode}_{signal_date}_{now.astimezone(sessions.KST):%H%M%S}_{run_id[:8]}"
        text = json.dumps(dict(final_state), default=str, ensure_ascii=False, indent=1)
        for n in range(1, STATE_LOG_MAX_SUFFIX + 1):
            path = log_dir / (f"{stem}.json" if n == 1 else f"{stem}-{n}.json")
            try:
                with open(path, "x", encoding="utf-8") as fh:
                    fh.write(text)
                return path
            except FileExistsError:
                continue
        raise OSError(f"no free state-log name for {stem}")
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"swing: state log not written: {exc}\n")
        return None
