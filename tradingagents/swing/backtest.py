"""Swing backtest engine (spec §6.6; P4A rulings R-35 … R-47, R-50 … R-56, R-64 … R-76).

``run_swing_backtest`` runs a date-major grid of historical ENTRY cells into a run-private
directory ``<swing_root>/backtest/<backtest_id>/`` and settles it date by date:

- the id hashes the request, ``rules_hash()``, ``CODE_VERSION`` and every non-``SwingRules``
  constant a result depends on (``rules.backtest_constants()``), so a changed rule or code
  version never resumes an old directory; ``manifest.json`` records that identity once;
- the grid keeps a KST weekday ``d`` of ``[start, end]`` when the ticker's benchmark has a
  session confirmed by ``historical_as_of(d)`` that differs from the one of the ticker's
  previous kept date (a swing-owned copy of the long-term ``iter_grid`` calendar walk);
- before the cells of every kept date the run store is settled at that date's 21:30 KST, then a
  (ticker, variant) cell with a pending ENTER or SHADOW plan of the same ticker and variant is
  skipped as ``ALREADY_IN_SWING`` (one ledger line in ``cells.jsonl``), else it runs through one
  ``SwingTradingGraph`` whose store and track-record store are the run store; after the last
  date one final settle at the clock;
- a cell is complete once the run store holds an entry plan record of its (trade date, ticker,
  variant) or the ledger has a line for it; complete cells are never run again (forward-only
  resume), and a ``fcntl.flock`` on ``.lock`` keeps a second process off the same run;
- with ``--llm`` every (date, ticker) runs its quant-only cell, then its standard cell; a standard
  cell dated before ``RULES.llm_backtest_min_date`` is refused unrun (``CONTAMINATED_PRE_CUTOFF``,
  one ledger line), the role clients are built before the first date when a later cell can use
  them, and ``BACKTEST_LLM_ERROR_BREAKER`` consecutive fresh standard cells that end ``REVIEW``
  on an ``LLM_ERROR`` miss stop the run (``BacktestHalted``; a resume goes on from the next cell);
- after the final settle ``summarize_swing`` (pure over the run files) scores the plans --
  decisions, the stage funnel (code gates and the CIO), fills, R, MAE/MFE, alpha, sleeve PnL, the
  counterfactual EV of the CIO's NO_TRADE, each role's recommendation against the CIO's decision,
  the quant-only vs LLM pairing and the not-point-in-time labels -- into
  ``summary.json`` and ``summary.md``, rewritten on every invocation, after the seed-fixed
  random-entry baseline (``random_baseline.jsonl``: the same bracket rules on sha256-ranked
  random signal sessions of each ticker).

The engine never touches data: its sources (``BacktestSourcesLike``) come from the caller. An
exception escaping the grid, a prefetch, a settle or a cell is named on one ``[swing error]
backtest: <ticker> <date> <ExceptionType>`` stderr line and re-raised; nothing else is written
for that cell. Every cell runs at live level off (``cell_flags``), with no book. A later
invocation whose grid gained a date before what the run directory already holds
(``run_horizon``), or whose run directory holds a ``manifest.json`` that is not its identity,
stops before any work (``BacktestStopped``). Only the run's own ledger lines count
(``run_ledger``); any other well-formed line is named once per invocation on stderr.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from tradingagents.dataflows.config import run_config
from tradingagents.default_config import news_region_for_ticker
from tradingagents.swing import contract as C, reporting, rules
from tradingagents.swing.agents.llm import ERROR_TRACE_PREFIX, MISS_LLM_ERROR
from tradingagents.swing.evaluate import simulate_plan
from tradingagents.swing.graph import SwingRunResult, SwingTradingGraph
from tradingagents.swing.quant import brackets, gates, indicators, kr_bars, sessions, setups, ticks
from tradingagents.swing.quant.builder import DartRetryStop, QuantFetchers
from tradingagents.swing.quant.types import EntryCandidate, GateContext, SetupHit
from tradingagents.swing.rules import RULES, RULES_VERSION
from tradingagents.swing.settle import settle_all
from tradingagents.swing.store import RECORD_VERSION, UNFILLED_EXIT_CLASSES, SwingStore

RUN_STORE_FILENAME = "store.jsonl"
CELLS_FILENAME = "cells.jsonl"
MANIFEST_FILENAME = "manifest.json"
RUN_LOCK_FILENAME = ".lock"
CELL_LINE_MAX_BYTES = 4096
LLM_CUTOFF_DETAIL = "before {cutoff}"  # the detail of a CONTAMINATED_PRE_CUTOFF ledger line
_FOREIGN_LINES_SHOWN = 10  # line numbers named on the stderr line of ignored ledger lines


class BacktestStopped(RuntimeError):
    """An expected stop of a backtest run (its one stderr line is already written)."""


class BacktestLocked(BacktestStopped):
    """Another process holds the run lock of this backtest id."""


class BacktestHalted(BacktestStopped):
    """The run stopped itself before its grid ended (the ``--llm`` error breaker)."""


class BacktestSourcesLike(Protocol):
    """The data side of a backtest run (ruling R-72): one fetcher set for every cell."""

    def fetchers(self) -> QuantFetchers: ...

    def prefetch(self, ticker: str, *, first: date, last: date) -> None: ...

    def retry_failed(self) -> DartRetryStop | None: ...

    def stats(self) -> dict[str, int]: ...


@dataclass(frozen=True)
class BacktestRequest:
    """One backtest: sorted, distinct tickers and an inclusive KST date range."""

    tickers: tuple[str, ...]
    start: date
    end: date
    llm: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.tickers, tuple) or not self.tickers:
            raise ValueError(f"tickers must be a non-empty tuple, got {self.tickers!r}")
        if len(set(self.tickers)) != len(self.tickers):
            raise ValueError(f"tickers must be distinct, got {self.tickers!r}")
        if list(self.tickers) != sorted(self.tickers):
            raise ValueError(f"tickers must be sorted, got {self.tickers!r}")
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")


@dataclass(frozen=True)
class CellRef:
    """One backtest cell: a KST grid date, a ticker and a variant."""

    date: date
    ticker: str
    variant: str


@dataclass(frozen=True)
class BacktestResult:
    """``cells`` are run-directory totals (every invocation); ``stats`` this invocation's."""

    backtest_id: str
    run_dir: Path
    cells: dict[str, dict[str, int]]
    as_of: datetime
    summary_path: Path | None
    stats: dict


def identity(request: BacktestRequest) -> dict:
    """What a backtest id hashes (and ``manifest.json`` records)."""
    return {
        "tickers": list(request.tickers),
        "start": request.start.isoformat(),
        "end": request.end.isoformat(),
        "llm": bool(request.llm),
        "rules_hash": rules.rules_hash(),
        "code_version": C.CODE_VERSION,
        "constants": rules.backtest_constants(),
    }


def backtest_id_for(request: BacktestRequest) -> str:
    digest = hashlib.sha256(C.canonical_json(identity(request)).encode("ascii")).hexdigest()
    return C.BACKTEST_ID_PREFIX + digest[:16]


def run_dir_for(swing_root: Path, backtest_id: str) -> Path:
    if not isinstance(backtest_id, str) or not C.BACKTEST_ID_RE.fullmatch(backtest_id):
        raise ValueError(f"not a backtest id: {backtest_id!r}")
    return Path(swing_root) / C.MODE_BACKTEST / backtest_id


def calendar_days(start: date, end: date) -> list[date]:
    """Every calendar day from ``start`` to ``end`` inclusive (no wall clock); [] if reversed."""
    days, cursor = [], start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def build_grid(
    tickers: Sequence[str], start: date, end: date, fetchers: QuantFetchers
) -> dict[str, list[date]]:
    """Per ticker the kept KST weekdays of ``[start, end]`` (ruling R-38).

    The ticker's benchmark frame is read once at ``historical_as_of(start)``; ``d`` is kept when
    the last benchmark session confirmed by ``historical_as_of(d)`` exists and differs from the
    one of the previous kept date, so a market holiday or an index gap adds no repeat cell.
    """
    grid: dict[str, list[date]] = {}
    for ticker in sorted(tickers):
        market = C.market_of(ticker)
        frame = fetchers.bars(
            fetchers.benchmark(ticker), as_of=sessions.historical_as_of(start), market=market
        ).frame
        days = sessions.session_dates(frame)
        confirmed = [sessions.confirm_time(d, market) for d in days]
        kept: list[date] = []
        previous: date | None = None
        for day in calendar_days(start, end):
            if not sessions.is_weekday(day):
                continue
            i = bisect_right(confirmed, sessions.historical_as_of(day))
            last = days[i - 1] if i else None
            if last is not None and last != previous:
                kept.append(day)
                previous = last
        grid[ticker] = kept
    return grid


def grid_dates(grid: Mapping[str, Sequence[date]]) -> list[date]:
    """The ascending union of every ticker's kept dates (the outer, date-major loop)."""
    return sorted({d for days in grid.values() for d in days})


def variants_for(request: BacktestRequest) -> tuple[str, ...]:
    """The cells of one (date, ticker): quant-only, then (``--llm``) the standard variant."""
    if request.llm:
        return (C.VARIANT_QUANT_ONLY, C.VARIANT_STANDARD)
    return (C.VARIANT_QUANT_ONLY,)


def llm_cutoff() -> date:
    """The first KST grid date a standard (LLM) cell may run (ruling R-51)."""
    return date.fromisoformat(RULES.llm_backtest_min_date)


def llm_error_cell(result: SwingRunResult) -> bool:
    """A fresh run that ended ``REVIEW`` on a provider error (``LLM_ERROR`` miss): what the
    ``--llm`` breaker counts (ruling R-45); a replay or any other answer is not one."""
    if result.replayed or result.payload.get("action") != C.ACTION_REVIEW:
        return False
    misses = (result.stats.get("llm") or {}).get("misses") or []
    return any(m.get("miss_code") == MISS_LLM_ERROR for m in misses if isinstance(m, Mapping))


def cell_flags(variant: str, trace: int) -> C.RunFlags:
    """A cell's flags: live level off and historical whatever the env says (ruling R-39)."""
    if variant not in C.VARIANTS:
        raise ValueError(f"variant must be one of {C.VARIANTS}, got {variant!r}")
    return C.RunFlags(
        C.LIVE_OFF, quant_only=variant == C.VARIANT_QUANT_ONLY, historical=True, trace=trace
    )


def cell_record(
    *, backtest_id: str, run_id: str, cell: CellRef, status: str, detail: str, at: datetime
) -> dict:
    """One ``cells.jsonl`` line (ruling R-64): a cell the engine answered without a plan."""
    if status not in C.BACKTEST_CELL_STATUSES:
        raise ValueError(f"status must be one of {C.BACKTEST_CELL_STATUSES}, got {status!r}")
    return {
        "type": C.RECORD_CELL,
        "v": RECORD_VERSION,
        "backtest_id": backtest_id,
        "run_id": run_id,
        "date": cell.date.isoformat(),
        "ticker": cell.ticker,
        "variant": cell.variant,
        "status": status,
        "detail": detail,
        "at": at.isoformat(),
    }


def append_cell_line(path: Path, record: Mapping[str, Any]) -> None:
    """One ``os.write`` of ``"\\n" + line + "\\n"`` (O_APPEND, no O_CREAT: a missing ledger
    gets nothing); a line over ``CELL_LINE_MAX_BYTES`` or any OSError writes nothing."""
    try:
        line = C.canonical_json(dict(record))
    except (TypeError, ValueError):
        return
    data = ("\n" + line + "\n").encode("utf-8")
    if len(data) > CELL_LINE_MAX_BYTES:
        return
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    except OSError:
        return
    try:
        os.write(fd, data)
    except OSError:
        pass
    finally:
        os.close(fd)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _valid_cell(record: Any) -> bool:
    if not isinstance(record, dict) or record.get("type") != C.RECORD_CELL:
        return False
    if not all(isinstance(record.get(k), str) for k in ("date", "ticker", "variant", "status")):
        return False
    try:
        date.fromisoformat(record["date"])
    except ValueError:
        return False
    return True


def _cell_lines(path: Path) -> list[tuple[int, dict]]:
    """``(1-based line number, record)`` of the valid cell records of ``path`` in file order;
    blank, torn, non-object, NaN and other-type lines are skipped; a missing file is []."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except FileNotFoundError:
        return []
    out = []
    for number, line in enumerate(text.split("\n"), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped, parse_constant=_refuse_constant)
        except ValueError:
            continue
        if _valid_cell(record):
            out.append((number, record))
    return out


def read_cells(path: Path) -> list[dict]:
    """The valid cell records of ``path`` in file order (any run's: ``run_ledger`` keeps one
    run's); blank, torn, non-object, NaN and other-type lines are skipped; a missing file is
    []."""
    return [record for _, record in _cell_lines(path)]


def run_ledger(path: Path, request: BacktestRequest,
               backtest_id: str) -> tuple[list[dict], list[int]]:
    """The ledger lines of one run (final review M4) and the line numbers of the other valid
    cell lines: a line counts when its ``backtest_id`` is the run's, its ticker one of the
    request's, its date within ``[start, end]``, its variant one the request runs and its status
    a ledger status; any other line (a copied or hand-edited ledger) is never counted."""
    kept, foreign = [], []
    variants = variants_for(request)
    for number, record in _cell_lines(path):
        if (record.get("backtest_id") == backtest_id and record["ticker"] in request.tickers
                and request.start <= date.fromisoformat(record["date"]) <= request.end
                and record["variant"] in variants
                and record["status"] in C.BACKTEST_CELL_STATUSES):
            kept.append(record)
        else:
            foreign.append(number)
    return kept, foreign


def _plan_cell(record: Mapping[str, Any]) -> CellRef | None:
    """The cell of an entry plan record, else None."""
    if record.get("type") != C.RECORD_PLAN:
        return None
    key, plan = record.get("key"), record.get("plan")
    if not isinstance(key, Mapping) or not isinstance(plan, Mapping):
        return None
    if key.get("mode") != C.MODE_ENTRY:
        return None
    try:
        return CellRef(date.fromisoformat(plan["trade_date"]), key["ticker"], key["variant"])
    except (KeyError, TypeError, ValueError):
        return None


def _ledger_cell(record: Mapping[str, Any]) -> CellRef:
    return CellRef(date.fromisoformat(record["date"]), record["ticker"], record["variant"])


def completed_cells(records: Iterable[dict], ledger: Iterable[dict]) -> set[CellRef]:
    """Cells with an entry plan record (claimed or not, ALREADY_DECIDED included) or a ledger
    line (ruling R-44)."""
    done = {cell for cell in map(_plan_cell, records) if cell is not None}
    done |= {_ledger_cell(record) for record in ledger}
    return done


def cell_counts(records: Iterable[dict], ledger: Iterable[dict]) -> dict[str, dict[str, int]]:
    """Per variant with a plan record or a ledger line: distinct (date, ticker) cells with a
    plan, then per ledger status (ruling R-65); an empty run gives {}."""
    plans: dict[str, set[CellRef]] = {}
    statuses: dict[str, dict[str, set[CellRef]]] = {}
    for cell in map(_plan_cell, records):
        if cell is not None:
            plans.setdefault(cell.variant, set()).add(cell)
    for record in ledger:
        cell = _ledger_cell(record)
        if cell in plans.get(cell.variant, ()):
            continue  # a line written after the cell stored its plan (a late timeout)
        statuses.setdefault(cell.variant, {}).setdefault(record["status"], set()).add(cell)
    counts = {}
    for variant in sorted(set(plans) | set(statuses)):
        by_status = statuses.get(variant, {})
        counts[variant] = {
            C.CELL_PLANS: len(plans.get(variant, ())),
            **{status: len(by_status.get(status, ())) for status in C.BACKTEST_CELL_STATUSES},
        }
    return counts


def run_horizon(records: Iterable[dict], ledger: Iterable[dict]) -> datetime | None:
    """The latest moment a run directory already answered for (ruling R-44): 21:30 KST of its
    latest entry plan or ledger date, or a later outcome ``as_of`` (the final settle at the
    clock); None for an empty directory."""
    moments = [sessions.historical_as_of(_ledger_cell(record).date) for record in ledger]
    for record in records:
        cell = _plan_cell(record)
        if cell is not None:
            moments.append(sessions.historical_as_of(cell.date))
        elif record.get("type") == C.RECORD_OUTCOME:
            try:
                moment = datetime.fromisoformat(record["as_of"])
            except (KeyError, TypeError, ValueError):
                continue
            if moment.utcoffset() is not None:
                moments.append(moment)
    return max(moments, default=None)


def _say(message: str) -> None:
    sys.stderr.write(f"{ERROR_TRACE_PREFIX}{C.MODE_BACKTEST}: {message}\n")
    sys.stderr.flush()


@contextmanager
def _reported(ticker: str | None, day: date | None) -> Iterator[None]:
    """Name an exception escaping the block on one stderr line (ruling R-56), then re-raise."""
    try:
        yield
    except Exception as exc:
        _say(f"{ticker or '-'} {day.isoformat() if day else '-'} {type(exc).__name__}")
        raise


@contextmanager
def run_lock(run_dir: Path, backtest_id: str) -> Iterator[None]:
    """A non-blocking exclusive ``flock`` on ``<run_dir>/.lock`` for the whole run (ruling R-37);
    ``BacktestLocked`` (after its stderr line) when another process holds it."""
    import fcntl  # POSIX only; the runner refuses non-POSIX platforms first (§2.8 step 0)

    with open(Path(run_dir) / RUN_LOCK_FILENAME, "a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            message = f"run {backtest_id} is in progress (lock held)"
            _say(message)
            raise BacktestLocked(message) from None
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _manifest_body(request: BacktestRequest, backtest_id: str) -> dict:
    return {**identity(request), "backtest_id": backtest_id}


def write_manifest(run_dir: Path, request: BacktestRequest, backtest_id: str) -> Path:
    """``manifest.json`` = the identity plus the id, written once when absent (ruling R-75).

    An existing manifest must parse as exactly that object (final review M5; called under the
    run lock): an edited or unreadable one stops the run (``BacktestStopped`` after its stderr
    line, the way a changed grid does) before anything else is read or written.
    """
    path = Path(run_dir) / MANIFEST_FILENAME
    body = _manifest_body(request, backtest_id)
    if not path.exists():
        _write_atomic(path, json.dumps(body, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        return path
    try:
        found = json.loads(path.read_text(encoding="utf-8"), parse_constant=_refuse_constant)
    except (OSError, ValueError):  # unreadable, not UTF-8 or not JSON
        found = None
    if found != body:
        message = (f"run {backtest_id} has a {MANIFEST_FILENAME} that is not its identity "
                   "(edited or unreadable); delete it to start afresh")
        _say(message)
        raise BacktestStopped(message)
    return path


# --- the summary (spec §6.6; rulings R-50, R-53, R-54, R-65, R-76) --------------------------------

SUMMARY_VERSION = 2
SUMMARY_JSON_FILENAME = "summary.json"
SUMMARY_MD_FILENAME = "summary.md"
# The funnel is the code gates and the CIO (the Setup Analyst, Trader and Risk Critic only
# recommend); the counterfactual block is the CIO's NO_TRADE; the recommendations block compares
# each role's recommendation with the CIO's decision.
FUNNEL_STAGES = {
    C.VARIANT_STANDARD: (C.STAGE_PRE_GATE, C.STAGE_RISK_GATE, C.STAGE_PM),
    C.VARIANT_QUANT_ONLY: (C.STAGE_PRE_GATE,),
}
COUNTERFACTUAL_STAGES = (C.STAGE_PM,)
# the gate a REVIEW decided by a role node stopped after
_REVIEW_AFTER = {C.STAGE_SETUP_ANALYST: C.STAGE_PRE_GATE, C.STAGE_TRADER: C.STAGE_PRE_GATE,
                 C.STAGE_RISK_CRITIC: C.STAGE_RISK_GATE}
# (role, its key in the stored recommendations record, the field read, the values in order)
_RECOMMENDATION_ROLES = (
    ("setup", "overall_grade", C.SETUP_GRADES),
    ("trader", "decision", C.TRADER_DECISIONS),
    ("critic", "verdict", C.CRITIC_VERDICTS),
)
_SUMMARY_VARIANTS = (C.VARIANT_QUANT_ONLY, C.VARIANT_STANDARD)  # the engine's cell order
_BOOK_CODES = frozenset({C.ALREADY_IN_SWING, C.ENTRY_PENDING, C.SLEEVE_FULL, C.HEAT_FULL})
_EVALUATED_SOURCES = (C.EVAL_ENTER, C.EVAL_SHADOW)
# the exit classes of a filled plan: every class before the first unfilled one
_FILLED_EXIT_CLASSES = C.EXIT_CLASSES[: C.EXIT_CLASSES.index(UNFILLED_EXIT_CLASSES[0])]
_KR_PIT_LABELS = (C.PIT_KR_QUOTE_TIME_FIELDS_UNUSED, C.PIT_DART_DATE_GRANULAR,
                  C.PIT_FLOW_D_ROW_UNMODELLED, C.PIT_KOSCOM_BATCH_STAMPS, C.PIT_KRX_RULES_CURRENT)
_Q4 = Decimal("0.0001")
_Q2 = Decimal("0.01")
_PER_FRACTION = Decimal(100)  # a fraction (alpha) as a percentage
_PER_BPS = Decimal("0.01")  # basis points (sleeve PnL) as a percentage


def _dec(value: Any) -> Decimal | None:
    """A stored number as an exact decimal (settle stores R rounded to 4 dp), never a float."""
    return None if value is None else Decimal(str(value)) + 0


def _f4(value: Decimal | None) -> float | None:
    """4 dp ``ROUND_HALF_EVEN`` as a float (never a negative zero); None stays None."""
    return None if value is None else float(value.quantize(_Q4, ROUND_HALF_EVEN)) + 0.0


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return sum(values, Decimal(0)) / len(values) if values else None


def _ratio(part: int, whole: int) -> Decimal | None:
    return Decimal(part) / whole if whole else None


def _minus(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a - b


def _quantile(values: Sequence[Decimal], q: str) -> Decimal | None:
    """Linear interpolation between order statistics at ``(n - 1) * q`` (type 7)."""
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * Decimal(q)
    low = int(position)
    if low + 1 >= len(ordered):
        return ordered[low]
    return ordered[low] + (ordered[low + 1] - ordered[low]) * (position - low)


def metric_block(rows: Sequence[tuple[Mapping[str, Any], Mapping[str, Any] | None]]) -> dict:
    """The metric BLOCK (ruling R-53) over ``(record, result or None)`` rows with a
    ``bracket_for_eval``.

    No result is pending, a ``VOID`` result voided, a ``SETTLED`` one settled; a settled plan
    is filled unless it exited unfilled (NO_FILL, CANCEL_GAP_UP, CANCEL_GAP_DOWN: R 0). R is the
    stored ``planned_r`` as a decimal: a win is R > 0, a loss R < 0, a scratch R == 0. Means and
    ratios are exact, then quantized to 4 dp; an undefined value is None. MAE p90 is the 10th
    percentile of ``mae_r`` (the adverse excursion 90 % of fills stayed above). Sleeve PnL sums
    ``min(risk_bps, max_position_bps x risk_per_share / limit_price) x R`` over settled plans
    (each plan on its own: no heat cap, no compounding).
    """
    settled: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    pending = voided = 0
    for record, result in rows:
        status = (result or {}).get("status")
        if status == C.SIM_SETTLED:
            settled.append((record, result))
        elif status == C.SIM_VOID:
            voided += 1
        else:
            pending += 1
    filled = [(rec, res) for rec, res in settled
              if res.get("exit_class") not in UNFILLED_EXIT_CLASSES]
    r_settled = [_dec(res.get("planned_r") or 0) for _, res in settled]
    r_filled = [_dec(res.get("planned_r") or 0) for _, res in filled]
    wins = [r for r in r_filled if r > 0]
    losses = [r for r in r_filled if r < 0]
    mae = [_dec(res["mae_r"]) for _, res in filled if res.get("mae_r") is not None]
    mfe = [_dec(res["mfe_r"]) for _, res in filled if res.get("mfe_r") is not None]
    alpha = [_dec(res["alpha"]) for _, res in filled if res.get("alpha") is not None]
    held = [Decimal(int(res.get("sessions_held") or 0)) for _, res in filled]
    cons_fill = _mean([_dec(res.get("conservative_r") or 0) for _, res in filled])
    cons_plan = _mean([_dec(res.get("conservative_r") or 0) for _, res in settled])
    standard_bps = Decimal(RULES.risk_bps[C.TIER_STANDARD])
    pnl = pnl_standard = Decimal(0)
    binding = 0
    for (record, _), r in zip(settled, r_settled, strict=True):
        bracket = record["bracket_for_eval"]
        sizing = bracket["sizing"]
        risk = Decimal(sizing["risk_bps_of_sleeve"])
        cap = (Decimal(sizing["max_position_bps_of_sleeve"]) * _dec(sizing["risk_per_share"])
               / _dec(bracket["entry"]["limit_price"]))
        binding += int(cap < risk)
        pnl += min(risk, cap) * r
        pnl_standard += min(standard_bps, cap) * r
    n_filled = len(filled)
    ev_fill, ev_plan = _mean(r_filled), _mean(r_settled)
    ambiguous = sum(1 for _, res in filled if res.get("ambiguous"))
    gross_win, gross_loss = sum(wins, Decimal(0)), sum(losses, Decimal(0))
    return {
        "n": len(rows),
        "pending": pending,
        "voided": voided,
        "n_settled": len(settled),
        "n_filled": n_filled,
        "fill_rate": _f4(_ratio(n_filled, len(settled))),
        "unfilled": {cls: sum(1 for _, res in settled if res.get("exit_class") == cls)
                     for cls in UNFILLED_EXIT_CLASSES},
        "wins": len(wins),
        "losses": len(losses),
        "scratches": n_filled - len(wins) - len(losses),
        "win_rate": _f4(_ratio(len(wins), n_filled)),
        "avg_win_r": _f4(_mean(wins)),
        "avg_loss_r": _f4(_mean(losses)),
        "ev_per_fill_r": _f4(ev_fill),
        "ev_per_plan_r": _f4(ev_plan),
        "profit_factor": _f4(gross_win / -gross_loss) if losses else None,
        "mae_r": {"p50": _f4(_quantile(mae, "0.5")), "p90": _f4(_quantile(mae, "0.1"))},
        "mfe_r": {"p50": _f4(_quantile(mfe, "0.5")), "p90": _f4(_quantile(mfe, "0.9"))},
        "exit_shares": {
            cls: _f4(_ratio(sum(1 for _, res in filled if res.get("exit_class") == cls),
                            n_filled))
            for cls in _FILLED_EXIT_CLASSES
        },
        "avg_sessions_held": _f4(_mean(held)),
        "avg_alpha": _f4(_mean(alpha)),
        "alpha_n": len(alpha),
        "sleeve_pnl_bps": _f4(pnl),
        "sleeve_pnl_bps_standard_tier": _f4(pnl_standard),
        "tier_effect_bps": _f4(pnl - pnl_standard),
        "position_cap_binding": binding,
        "ambiguous": ambiguous,
        "ambiguous_share": _f4(_ratio(ambiguous, n_filled)),
        "ev_per_fill_r_conservative": _f4(cons_fill),
        "ev_per_plan_r_conservative": _f4(cons_plan),
        "conservative_delta_per_fill_r": _f4(_minus(cons_fill, ev_fill)),
        "conservative_delta_per_plan_r": _f4(_minus(cons_plan, ev_plan)),
        "small_sample": n_filled < rules.BACKTEST_SMALL_SAMPLE_FILLS,
    }


def _entry_plans(records: Iterable[Mapping[str, Any]]) -> tuple[list[dict], int]:
    """The entry plan records, the first one per cell (trade date, ticker, variant), and how
    many later records of an already seen cell were dropped."""
    kept: list[dict] = []
    seen: set[tuple[Any, Any, Any]] = set()
    duplicates = 0
    for record in records:
        plan, key = record.get("plan"), record.get("key")
        if (record.get("type") != C.RECORD_PLAN or not isinstance(plan, Mapping)
                or not isinstance(key, Mapping) or plan.get("mode") != C.MODE_ENTRY):
            continue
        cell = (plan.get("trade_date"), key.get("ticker"), key.get("variant"))
        if cell in seen:
            duplicates += 1
            continue
        seen.add(cell)
        kept.append(dict(record))
    return kept, duplicates


def _first_outcomes(records: Iterable[Mapping[str, Any]]) -> dict[str, dict]:
    """plan_id -> the result of its first outcome record (the store's rule)."""
    out: dict[str, dict] = {}
    for record in records:
        plan_id = record.get("plan_id")
        if record.get("type") == C.RECORD_OUTCOME and isinstance(plan_id, str):
            out.setdefault(plan_id, dict(record.get("result") or {}))
    return out


def _codes(record: Mapping[str, Any]) -> list[str]:
    return list(record["plan"].get("reason_codes") or ())


def _accepted(record: Mapping[str, Any]) -> bool:
    """An ENTER or a shadow (a would-be ENTER): the plan passed every stage."""
    plan = record["plan"]
    return plan.get("action") == C.ACTION_ENTER or plan.get("shadow") is not None


def _evaluated(record: Mapping[str, Any], sources: Sequence[str]) -> bool:
    return (record.get("claims_key") is True and record.get("bracket_for_eval") is not None
            and record.get("eval_source") in sources)


def _row(record: dict, outcomes: Mapping[str, dict]) -> tuple[dict, dict | None]:
    return record, outcomes.get(record["plan"].get("plan_id"))


def _by_code(records: Iterable[Mapping[str, Any]], order: Sequence[str]) -> dict[str, int]:
    """{code: plans carrying it} in ``order``, zero entries omitted (a plan counts each code
    once)."""
    counts = Counter(code for record in records for code in set(_codes(record)))
    return {code: counts[code] for code in order if counts[code]}


def _terminal(record: Mapping[str, Any], stages: Sequence[str]) -> int | None:
    """The funnel index a decision reached: its deciding stage's, ``len(stages)`` for an accept,
    the gate it stopped after for a REVIEW a role node ended (a gate the funnel has); None when
    no stage of the funnel decided it (VALIDATOR without a shadow, RUNNER, a stored plan of a
    role that no longer decides)."""
    if _accepted(record):
        return len(stages)
    plan = record["plan"]
    decided_by = plan.get("decided_by")
    if decided_by in stages:
        return stages.index(decided_by)
    gate = _REVIEW_AFTER.get(decided_by)
    if plan.get("action") == C.ACTION_REVIEW and gate in stages:
        return stages.index(gate)
    return None


def _variant_block(variant: str, records: list[dict], outcomes: Mapping[str, dict]) -> dict:
    """One variant's decisions, funnel and metric blocks (ruling R-76; ME §2 #1-3, #16).

    The decisions are the records less the ALREADY_DECIDED answers and the Pre-Gate refusals
    made only by book codes; a shadow is an accept (never a rejection); the funnel ranks each
    decision by the stage that decided it (an accept passed every stage; a REVIEW a role node ended
    ranks at the gate it stopped after) and leaves out an
    unstaged one (VALIDATOR without a shadow, RUNNER).
    """
    stages = FUNNEL_STAGES[variant]
    already: list[dict] = []  # ALREADY_DECIDED answers: not decisions
    book: list[dict] = []  # Pre-Gate refusals by the (simulated) book only: not decisions
    decisions: list[dict] = []
    for record in records:
        codes = set(_codes(record))
        if C.ALREADY_DECIDED in codes:
            already.append(record)
        elif (record["plan"].get("decided_by") == C.STAGE_PRE_GATE and codes
              and codes <= _BOOK_CODES):
            book.append(record)
        else:
            decisions.append(record)
    no_trade = [r for r in decisions
                if r["plan"].get("action") == C.ACTION_NO_TRADE and not _accepted(r)]
    review = [r for r in decisions if r["plan"].get("action") == C.ACTION_REVIEW]
    terminals = [_terminal(r, stages) for r in decisions]
    review_terminals = [_terminal(r, stages) for r in review]
    staged = [t for t in terminals if t is not None]
    funnel = []
    for index, stage in enumerate(stages):
        reached = sum(1 for t in staged if t >= index)
        rejected = sum(1 for r in no_trade if r["plan"].get("decided_by") == stage)
        funnel.append({
            "stage": stage,
            "reached": reached,
            "rejected": rejected,
            "review": sum(1 for t in review_terminals if t == index),
            "rejection_rate": _f4(_ratio(rejected, reached)),
        })
    rows = [_row(r, outcomes) for r in records if _evaluated(r, _EVALUATED_SOURCES)]
    standard = variant == C.VARIANT_STANDARD
    counterfactual = {
        stage: metric_block([
            _row(r, outcomes) for r in records
            if _evaluated(r, (C.EVAL_COUNTERFACTUAL,)) and r["plan"].get("decided_by") == stage
        ])
        for stage in COUNTERFACTUAL_STAGES
    } if standard else {}
    return {
        "decisions": {
            "n_records": len(records),
            "n_plans": len(decisions),
            "already_decided": len(already),
            "skipped_by_book": len(book),
            "enter": sum(1 for r in decisions if r["plan"].get("action") == C.ACTION_ENTER),
            "shadow": sum(1 for r in decisions if r["plan"].get("action") == C.ACTION_NO_TRADE
                          and _accepted(r)),
            "no_trade": len(no_trade),
            "review": len(review),
            "degraded": sum(1 for r in decisions if r["plan"].get("degraded") is True),
            "unstaged": len(terminals) - len(staged),
            "llm_requests": sum(int((r.get("llm") or {}).get("requests") or 0) for r in records),
        },
        "no_trade_by_decided_by": {
            stage: n for stage in C.STAGES
            if (n := sum(1 for r in no_trade if r["plan"].get("decided_by") == stage))
        },
        "no_trade_by_reason": _by_code(no_trade, C.REASON_CODES),
        "review_by_reason": _by_code(review, C.REASON_CODES),
        "funnel": funnel,
        "passed": sum(1 for t in staged if t == len(stages)),
        "evaluated": metric_block(rows),
        "by_setup": {kind: metric_block([row for row in rows
                                         if row[0]["bracket_for_eval"].get("setup") == kind])
                     for kind in C.SETUP_KINDS},
        "by_tier": {tier: metric_block([
            row for row in rows
            if (row[0]["bracket_for_eval"].get("sizing") or {}).get("tier") == tier])
            for tier in C.RISK_TIERS},
        "counterfactual": counterfactual,
        "rejections_without_counterfactual": sum(
            1 for r in no_trade
            if r["plan"].get("decided_by") in COUNTERFACTUAL_STAGES
            and r.get("bracket_for_eval") is None) if standard else 0,
        "recommendations": _recommendations(decisions, outcomes) if standard else {},
    }


def _recommendations(decisions: Sequence[dict], outcomes: Mapping[str, dict]) -> dict:
    """Each role's recommendation against the CIO (design §5.8, ruling R11): over the decisions
    the CIO decided (an accept, or a NO_TRADE decided by the CIO), per role and value, how many
    the CIO entered or declined and how the entered (evaluated) and the declined
    (counterfactual) plans fared. A plan without a recommendations record counts only in
    ``unrecorded``."""
    cio = [r for r in decisions
           if _accepted(r) or (r["plan"].get("action") == C.ACTION_NO_TRADE
                               and r["plan"].get("decided_by") == C.STAGE_PM)]
    recorded = [r for r in cio if isinstance(r.get("recommendations"), Mapping)]
    roles: dict[str, dict] = {}
    for role, field, values in _RECOMMENDATION_ROLES:
        by_value: dict[str, dict] = {}
        for value in values:
            mine = [r for r in recorded
                    if (r["recommendations"].get(role) or {}).get(field) == value]
            entered = [_row(r, outcomes) for r in mine
                       if _accepted(r) and _evaluated(r, _EVALUATED_SOURCES)]
            declined = [_row(r, outcomes) for r in mine
                        if not _accepted(r) and _evaluated(r, (C.EVAL_COUNTERFACTUAL,))]
            by_value[value] = {
                "n": len(mine),
                "cio_enter": sum(1 for r in mine if _accepted(r)),
                "cio_no_trade": sum(1 for r in mine if not _accepted(r)),
                "entered": metric_block(entered),
                "declined": metric_block(declined),
            }
        roles[role] = by_value
    return {"recorded": len(recorded), "unrecorded": len(cio) - len(recorded), "roles": roles}


def _trade_day(record: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(record["plan"].get("trade_date"))
    except (TypeError, ValueError):
        return None


def _declined(record: Mapping[str, Any]) -> bool:
    """A standard NO_TRADE a stage of the standard funnel decided (final review F3): what "the
    LLM declined" means. A REVIEW (a provider error, a schema miss, the request cap), an
    ALREADY_DECIDED answer, a Pre-Gate refusal by book codes only and an unstaged record
    (VALIDATION_FAILED, RUNNER) decided nothing."""
    plan, codes = record["plan"], set(_codes(record))
    return (plan.get("action") == C.ACTION_NO_TRADE and not _accepted(record)
            and C.ALREADY_DECIDED not in codes
            and not (plan.get("decided_by") == C.STAGE_PRE_GATE and codes
                     and codes <= _BOOK_CODES)
            and plan.get("decided_by") in FUNNEL_STAGES[C.VARIANT_STANDARD])


def _paired(records: list[dict], outcomes: Mapping[str, dict]) -> dict | None:
    """The LLM's selection value on the cells both variants answered on or after the cutoff:
    quant-only accepts split by whether the standard cell accepted too (ruling R-53). A cell
    whose standard record is neither an evaluated accept nor a decided NO_TRADE (``_declined``)
    leaves the block (final review F3): an outage is no selection, and a REVIEW cell is never
    retried, so counting it as declined would pull ``llm_declined`` toward the quant mean."""
    by_variant: dict[str, dict[tuple[date, str], dict]] = {}
    for record in records:
        day = _trade_day(record)
        if day is not None:
            by_variant.setdefault(record["key"].get("variant"), {})[
                (day, record["key"].get("ticker"))] = record
    standard = by_variant.get(C.VARIANT_STANDARD) or {}
    if not standard:
        return None
    quant = by_variant.get(C.VARIANT_QUANT_ONLY) or {}
    cutoff = llm_cutoff()
    cells = [cell for cell in sorted(standard.keys() & quant.keys()) if cell[0] >= cutoff
             and (_evaluated(standard[cell], _EVALUATED_SOURCES) or _declined(standard[cell]))]
    took, declined, standard_rows = [], [], []
    for cell in cells:
        quant_record, standard_record = quant[cell], standard[cell]
        if _evaluated(quant_record, _EVALUATED_SOURCES):
            target = took if _evaluated(standard_record, _EVALUATED_SOURCES) else declined
            target.append(_row(quant_record, outcomes))
        if _evaluated(standard_record, _EVALUATED_SOURCES):
            standard_rows.append(_row(standard_record, outcomes))
    return {
        "cutoff": cutoff.isoformat(),
        "cells": len(cells),
        "llm_took": metric_block(took),
        "llm_declined": metric_block(declined),
        "standard": metric_block(standard_rows),
    }


def _market(ticker: Any) -> str | None:
    try:
        return C.market_of(ticker)
    except ValueError:
        return None


def _pit_labels(records: list[dict]) -> list[str]:
    """``C.BACKTEST_PIT_LABELS`` that apply to the run's records, in that order (ruling R-50)."""
    markets = {_market(r["key"].get("ticker")) for r in records}
    applies = {C.PIT_SENTIMENT_STUB: any(r["key"].get("variant") == C.VARIANT_STANDARD
                                         for r in records),
               C.PIT_US_EARNINGS_HINDSIGHT: C.MARKET_US in markets}
    applies.update(dict.fromkeys(_KR_PIT_LABELS, C.MARKET_KR in markets))
    return [label for label in C.BACKTEST_PIT_LABELS if applies.get(label, True)]


_PIT_COUNT_FLAGS = ("sentiment_not_pit", "kr_status_not_pit", "kr_quote_not_pit", "news_not_pit",
                    "news_partial")


def _pit_counts(records: list[dict]) -> dict:
    def warned(code: str) -> int:
        return sum(1 for r in records if code in (r["plan"].get("warnings") or ()))

    def sourced(key: str, status: str) -> int:
        return sum(1 for r in records if (r["plan"].get("sources") or {}).get(key) == status)

    notices = Counter(r["key"].get("ticker") for r in records
                      if C.NOTICES_UNVERIFIED in _codes(r))
    return {
        "sentiment_not_pit": warned(C.SENTIMENT_NOT_PIT),
        "kr_status_not_pit": warned(C.KR_STATUS_NOT_PIT),
        "kr_quote_not_pit": sourced("kr_quote", C.SRC_NOT_PIT),
        "news_not_pit": sourced("news", C.SRC_NOT_PIT),
        "news_partial": sourced("news", C.SRC_PARTIAL),
        "notices_unverified_by_ticker": dict(sorted(notices.items())),
    }


def summarize_swing(source: Path, *, as_of: datetime | None = None,
                    request: BacktestRequest | None = None) -> dict:
    """The backtest summary (rulings R-53, R-76): pure over a run directory (``store.jsonl``,
    ``cells.jsonl``, ``manifest.json``) or any swing store file, which it only reads.

    Entry plan records count once per cell (the first record of a (trade date, ticker,
    variant); ``duplicates`` counts the rest) and settle by their first outcome. ``cells`` and
    ``pit_labels`` come from a run directory only; a store file gives ``{}`` and ``[]``. The
    engine passes its ``request`` (final review M5): the identity is then the request's (the
    manifest is not read) and ``cells`` counts only that run's ledger lines (``run_ledger``);
    without it the identity comes from ``manifest.json`` and every valid ledger line counts.
    """
    source = Path(source)
    run_dir = source.is_dir()
    raw = list(SwingStore(source / RUN_STORE_FILENAME if run_dir else source).iter_records())
    records, duplicates = _entry_plans(raw)
    outcomes = _first_outcomes(raw)
    manifest_path = source / MANIFEST_FILENAME
    if request is not None:
        manifest = _manifest_body(request, backtest_id_for(request))
        ledger = (run_ledger(source / CELLS_FILENAME, request, manifest["backtest_id"])[0]
                  if run_dir else [])
    else:
        manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                    if run_dir and manifest_path.is_file() else {})
        ledger = read_cells(source / CELLS_FILENAME) if run_dir else []
    signal_dates = sorted(d for d in (r["key"].get("signal_date") for r in records)
                          if isinstance(d, str))
    variants = {}
    for variant in _SUMMARY_VARIANTS:
        mine = [r for r in records if r["key"].get("variant") == variant]
        if mine:
            variants[variant] = _variant_block(variant, mine, outcomes)
    tickers = manifest.get("tickers")
    return {
        "summary_version": SUMMARY_VERSION,
        "source": "run_dir" if run_dir else "store",
        "backtest_id": manifest.get("backtest_id"),
        "start": manifest.get("start"),
        "end": manifest.get("end"),
        "llm": manifest.get("llm"),
        "tickers": list(tickers) if tickers is not None
        else sorted({r["key"].get("ticker") for r in records}),
        "code_version": C.CODE_VERSION,
        "rules_version": RULES_VERSION,
        "rules_hash": rules.rules_hash(),
        "constants": rules.backtest_constants(),
        "as_of": as_of.isoformat() if as_of is not None else None,
        "run_ids": sorted({r["run_id"] for r in records if isinstance(r.get("run_id"), str)}),
        "first_signal_date": signal_dates[0] if signal_dates else None,
        "last_signal_date": signal_dates[-1] if signal_dates else None,
        "cells": cell_counts(raw, ledger) if run_dir else {},
        "duplicates": duplicates,
        "pit_labels": _pit_labels(records) if run_dir else [],
        "pit_counts": _pit_counts(records),
        "variants": variants,
        "paired": _paired(records, outcomes),
        "random_baseline": _read_random_baseline(source) if run_dir else None,
    }


def _fmt_r(value: float | None) -> str:
    """Planned R, signed to 2 dp (the track-record display rule)."""
    if value is None:
        return "n/a"
    return f"{Decimal(str(value)).quantize(_Q2, ROUND_HALF_UP) + 0:+}R"


def _fmt_pct(value: float | None) -> str:
    """A ratio as an integer percentage."""
    if value is None:
        return "n/a"
    return f"{(Decimal(str(value)) * 100).quantize(Decimal(1), ROUND_HALF_UP) + 0}%"


def _fmt_signed_pct(value: float | None, factor: Decimal) -> str:
    """``value x factor`` as a signed percentage to 2 dp (alpha, a fraction: factor 100; sleeve
    basis points: factor 1/100)."""
    if value is None:
        return "n/a"
    return f"{(Decimal(str(value)) * factor).quantize(_Q2, ROUND_HALF_UP) + 0:+}%"


def _fmt_num(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{Decimal(str(value)).quantize(_Q2, ROUND_HALF_UP) + 0}"


def _in_order(mapping: Mapping[str, Any], order: Iterable[str]) -> list[tuple[str, Any]]:
    """``mapping``'s items in ``order`` (a summary read back from JSON has sorted keys)."""
    return [(name, mapping[name]) for name in order if name in mapping]


def _counts(items: Iterable[tuple[str, int]]) -> str:
    return ", ".join(f"{name} {n}" for name, n in items) or "none"


def _warning(block: Mapping[str, Any], indent: str) -> list[str]:
    if not block["small_sample"]:
        return []
    return [f"{indent}- WARNING: {block['n_filled']} filled plans "
            f"(< {rules.BACKTEST_SMALL_SAMPLE_FILLS}): small samples are noise."]


def _block_lines(title: str, block: Mapping[str, Any]) -> list[str]:
    exits = ", ".join(f"{cls} {_fmt_pct(share)}"
                      for cls, share in _in_order(block["exit_shares"], _FILLED_EXIT_CLASSES))
    return [
        f"{title}: n={block['n']} ({block['n_settled']} settled, {block['pending']} pending, "
        f"{block['voided']} void) — filled {block['n_filled']} ({_fmt_pct(block['fill_rate'])}), "
        f"win {_fmt_pct(block['win_rate'])}, avg win {_fmt_r(block['avg_win_r'])}, "
        f"avg loss {_fmt_r(block['avg_loss_r'])}",
        f"- Expectancy {_fmt_r(block['ev_per_fill_r'])} per fill, "
        f"{_fmt_r(block['ev_per_plan_r'])} per plan, profit factor "
        f"{_fmt_num(block['profit_factor'])}",
        f"- MAE p50 {_fmt_r(block['mae_r']['p50'])}, p90 {_fmt_r(block['mae_r']['p90'])} · "
        f"MFE p50 {_fmt_r(block['mfe_r']['p50'])}, p90 {_fmt_r(block['mfe_r']['p90'])} · held "
        f"{_fmt_num(block['avg_sessions_held'])} sessions on average",
        f"- Exits: {exits}",
        f"- Alpha {_fmt_signed_pct(block['avg_alpha'], _PER_FRACTION)} per fill "
        f"({block['alpha_n']} with a benchmark) · sleeve PnL "
        f"{_fmt_signed_pct(block['sleeve_pnl_bps'], _PER_BPS)} (planned tiers) vs "
        f"{_fmt_signed_pct(block['sleeve_pnl_bps_standard_tier'], _PER_BPS)} all standard "
        f"(tier effect {_fmt_signed_pct(block['tier_effect_bps'], _PER_BPS)}; position cap "
        f"binding {block['position_cap_binding']})",
        f"- Ambiguous {block['ambiguous']} of {block['n_filled']} "
        f"({_fmt_pct(block['ambiguous_share'])}) · conservative "
        f"{_fmt_r(block['ev_per_fill_r_conservative'])} per fill "
        f"({_fmt_r(block['conservative_delta_per_fill_r'])} vs heuristic)",
        *_warning(block, ""),
    ]


def _block_line(label: str, block: Mapping[str, Any]) -> list[str]:
    return [
        f"- {label}: n={block['n']} ({block['n_settled']} settled, {block['pending']} pending, "
        f"{block['voided']} void), filled {block['n_filled']} ({_fmt_pct(block['fill_rate'])}), "
        f"win {_fmt_pct(block['win_rate'])}, {_fmt_r(block['ev_per_fill_r'])} per fill, "
        f"{_fmt_r(block['ev_per_plan_r'])} per plan, profit factor "
        f"{_fmt_num(block['profit_factor'])}",
        *_warning(block, "  "),
    ]


def _recommendation_lines(block: Mapping[str, Any]) -> list[str]:
    lines = ["", "Recommendations against the CIO decision (CIO-decided plans with a "
             f"recommendations record: {block['recorded']}; without one: {block['unrecorded']}):"]
    for role, _field, values in _RECOMMENDATION_ROLES:
        for value, sub in _in_order(block["roles"].get(role) or {}, values):
            if not sub["n"]:
                continue
            lines.append(f"- {role} {value}: {sub['n']} (CIO enter {sub['cio_enter']}, "
                         f"CIO no-trade {sub['cio_no_trade']})")
            for label, key in (("entered", "where the CIO entered"),
                               ("declined", "where the CIO declined (counterfactual)")):
                if sub[label]["n"]:
                    lines += _block_line(f"{role} {value} {key}", sub[label])
    return lines


def _variant_lines(variant: str, block: Mapping[str, Any]) -> list[str]:
    d = block["decisions"]
    funnel = " → ".join(
        f"{s['stage']} {s['reached']} reached, {s['rejected']} rejected "
        f"({_fmt_pct(s['rejection_rate'])}), {s['review']} review" for s in block["funnel"])
    lines = [
        "", f"## {variant}", "",
        f"Plans: {d['n_plans']} (enter {d['enter']}, shadow {d['shadow']}, no-trade "
        f"{d['no_trade']}, review {d['review']}; degraded {d['degraded']}, unstaged "
        f"{d['unstaged']}) · already decided {d['already_decided']} · skipped by the book "
        f"{d['skipped_by_book']} · LLM requests {d['llm_requests']}",
        f"- NO_TRADE by stage: {_counts(_in_order(block['no_trade_by_decided_by'], C.STAGES))}",
        "- NO_TRADE by reason (a plan may carry several): "
        f"{_counts(_in_order(block['no_trade_by_reason'], C.REASON_CODES))}",
        f"- REVIEW by reason: {_counts(_in_order(block['review_by_reason'], C.REASON_CODES))}",
        f"- Funnel: {funnel} → passed {block['passed']}",
        "",
        *_block_lines("Evaluated (enter and shadow)", block["evaluated"]),
    ]
    for title, blocks, order in (("By setup", block["by_setup"], C.SETUP_KINDS),
                                 ("By tier", block["by_tier"], C.RISK_TIERS)):
        shown = [(name, sub) for name, sub in _in_order(blocks, order) if sub["n"]]
        if shown:
            lines += ["", f"{title}:"]
            for name, sub in shown:
                lines += _block_line(name, sub)
    if variant == C.VARIANT_STANDARD:
        lines += ["", "Counterfactual (the CIO's NO_TRADE plans scored at tier standard; "
                  "overlapping, correlated samples, never part of the evaluated block):"]
        for stage, sub in _in_order(block["counterfactual"], COUNTERFACTUAL_STAGES):
            lines += _block_line(stage, sub)
        lines.append("Rejections without a counterfactual (degraded or no bracket): "
                     f"{block['rejections_without_counterfactual']}")
        lines += _recommendation_lines(block["recommendations"])
    return lines


def render_swing_summary(summary: Mapping[str, Any]) -> str:
    """``summary.md`` (ruling R-53): the header, the path line, one block per variant, the
    paired and baseline blocks, the PIT labels, and ``TIER_WORDS_LINE`` last."""
    tickers = summary["tickers"]
    llm = summary["llm"]
    if llm is True:
        path = f"{C.VARIANT_QUANT_ONLY} + {C.VARIANT_STANDARD} (--llm)"
    elif llm is False:
        path = C.VARIANT_QUANT_ONLY
    else:
        path = " + ".join(v for v, _ in _in_order(summary["variants"], _SUMMARY_VARIANTS))
        path = path or "none"
    first, last = summary["first_signal_date"], summary["last_signal_date"]
    signals = f"signals {first} … {last}" if first else "no signals"
    lines = [
        f"# Swing Backtest Summary: {summary['backtest_id'] or 'store'}",
        "",
        f"Path: {path} · {len(tickers)} ticker{'' if len(tickers) == 1 else 's'} "
        f"({', '.join(tickers) or 'none'}) · {signals} · as of {summary['as_of'] or 'n/a'}",
    ]
    if summary["cells"]:
        lines.append("Cells: " + "; ".join(
            f"{variant} {_counts(_in_order(counts, C.BACKTEST_CELL_COUNTS))}"
            for variant, counts in _in_order(summary["cells"], _SUMMARY_VARIANTS)))
    lines.append(f"Duplicate records: {summary['duplicates']}")
    pit = summary["pit_counts"]
    flags = [(name, n) for name, n in _in_order(pit, _PIT_COUNT_FLAGS) if n]
    lines.append(f"Source flags: {_counts(flags)}")
    notices = pit["notices_unverified_by_ticker"]
    if notices:
        lines.append(f"{C.NOTICES_UNVERIFIED} by ticker: {_counts(sorted(notices.items()))}")
    if summary["pit_labels"]:
        lines.append("Not point-in-time: " + ", ".join(summary["pit_labels"]))
    for variant, block in _in_order(summary["variants"], _SUMMARY_VARIANTS):
        lines += _variant_lines(variant, block)
    paired = summary["paired"]
    if paired is not None:
        lines += ["", f"## Paired (cells on or after {paired['cutoff']} that both variants "
                  f"answered and the standard path decided: {paired['cells']})", "",
                  f"A {C.VARIANT_STANDARD} {C.ACTION_REVIEW}, {C.ALREADY_DECIDED}, book-only "
                  f"Pre-Gate refusal or unstaged cell is left out (the {C.VARIANT_STANDARD} "
                  "block above counts it).", ""]
        lines += _block_line(f"{C.VARIANT_QUANT_ONLY} where the LLM took the plan",
                             paired["llm_took"])
        lines += _block_line(f"{C.VARIANT_QUANT_ONLY} where the LLM declined",
                             paired["llm_declined"])
        lines += _block_line(C.VARIANT_STANDARD, paired["standard"])
    baseline = summary["random_baseline"]
    if baseline is not None:
        lines += [
            "", "## Random-entry baseline", "",
            f"Seed {baseline['seed']}, {baseline['draws_per_plan']} draws per settled "
            f"{C.VARIANT_QUANT_ONLY} shadow of the same ticker and setup kind: requested "
            f"{baseline['requested']}, drawn {baseline['drawn']}, shortfall "
            f"{baseline['shortfall']}, no bracket {baseline['no_bracket']} (pullback-E1 entries "
            "on random signal sessions, the same bracket rules at tier standard; no event exit "
            "and no invalidation close)",
            *_block_lines("Drawn plans", baseline["block"]),
        ]
    text = "\n".join(lines) + "\n"
    return f"{text}\n{reporting.TIER_WORDS_LINE}\n"


def write_summary_files(run_dir: Path, summary: Mapping[str, Any]) -> Path:
    """``summary.json`` and ``summary.md`` in ``run_dir``, each written atomically; returns the
    JSON file's path."""
    json_path = Path(run_dir) / SUMMARY_JSON_FILENAME
    _write_atomic(json_path, json.dumps(dict(summary), sort_keys=True, indent=2,
                                        ensure_ascii=False, allow_nan=False) + "\n")
    _write_atomic(Path(run_dir) / SUMMARY_MD_FILENAME, render_swing_summary(summary))
    return json_path


# --- the random-entry baseline (spec §6.6 "같은 브래킷 규칙"; rulings R-55, R-77) ------------------

RANDOM_BASELINE_FILENAME = "random_baseline.jsonl"  # a "header" line, then one "draw" line each


def random_rank_key(seed: int, ticker: str, kind: str, d: date) -> str:
    """A draw date's rank: sha256 of ``"<seed>|<ticker>|<kind>|<ISO date>"`` (stable on every
    Python and numpy version), ascending."""
    return hashlib.sha256(f"{seed}|{ticker}|{kind}|{d.isoformat()}".encode()).hexdigest()


def _finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def random_entry_bracket(
    frame: pd.DataFrame, *, market: str, signal_date: date, kind: str
) -> dict | None:
    """The quant pick's bracket rules with the setup detector replaced (ruling R-55): the
    pullback-E1 entry on the signal day's High (``trigger = tick_up(High)``, ``limit =
    max(trigger, floor_tick(trigger + entry_cap_atr x ATR))``) in a synthetic ``kind`` setup,
    gated and ranked by ``brackets.build_menu``; its B1 as a standard-tier plan bracket, with no
    event exit and no invalidation close.

    None when the frame confirmed through ``signal_date`` does not end on it, holds fewer than
    ``RULES.min_history_sessions`` rows or has a non-finite level (ATR, the High and the Close
    > 0 included), or when the menu is empty.
    """
    confirmed = sessions.confirmed_frame(frame, market,
                                         sessions.confirm_time(signal_date, market))
    if (len(confirmed) < max(1, RULES.min_history_sessions)
            or confirmed.index[-1].date() != signal_date):
        return None
    ind = indicators.compute_indicators(confirmed)
    lv = indicators.levels_at(ind)
    levels = ("atr14", "high", "close", "hh55", "hh250", "gap_p99_adverse")
    if not all(_finite_number(lv.get(name)) for name in levels) or min(
            lv["atr14"], lv["high"], lv["close"]) <= 0:  # a zero-priced (halted) session: F2
        return None
    atr = ticks.D(lv["atr14"])
    trigger = ticks.tick_up(ticks.D(lv["high"]), market)
    limit = max(trigger, ticks.floor_tick(trigger + ticks.D(RULES.entry_cap_atr) * atr, market))
    hit = SetupHit(
        setup_id=C.SETUP_IDS[0], kind=kind, time_stop=RULES.time_stop_sessions[kind],
        entries=(EntryCandidate(setups.ENTRY_E1, C.ENTRY_BUY_STOP_LIMIT, trigger, limit),),
        structure_stops=(), invalidation=None, score=0, evidence={},
    )
    close = ticks.D(lv["close"])
    lower, upper = ticks.krx_daily_limits(close) if market == C.MARKET_KR else (None, None)
    ctx = GateContext(market=market, last_close=close, atr=atr, day1_upper=upper,
                      day1_lower=lower, entry_kinds=C.ENTRY_KINDS, signal_date=signal_date,
                      menu_ids=None)
    highs, _ = indicators.confirmed_pivots(ind)
    menu, _ = brackets.build_menu(
        [hit], atr=atr, market=market,
        pivot_highs=[ticks.D(float(ind["High"].iloc[i])) for i in highs],
        hh55=ticks.D(lv["hh55"]), hh250=ticks.D(lv["hh250"]), exit_before_by_ts={}, ctx=ctx,
        check=gates.check_bracket_ctx,
    )
    if not menu:
        return None
    return brackets.plan_bracket(menu[0], market=market, tier=C.TIER_STANDARD,
                                 exit_at_close=None, gap_p99_adverse=lv["gap_p99_adverse"])


def _signal_sessions(days: Sequence[date], bars: pd.DataFrame, index: pd.DataFrame,
                     market: str) -> list[date]:
    """The signal session of each kept grid date -- the last benchmark session confirmed at its
    21:30 KST (``d`` itself in KR, the US session before ``d``) -- when the stock has a bar on
    it; distinct, ascending."""
    index_days = sessions.session_dates(index)
    confirmed = [sessions.confirm_time(d, market) for d in index_days]
    stock_days = set(sessions.session_dates(bars))
    out = set()
    for day in days:
        i = bisect_right(confirmed, sessions.historical_as_of(day))
        if i and index_days[i - 1] in stock_days:
            out.add(index_days[i - 1])
    return sorted(out)


_PRICE_COLUMNS = ("Open", "High", "Low", "Close")  # the bar fields ``simulate_plan`` reads


def _unreadable_sessions(frame: pd.DataFrame, market: str, as_of: datetime) -> list[date]:
    """The sessions confirmed at ``as_of`` that hold a price ``simulate_plan`` cannot read
    (final review F2): present (not NaN, which the simulation reads as a missing bar) but not a
    finite number > 0; ascending."""
    confirmed = sessions.confirmed_frame(frame, market, as_of)
    columns = [confirmed[name] for name in _PRICE_COLUMNS]
    return [day for day, *values in zip(sessions.session_dates(confirmed), *columns, strict=True)
            if any(not pd.isna(v) and not (_finite_number(v) and float(v) > 0) for v in values)]


def _sessions_between(frame: pd.DataFrame, first: date, cut: date | None) -> pd.DataFrame:
    """The rows of ``frame`` dated from ``first`` up to, not including, ``cut``."""
    return frame.loc[[first <= day and (cut is None or day < cut)
                      for day in sessions.session_dates(frame)]]


def _verified_baseline_bars(fetchers: QuantFetchers, ticker: str, bars: pd.DataFrame, *,
                            market: str, as_of: datetime) -> tuple[pd.DataFrame, frozenset[date]]:
    """The random baseline's stock frame and its halted sessions (ruling P-14): the verified
    ``adj`` at ``as_of`` and its ``Volume == 0`` sessions for a KR ticker with ``kr_daily``,
    else ``bars`` unchanged and no halts (the fallback path included)."""
    if market != C.MARKET_KR or fetchers.kr_daily is None:
        return bars, frozenset()
    res = kr_bars.verify_with(fetchers, ticker, bars, as_of=as_of, market=market,
                              realtime=False, use_store=False)
    if res.path != kr_bars.BARS_PATH_VERIFIED or res.adj is None:
        return bars, frozenset()
    adj = res.adj
    halts = frozenset(day for day, volume in zip(sessions.session_dates(adj),
                                                  adj["Volume"].tolist(), strict=True)
                      if volume == 0)
    return adj, halts


def random_baseline(
    records: Sequence[Mapping[str, Any]],
    outcomes: Mapping[str, Mapping[str, Any]],
    grid: Mapping[str, Sequence[date]],
    *,
    fetchers: QuantFetchers,
    end: date,
    as_of: datetime,
) -> dict:
    """``{"header", "draws"}`` of the seed-fixed random-entry baseline (rulings R-55, R-77).

    ``records`` are store records, ``outcomes`` plan_id -> the first outcome's result. For each
    (ticker, setup kind) it draws ``BACKTEST_RANDOM_DRAWS_PER_PLAN`` dates per settled quant-only
    shadow of that ticker and kind from the ticker's signal sessions whose holding window ends by
    ``end``, in ``random_rank_key`` order without replacement (overlap allowed); a session with
    no bracket counts in ``no_bracket`` and the next one is tried. Each draw is scored by
    ``simulate_plan`` at ``as_of`` over the bars read once per ticker.

    A session also counts ``no_bracket`` when a stock or benchmark session from it to the end of
    its holding window holds a price that is present but not a finite number > 0 (final review
    F2; a NaN is the simulation's own missing bar), so one bad row never fails the invocation.
    The simulation reads the two frames from the signal session on, cut before the first such
    session after the holding window (a walk that would reach it stays pending); the rows before
    the signal session change no score, and without a bad row nothing is cut.

    A KR ticker with ``fetchers.kr_daily`` is verified once at ``as_of`` (P4B-2 design §5.11,
    ruling P-14; no minute range, no store) and, on the verified path, drawn and walked on that
    ``adj`` frame, where a session with ``Volume == 0`` (a normalized halt) is never drawn and
    counts as unreadable; a fallback keeps the fetched frame and the rules above.
    """
    plans, _ = _entry_plans(records)
    wanted: Counter[tuple[str, str]] = Counter()
    for record in plans:
        result = outcomes.get(record["plan"].get("plan_id")) or {}
        if (record["key"].get("variant") == C.VARIANT_QUANT_ONLY
                and _evaluated(record, (C.EVAL_SHADOW,))
                and result.get("status") == C.SIM_SETTLED):
            wanted[(record["key"]["ticker"], record["bracket_for_eval"].get("setup"))] += 1
    seed, per_plan = rules.BACKTEST_RANDOM_SEED, rules.BACKTEST_RANDOM_DRAWS_PER_PLAN
    draws: list[dict] = []
    requested = no_bracket = 0
    for ticker in sorted({t for t, kind in wanted if kind in C.SETUP_KINDS}):
        market = C.market_of(ticker)
        bars = fetchers.bars(ticker, as_of=as_of, market=market).frame
        bars, halts = _verified_baseline_bars(fetchers, ticker, bars, market=market, as_of=as_of)
        index = fetchers.bars(fetchers.benchmark(ticker), as_of=as_of, market=market).frame
        signal_sessions = [s for s in _signal_sessions(grid.get(ticker, ()), bars, index, market)
                           if s not in halts]
        unreadable = sorted({*_unreadable_sessions(bars, market, as_of),
                             *_unreadable_sessions(index, market, as_of), *halts})
        for kind in C.SETUP_KINDS:
            need = per_plan * wanted[(ticker, kind)]
            if not need:
                continue
            requested += need
            time_stop = RULES.time_stop_sessions[kind]
            population = sorted(
                (s for s in signal_sessions if sessions.holding_window(s, time_stop)[1] <= end),
                key=lambda s, k=kind, t=ticker: random_rank_key(seed, t, k, s),
            )
            got = 0
            for signal in population:
                if got == need:
                    break
                later = unreadable[bisect_left(unreadable, signal):]
                cut = later[0] if later else None
                window_end = sessions.holding_window(signal, time_stop)[1]
                bracket = (None if cut is not None and cut <= window_end
                           else random_entry_bracket(bars, market=market, signal_date=signal,
                                                     kind=kind))
                if bracket is None:
                    no_bracket += 1
                    continue
                pseudo = {"key": {"signal_date": signal.isoformat()}, "plan": {"market": market},
                          "bracket_for_eval": bracket, "brief_digest": None}
                result = simulate_plan(pseudo, _sessions_between(bars, signal, cut),
                                       _sessions_between(index, signal, cut), as_of=as_of)
                draws.append({
                    "type": "draw", "ticker": ticker, "setup": kind,
                    "signal_date": signal.isoformat(),
                    "rank_key": random_rank_key(seed, ticker, kind, signal), "bracket": bracket,
                    "result": result.to_state(),
                })
                got += 1
    header = {
        "type": "header", "seed": seed, "draws_per_plan": per_plan,
        "requested": requested, "drawn": len(draws), "shortfall": requested - len(draws),
        "no_bracket": no_bracket, "as_of": as_of.isoformat(),
    }
    return {"header": header, "draws": draws}


def _baseline_line(obj: Mapping[str, Any]) -> str:
    return json.dumps(dict(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def write_random_baseline(run_dir: Path, baseline: Mapping[str, Any]) -> Path:
    """``random_baseline.jsonl``: the header line, then one line per draw; rewritten whole
    (atomically) on every invocation."""
    path = Path(run_dir) / RANDOM_BASELINE_FILENAME
    lines = [baseline["header"], *baseline["draws"]]
    _write_atomic(path, "".join(_baseline_line(obj) + "\n" for obj in lines))
    return path


def _read_random_baseline(run_dir: Path) -> dict | None:
    """``summary["random_baseline"]``: the header fields but ``type`` plus the BLOCK over the
    draws; None without the file."""
    path = Path(run_dir) / RANDOM_BASELINE_FILENAME
    if not path.is_file():
        return None
    header, draws = None, []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj.get("type") == "header" and header is None:
            header = obj
        elif obj.get("type") == "draw":
            draws.append(obj)
    if header is None:
        return None
    block = metric_block([({"bracket_for_eval": d["bracket"]}, d["result"]) for d in draws])
    return {**{k: v for k, v in header.items() if k != "type"}, "block": block}


def _no_arm(mode: str, cell: CellRef | None) -> None:
    return None


class _Run:
    """One invocation over one run directory (inside the run lock and ``run_config``)."""

    def __init__(self, request: BacktestRequest, *, cfg: Mapping[str, Any], run_dir: Path,
                 backtest_id: str, clock: Callable[[], datetime], run_id: str,
                 sources: BacktestSourcesLike, trace: int,
                 arm: Callable[[str, CellRef | None], None]) -> None:
        self.request, self.cfg, self.run_dir, self.backtest_id = request, cfg, run_dir, backtest_id
        self.clock, self.run_id, self.sources, self.trace, self.arm = (
            clock, run_id, sources, trace, arm)
        self.cells_path = run_dir / CELLS_FILENAME
        self.store = SwingStore(run_dir / RUN_STORE_FILENAME)
        self.skipped = dict.fromkeys(C.BACKTEST_CELL_STATUSES, 0)
        self.cells_run = 0
        self.llm_requests = 0
        self.llm_misses = 0
        self.llm_errors = 0  # consecutive fresh standard cells that hit LLM_ERROR (R-45)

    def _trace(self, cell: CellRef, what: str, detail: str) -> None:
        if self.trace >= 1:
            stamp = self.clock().astimezone(sessions.KST).strftime("%H:%M:%S")
            sys.stderr.write(f"[swing {stamp}] {C.MODE_BACKTEST} {cell.date.isoformat()} "
                             f"{cell.ticker} {cell.variant} {what} {detail}\n")

    def _ledger(self, *, say: bool = False) -> list[dict]:
        """This run's ledger lines (``run_ledger``); with ``say`` the other valid lines are
        named on one stderr line (once per invocation: final review M4)."""
        ledger, foreign = run_ledger(self.cells_path, self.request, self.backtest_id)
        if say and foreign:
            shown = ", ".join(str(n) for n in foreign[:_FOREIGN_LINES_SHOWN])
            more = ", ..." if len(foreign) > _FOREIGN_LINES_SHOWN else ""
            _say(f"{CELLS_FILENAME}: {len(foreign)} lines not of run {self.backtest_id} "
                 f"ignored (lines {shown}{more})")
        return ledger

    def _settle(self, as_of: datetime, fetchers: QuantFetchers) -> None:
        settle_all(self.store, as_of=as_of, fetchers=fetchers, run_id=self.run_id,
                   now=self.clock())

    def _refuse_a_changed_grid(self, todo: Mapping[str, Sequence[date]],
                               horizon: datetime | None) -> None:
        """Stop before any work when an undecided cell is dated before what the run directory
        already holds (ruling R-44): the grid gained a date after a later settle, so that
        cell's pending set (ALREADY_IN_SWING) would not be point in time."""
        first = min((day for days in todo.values() for day in days), default=None)
        if first is None or horizon is None or sessions.historical_as_of(first) >= horizon:
            return
        message = (f"run {self.backtest_id} already holds results after {first.isoformat()} "
                   "(the grid changed); delete it to start afresh")
        _say(message)
        raise BacktestStopped(message)

    def _skip(self, cell: CellRef, status: str, detail: str, done: set[CellRef]) -> None:
        record = cell_record(backtest_id=self.backtest_id, run_id=self.run_id, cell=cell,
                             status=status, detail=detail, at=self.clock())
        append_cell_line(self.cells_path, record)
        done.add(cell)
        self.skipped[status] += 1
        self._trace(cell, status, detail)

    def _run_cell(self, graph: SwingTradingGraph, cell: CellRef, done: set[CellRef]) -> None:
        self.arm(C.MODE_ENTRY, cell)
        with _reported(cell.ticker, cell.date), run_config(
            {**self.cfg, "news_region": news_region_for_ticker(cell.ticker)}
        ):
            result = graph.run_entry(
                cell.ticker,
                cell.date.isoformat(),
                as_of=sessions.historical_as_of(cell.date),
                book=None,
                flags=cell_flags(cell.variant, self.trace),
                run_id=self.run_id,
            )
        done.add(cell)
        self.cells_run += 1
        llm = result.stats.get("llm") or {}
        self.llm_requests += int(llm.get("requests") or 0)
        self.llm_misses += len(llm.get("misses") or ())
        payload = result.payload
        self._trace(cell, payload["action"], ",".join(payload["reason_codes"]) or "-")
        if cell.variant == C.VARIANT_STANDARD:
            self._count_llm_error(result)

    def _count_llm_error(self, result: SwingRunResult) -> None:
        """The ``--llm`` breaker (rulings R-45, R-74): only standard cells move it."""
        self.llm_errors = self.llm_errors + 1 if llm_error_cell(result) else 0
        if self.llm_errors >= rules.BACKTEST_LLM_ERROR_BREAKER:
            message = f"{MISS_LLM_ERROR} circuit open after {self.llm_errors} cells"
            _say(message)
            raise BacktestHalted(message)

    def _refused_pre_cutoff(self, cell: CellRef) -> bool:
        return cell.variant == C.VARIANT_STANDARD and cell.date < llm_cutoff()

    def execute(self) -> BacktestResult:
        request, tickers = self.request, self.request.tickers
        variants = variants_for(request)
        self.arm(C.MODE_ENTRY, None)
        fetchers = self.sources.fetchers()
        grid: dict[str, list[date]] = {}
        for ticker in tickers:
            with _reported(ticker, None):
                grid.update(build_grid((ticker,), request.start, request.end, fetchers))
        records, ledger = list(self.store.iter_records()), self._ledger(say=True)
        done = completed_cells(records, ledger)
        complete_before = len(done)
        todo = {ticker: [day for day in days
                         if any(CellRef(day, ticker, v) not in done for v in variants)]
                for ticker, days in grid.items()}
        self._refuse_a_changed_grid(todo, run_horizon(records, ledger))
        for ticker in tickers:
            if C.market_of(ticker) == C.MARKET_KR and todo[ticker]:  # a done ticker: no DART
                self.arm(C.MODE_ENTRY, None)
                with _reported(ticker, None):
                    self.sources.prefetch(ticker, first=grid[ticker][0], last=grid[ticker][-1])
        graph = SwingTradingGraph(
            dict(self.cfg),
            store=self.store,
            ops_store=self.store,
            clock=self.clock,
            fetchers=fetchers,
            trace=self.trace,
            report_dirs=functools.partial(reporting.backtest_report_dir, self.run_dir),
        )
        if request.llm and any(day >= llm_cutoff() and CellRef(day, ticker, C.VARIANT_STANDARD)
                               not in done for ticker, days in grid.items() for day in days):
            with _reported(None, None):  # missing ADC or GCP settings fail before any cell (R-52)
                graph.workflow(C.VARIANT_STANDARD)
        kept = {ticker: set(days) for ticker, days in grid.items()}
        for day in grid_dates(grid):
            self.arm(C.MODE_SETTLE, None)
            with _reported(None, day):
                stop = self.sources.retry_failed()
                if stop is not None:  # OpenDART unreachable: the date retried no more (M2)
                    _say(f"{stop.ticker} {day.isoformat()} DART {stop.detail}: retries stopped "
                         f"for this date ({stop.failed} failed lists kept until the next date)")
                self._settle(sessions.historical_as_of(day), fetchers)
            pending = [r for r in self.store.view().pending_for_settlement()
                       if r.get("eval_source") in (C.EVAL_ENTER, C.EVAL_SHADOW)]
            for ticker in tickers:
                if day not in kept[ticker]:
                    continue
                for variant in variants:
                    cell = CellRef(day, ticker, variant)
                    if cell in done:
                        continue
                    if self._refused_pre_cutoff(cell):
                        detail = LLM_CUTOFF_DETAIL.format(cutoff=llm_cutoff().isoformat())
                        self._skip(cell, C.CONTAMINATED_PRE_CUTOFF, detail, done)
                        continue
                    blocker = next((r for r in pending if r["key"]["ticker"] == ticker
                                    and r["key"]["variant"] == variant), None)
                    if blocker is not None:
                        self._skip(cell, C.ALREADY_IN_SWING, blocker["plan"]["plan_id"], done)
                        continue
                    self._run_cell(graph, cell, done)
        refused = self.skipped[C.CONTAMINATED_PRE_CUTOFF]
        if refused:
            sys.stderr.write(
                f"swing {C.MODE_BACKTEST}: {refused} {C.VARIANT_STANDARD} cells "
                f"{LLM_CUTOFF_DETAIL.format(cutoff=llm_cutoff().isoformat())} refused "
                f"({C.CONTAMINATED_PRE_CUTOFF})\n")
        self.arm(C.MODE_SETTLE, None)
        as_of = self.clock()
        with _reported(None, None):
            self._settle(as_of, fetchers)
        self.arm(C.MODE_SETTLE, None)  # every finish phase gets its own alarm (R-46)
        with _reported(None, None):
            records = list(self.store.iter_records())
            baseline = random_baseline(records, _first_outcomes(records), grid,
                                       fetchers=fetchers, end=request.end, as_of=as_of)
            write_random_baseline(self.run_dir, baseline)
        self.arm(C.MODE_SETTLE, None)
        with _reported(None, None):
            summary = summarize_swing(self.run_dir, as_of=as_of, request=request)
            summary_path = write_summary_files(self.run_dir, summary)
        stats = {
            "cells_run": self.cells_run,
            "cells_skipped": dict(self.skipped),
            "cells_complete_before": complete_before,
            "llm": {"requests": self.llm_requests, "misses": self.llm_misses},
            "requests": self.sources.stats(),
        }
        cells = cell_counts(self.store.iter_records(), self._ledger())
        return BacktestResult(self.backtest_id, self.run_dir, cells, as_of, summary_path, stats)


def run_swing_backtest(
    request: BacktestRequest,
    *,
    cfg: Mapping[str, Any],
    clock: Callable[[], datetime],
    run_id: str,
    sources: BacktestSourcesLike,
    trace: int = 0,
    arm: Callable[[str, CellRef | None], None] | None = None,
) -> BacktestResult:
    """Run (or resume) one backtest (ruling R-71); ``cfg`` is the runner's swing config, whose
    ``swing_root`` is the operational one. ``arm(mode, cell)`` is called before the grid and
    each prefetch, every date's settle, every cell and each finish phase (ruling R-46)."""
    backtest_id = backtest_id_for(request)
    run_dir = run_dir_for(Path(cfg["swing_root"]), backtest_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    with run_lock(run_dir, backtest_id):
        write_manifest(run_dir, request, backtest_id)
        cells_path = run_dir / CELLS_FILENAME
        if not cells_path.exists():
            with open(cells_path, "a", encoding="utf-8"):
                pass  # created empty: the timeout handler appends without O_CREAT (R-46)
        cfg_bt = {**cfg, "swing_root": str(run_dir)}
        with run_config(cfg_bt):
            return _Run(request, cfg=cfg_bt, run_dir=run_dir, backtest_id=backtest_id,
                        clock=clock, run_id=run_id, sources=sources, trace=trace,
                        arm=arm or _no_arm).execute()
