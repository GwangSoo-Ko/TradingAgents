"""Swing runner: validate a request, run it behind the stdout firewall, print the contract.

``main(argv, *, environ, clock)`` follows spec §2.8 in order: platform -> argv -> ticker
and market -> environment, config and clock -> date -> book -> (firewall + alarm) ->
execute -> re-validate -> guard -> contract lines. Every input problem is rc 3 with one
``SWING_INPUT_ERROR: <CODE> <detail>`` line on stderr and nothing written (an error after
§2.8 step 5 -- a date or book code, or a manage lookup code ``ENTRY_PLAN_NOT_FOUND`` /
``ENTRY_PLAN_NOT_EXECUTABLE`` -- may leave the empty ``<swing_cache>/yfinance`` directory);
usage errors are rc 2; anything unexpected (timeout, guard, report/store failure) is rc 1.
stdout is empty unless rc is 0.

P2 (§10): standard ``entry`` runs the LLM ENTRY workflow and ``entry --quant-only`` the
deterministic quant workflow, both through ``SwingTradingGraph.run_entry``; ``settle`` scores
the operational store; ``manage`` (P3) looks up the stored ENTER of its position before the
firewall (rc 3 without one) and runs the deterministic manage workflow through
``SwingTradingGraph.run_manage``. Every swing module is imported here, at module top, so a
deploy that swaps the tree mid-run cannot mix code versions inside one run (§2.1, §5.9 A17).

P4A (§6.6): ``backtest TICKERS --start DATE --end DATE [--llm]`` is an operator command with a
path of its own (``prepare_backtest``, ``_run_backtest``, ``emit_backtest``) beside the
untouched entry/manage/settle path: the same rc 3 ladder, the firewall for the whole run, an
alarm the engine re-arms per cell (``_BacktestAlarm``) and one ``SWING_BACKTEST_JSON:`` line.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
import time
import traceback
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import tradingagents.swing.agents.catalyst_analyst  # noqa: F401
import tradingagents.swing.agents.debaters  # noqa: F401
import tradingagents.swing.agents.decision_facts  # noqa: F401
import tradingagents.swing.agents.llm  # noqa: F401
import tradingagents.swing.agents.miss_detail  # noqa: F401
import tradingagents.swing.agents.picks  # noqa: F401
import tradingagents.swing.agents.portfolio_manager  # noqa: F401
import tradingagents.swing.agents.prompts  # noqa: F401
import tradingagents.swing.agents.risk_critic  # noqa: F401
import tradingagents.swing.agents.sentiment  # noqa: F401
import tradingagents.swing.agents.setup_analyst  # noqa: F401
import tradingagents.swing.agents.trader  # noqa: F401
import tradingagents.swing.backtest  # noqa: F401
import tradingagents.swing.evaluate  # noqa: F401 — §2.1: every swing module loads at start
import tradingagents.swing.quant.brackets  # noqa: F401
import tradingagents.swing.quant.brief  # noqa: F401
import tradingagents.swing.quant.builder  # noqa: F401
import tradingagents.swing.quant.events  # noqa: F401
import tradingagents.swing.quant.gates  # noqa: F401
import tradingagents.swing.quant.indicators  # noqa: F401
import tradingagents.swing.quant.kr_bars  # noqa: F401
import tradingagents.swing.quant.kr_signals  # noqa: F401
import tradingagents.swing.quant.manage  # noqa: F401
import tradingagents.swing.quant.regime  # noqa: F401
import tradingagents.swing.quant.rs  # noqa: F401
import tradingagents.swing.quant.setups  # noqa: F401
import tradingagents.swing.quant.types  # noqa: F401
import tradingagents.swing.render  # noqa: F401
import tradingagents.swing.settle  # noqa: F401
import tradingagents.swing.setup  # noqa: F401
import tradingagents.swing.state  # noqa: F401
import tradingagents.swing.validator  # noqa: F401
from tradingagents.dataflows.config import run_config
from tradingagents.dataflows.swing_bars import YF_CACHE_DIRNAME, configure_yfinance_cache
from tradingagents.dataflows.symbols import safe_ticker_component
from tradingagents.default_config import news_region_for_ticker
from tradingagents.swing import (  # noqa: F401  (reason_text: imported eagerly, §2.1)
    backtest,
    book,
    config,
    contract as C,
    output,
    reason_text,
    reporting,
    rules,
    schemas,
    store,
)
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import builder, sessions, ticks  # noqa: F401  (ticks: eager, §2.1)
from tradingagents.swing.store import SwingStore, operational_store_path


class InputError(Exception):
    """A request the runner refuses before doing any work (rc 3)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code} {detail}".rstrip())
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RunContext:
    mode: str
    ticker: str | None
    market: str | None
    trade_date: date | None
    as_of: datetime
    flags: C.RunFlags
    cfg: dict
    roots: config.SwingRoots
    book: book.ParsedBook | None
    position_id: str | None
    clock: Callable[[], datetime]
    run_id: str
    store_path: Path
    started_monotonic: float
    entry_record: dict | None = None  # manage: the stored ENTER record of the position
    ops_view: store.StoreView | None = None  # manage: the one parse of the operational store


@dataclass(frozen=True)
class RunOutcome:
    mode: str
    payload: dict
    report_path: Path | None
    replayed: bool = False
    stats: dict = field(default_factory=dict)


class _HelpToStderr(argparse.Action):
    """``-h/--help``: the help text goes to stderr (stdout is the contract) and rc is 2."""

    def __init__(self, option_strings: list[str], dest: str = argparse.SUPPRESS,
                 default: Any = argparse.SUPPRESS, help: str | None = None):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0,
                         help=help)

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
                 values: Any, option_string: str | None = None) -> None:
        parser.print_help(sys.stderr)
        parser.exit(C.RC_USAGE)


_MODE_HELP = {C.MODE_ENTRY: "decide a new swing entry for TICKER",
              C.MODE_MANAGE: "review the open swing position POSITION_ID",
              C.MODE_SETTLE: "settle pending swing plans",
              C.MODE_BACKTEST: "run an operator backtest of TICKERS over --start .. --end "
                               "(spec §6.6)"}
_DESCRIPTION = ("Swing pipeline (docs/INTEGRATION.md §1c). DATE is YYYYMMDD or YYYY-MM-DD and "
                "defaults to today in Asia/Seoul.")


def _add_help(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-h", "--help", action=_HelpToStderr, help="show this help on stderr")


def _add_mode_arguments(parser: argparse.ArgumentParser, mode: str) -> None:
    _add_help(parser)
    if mode == C.MODE_BACKTEST:  # no DATE, --quant-only, --historical or --dev (ruling R-32)
        parser.add_argument("tickers")
        parser.add_argument("--start", required=True)
        parser.add_argument("--end", required=True)
        parser.add_argument("--llm", action="store_true")
        parser.add_argument("--trace", type=int, choices=(0, 1, 2), default=0)
        return
    if mode in C.MODES:
        parser.add_argument("ticker")
    if mode == C.MODE_MANAGE:
        parser.add_argument("position_id")
    parser.add_argument("date", nargs="?")
    if mode == C.MODE_ENTRY:
        parser.add_argument("--quant-only", action="store_true")
        parser.add_argument("--historical", action="store_true")
    if mode in C.MODES:
        parser.add_argument("--dev", action="store_true")
    parser.add_argument("--trace", type=int, choices=(0, 1, 2), default=0)


def build_parser() -> argparse.ArgumentParser:
    """The top-level parser: usage, ``-h`` and unknown or missing modes."""
    parser = argparse.ArgumentParser(prog="swing_main.py", add_help=False,
                                     description=_DESCRIPTION)
    _add_help(parser)
    sub = parser.add_subparsers(dest="mode", required=True,
                                metavar="{entry,manage,settle,backtest}")
    for mode in C.RUN_MODES:
        _add_mode_arguments(sub.add_parser(mode, add_help=False, help=_MODE_HELP[mode],
                                           description=_MODE_HELP[mode]), mode)
    return parser


def _mode_parser(mode: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"swing_main.py {mode}", add_help=False,
                                     description=_MODE_HELP[mode])
    _add_mode_arguments(parser, mode)
    return parser


def parse_argv(argv: list[str]) -> argparse.Namespace:
    """argv -> Namespace(mode, ...). A known mode is parsed by its own parser with
    ``parse_intermixed_args``, so a DATE after the flags parses the same on Python 3.10-3.13
    (subparsers only intermix from 3.12 on); anything else goes to ``build_parser``."""
    if argv and argv[0] in C.RUN_MODES:
        ns = _mode_parser(argv[0]).parse_intermixed_args(argv[1:])
        ns.mode = argv[0]
        return ns
    return build_parser().parse_args(argv)


def _platform_supported() -> bool:
    return os.name == "posix" and hasattr(signal, "SIGALRM")


def _timeout_seconds(mode: str) -> int:
    return int(rules.RULES.run_timeout_s[mode])


def _flags(ns: argparse.Namespace, live_level: str) -> C.RunFlags:
    if ns.mode == C.MODE_ENTRY:
        return C.RunFlags(live_level, quant_only=ns.quant_only, historical=ns.historical,
                          dev=ns.dev, trace=ns.trace)
    if ns.mode == C.MODE_MANAGE:
        return C.RunFlags(live_level, dev=ns.dev, trace=ns.trace)
    return C.RunFlags(live_level, historical=ns.date is not None, trace=ns.trace)


def _check_ticker(ticker: str) -> str:
    try:
        safe_ticker_component(ticker)
    except ValueError:
        raise InputError(C.TICKER_INVALID, f"{ticker!r} is not safe in a path") from None
    try:
        return C.market_of(ticker)
    except ValueError:
        raise InputError(C.ASSET_UNSUPPORTED,
                         f"{ticker!r} matches neither the KR nor the US ticker rule") from None


def _resolve_date(mode: str, raw: str | None, flags: C.RunFlags,
                  now: datetime) -> tuple[date | None, datetime]:
    """(trade_date, as_of) per §2.8 step 6; settle without DATE has no trade date."""
    today = sessions.kst_date(now)
    if raw is None:
        if mode == C.MODE_SETTLE:
            return None, now
        day = today
    else:
        try:
            day = sessions.parse_date_arg(raw)
        except ValueError:
            raise InputError(C.DATE_INVALID, f"{raw!r} is not YYYYMMDD or YYYY-MM-DD") from None
    if day < sessions.EARLIEST_RUN_DATE:
        raise InputError(C.DATE_INVALID, f"{day.isoformat()} is before "
                                         f"{sessions.EARLIEST_RUN_DATE.isoformat()}")
    if day > today:
        raise InputError(C.DATE_INVALID, f"{day.isoformat()} is after today "
                                         f"{today.isoformat()} (Asia/Seoul)")
    if C.is_realtime(flags):
        if day not in (today, today - timedelta(days=1)):
            raise InputError(C.DATE_OUT_OF_REALTIME_RANGE,
                             f"{day.isoformat()} is neither today nor yesterday (Asia/Seoul)")
        return day, now
    as_of = sessions.historical_as_of(day)
    if as_of > now:
        raise InputError(C.DATE_INVALID, f"historical as_of {as_of.isoformat()} is after the "
                                         f"clock {now.isoformat()}")
    return day, as_of


def prepare(ns: argparse.Namespace, environ: Mapping[str, str],
            clock: Callable[[], datetime] | None) -> RunContext:
    """§2.8 steps 2-7; raises InputError/SwingConfigError/BookError.

    Writes nothing except step 5's ``<swing_cache>/yfinance`` directory (created by
    ``configure_yfinance_cache``, empty until yfinance writes its caches).
    """
    mode = ns.mode
    ticker = getattr(ns, "ticker", None)
    market = None if mode == C.MODE_SETTLE else _check_ticker(ticker)
    live_level = config.resolve_live_level(environ)
    run_clock = config.resolve_clock(environ, live_level, clock)
    flags = _flags(ns, live_level)
    roots = config.resolve_roots(environ, flags)
    cfg = config.build_swing_config(environ, flags)
    config.validate_swing_config(cfg, lt_results_dir=roots.lt_results_dir,
                                 lt_cache_dir=roots.lt_cache_dir)
    # §2.8 step 5: move yfinance's sqlite caches under <swing_cache> before any yfinance use
    # (peek, replay, settle and the quant sources all come later). I8: never under HOME.
    configure_yfinance_cache(roots.swing_cache / YF_CACHE_DIRNAME)
    now = run_clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise RuntimeError("the swing clock must return an aware datetime")
    trade_date, as_of = _resolve_date(mode, ns.date, flags, now)
    raw_book = config.env_value(environ, C.ENV_SWING_BOOK)
    stale_now = now if C.is_realtime(flags) else None
    parsed = None
    position_id = None
    entry_record = ops_view = None
    if mode == C.MODE_ENTRY:
        parsed = book.parse_book(raw_book, required=not (flags.historical or flags.dev),
                                 now=stale_now)
    elif mode == C.MODE_MANAGE:
        parsed = book.parse_book(raw_book, required=True, now=stale_now)
        position = book.find_position(parsed, ns.position_id, ticker)
        book.manage_stop_price(position, market)
        position_id = position.position_id
        ops_view = SwingStore(operational_store_path(roots.swing_root)).view()
        entry_record = _entry_record(ops_view, position, ticker)
    if mode == C.MODE_SETTLE:
        store_path = store.operational_store_path(roots.swing_root)
    else:
        store_path = store.store_path_for(roots.swing_root, flags)
    return RunContext(mode=mode, ticker=ticker, market=market, trade_date=trade_date,
                      as_of=as_of, flags=flags, cfg=cfg, roots=roots, book=parsed,
                      position_id=position_id, clock=run_clock, run_id=uuid.uuid4().hex,
                      store_path=store_path, started_monotonic=time.monotonic(),
                      entry_record=entry_record, ops_view=ops_view)


def _entry_record(view: store.StoreView, position: book.OpenPosition, ticker: str) -> dict:
    """The stored ENTER this position was opened from (rulings R-05 … R-08); rc 3 otherwise."""
    record = view.entry_plan(position.entry_plan_id)
    if record is None or record["plan"].get("ticker") != ticker:
        raise InputError(C.ENTRY_PLAN_NOT_FOUND, f"no entry plan {position.entry_plan_id} for "
                                                 f"{ticker} in the operational store")
    plan, key = record["plan"], record.get("key")
    if (not isinstance(key, Mapping) or key.get("variant") != C.VARIANT_STANDARD
            or plan.get("action") != C.ACTION_ENTER):
        raise InputError(C.ENTRY_PLAN_NOT_EXECUTABLE,
                         f"entry plan {position.entry_plan_id} is not a standard-variant ENTER")
    try:
        enter = schemas.SwingEntryPlan.model_validate(plan)
    except (TypeError, ValueError):
        raise InputError(C.ENTRY_PLAN_NOT_EXECUTABLE,
                         f"entry plan {position.entry_plan_id} does not validate") from None
    fill = position.fill_date.isoformat()
    if position.fill_date <= enter.signal_date:
        raise book.BookError(
            C.BOOK_INVALID,
            f"positions[{position.position_id}].fill_date {fill} is not after its entry "
            f"plan's signal session {enter.signal_date.isoformat()}",
        )
    # A13: alpha-pulse drops an ENTER whose first session is after its stale_after (A6 fills it
    # on that first session only), so a later fill is not this plan's (ruling R-07)
    if position.fill_date > enter.stale_after.date():
        raise book.BookError(
            C.BOOK_INVALID,
            f"positions[{position.position_id}].fill_date {fill} is after its entry plan's "
            f"stale_after {enter.stale_after.date().isoformat()}",
        )
    return record


def execute(ctx: RunContext) -> RunOutcome:
    """Dispatch one validated request (§2.8 step 9): every entry and manage runs a workflow."""
    if ctx.mode == C.MODE_ENTRY:
        return _graph_entry(ctx)  # standard: the LLM workflow; --quant-only: the quant one
    if ctx.mode == C.MODE_MANAGE:
        return _graph_manage(ctx)
    return _graph_settle(ctx)


def _swing_graph(ctx: RunContext) -> SwingTradingGraph:
    return SwingTradingGraph(
        ctx.cfg,
        store=SwingStore(ctx.store_path),
        ops_store=SwingStore(operational_store_path(ctx.roots.swing_root)),
        clock=ctx.clock,
        trace=ctx.flags.trace,
    )


def _graph_entry(ctx: RunContext) -> RunOutcome:
    """Standard or ``--quant-only`` entry through ``SwingTradingGraph.run_entry``: the graph
    picks the workflow from ``ctx.flags``; a replay builds no workflow and no LLM client."""
    result = _swing_graph(ctx).run_entry(
        ctx.ticker,
        ctx.trade_date.isoformat(),
        as_of=ctx.as_of,
        book=ctx.book,
        flags=ctx.flags,
        run_id=ctx.run_id,
    )
    return RunOutcome(mode=ctx.mode, payload=result.payload, report_path=result.report_path,
                      replayed=result.replayed, stats=dict(result.stats))


def _graph_manage(ctx: RunContext) -> RunOutcome:
    """MANAGE through ``SwingTradingGraph.run_manage`` over the entry record ``prepare`` found."""
    result = _swing_graph(ctx).run_manage(
        ctx.ticker,
        ctx.trade_date.isoformat(),
        ctx.position_id,
        as_of=ctx.as_of,
        book=ctx.book,
        flags=ctx.flags,
        run_id=ctx.run_id,
        entry_record=ctx.entry_record,
        ops_view=ctx.ops_view,
    )
    return RunOutcome(mode=ctx.mode, payload=result.payload, report_path=result.report_path,
                      replayed=result.replayed, stats=dict(result.stats))


def _graph_settle(ctx: RunContext) -> RunOutcome:
    # only an operational settle (no DATE, or DATE = today's KST date) verifies KR bars
    # realtime and writes the KR bar store (P-13, design §5.9)
    persist_kr_bars = (not ctx.flags.historical) or ctx.trade_date == sessions.kst_date(ctx.clock())
    summary = _swing_graph(ctx).settle(as_of=ctx.as_of, run_id=ctx.run_id,
                                       persist_kr_bars=persist_kr_bars)
    return RunOutcome(mode=ctx.mode, payload=summary.model_dump(mode="json"), report_path=None,
                      stats={"sources": {}, "llm": {"requests": 0, "misses": []}})


def _stats_body(ctx: RunContext, outcome: RunOutcome) -> dict:
    """SWING_STATS (§2.8 step 12): the run's source statuses come from the graph's stats."""
    return {
        "mode": ctx.mode,
        "ticker": ctx.ticker,
        "outcome": outcome.payload.get("action", ctx.mode),
        "run_id": ctx.run_id,
        "wall_s": round(time.monotonic() - ctx.started_monotonic, 3),
        "replayed": outcome.replayed,
        "sources": outcome.stats.get("sources", outcome.payload.get("sources", {})),
        "llm": outcome.stats.get("llm", {"requests": 0, "misses": []}),
        # §3.1: the failure kind (DART RATE_LIMITED / KEY_ERROR / OTHER, budget, …) for alerts
        "source_detail": outcome.stats.get("source_detail", {}),
    }


_MODELS = {C.MODE_ENTRY: schemas.SwingEntryPlan, C.MODE_MANAGE: schemas.SwingManagePlan,
           C.MODE_SETTLE: schemas.SwingSettleSummary}


def emit(ctx: RunContext, outcome: RunOutcome, firewall: output.StdoutFirewall) -> None:
    """§2.8 steps 10-12: re-validate, format, guard, write the contract lines, then stats."""
    model = _MODELS[ctx.mode].model_validate(outcome.payload)
    if C.canonical_json(model.model_dump(mode="json")) != C.canonical_json(outcome.payload):
        raise RuntimeError("the payload is not the canonical dump of its model")
    lines = output.format_contract_lines(ctx.mode, payload=outcome.payload,
                                         report_path=outcome.report_path)
    output.guard_lines(lines, mode=ctx.mode)
    firewall.write_contract_lines(lines)
    # The contract lines are out: a diagnostics failure must not turn rc 0 into rc 1.
    with contextlib.suppress(OSError, TypeError, ValueError):
        output.stderr_line(C.STATS_PREFIX, _stats_body(ctx, outcome))


def _on_timeout(ctx: RunContext) -> None:
    """SIGALRM: marker on fd 2, one unlocked audit record, ``os._exit(1)``. Never the lock."""
    try:
        message = f"{C.TIMEOUT_MARKER} {ctx.mode} exceeded {_timeout_seconds(ctx.mode)}s\n"
        os.write(2, message.encode("ascii", errors="replace"))
        record = store.timeout_record(run_id=ctx.run_id, mode=ctx.mode, ticker=ctx.ticker,
                                      at=ctx.clock())
        store.append_timeout_record(ctx.store_path, record)
    except BaseException:  # the exit below must happen whatever failed
        pass
    finally:
        os._exit(C.RC_FAILURE)


def _install_alarm(ctx: RunContext) -> Callable[[], None]:
    def handler(signum: int, frame: Any) -> None:
        _on_timeout(ctx)

    previous = signal.signal(signal.SIGALRM, handler)
    signal.alarm(_timeout_seconds(ctx.mode))

    def restore() -> None:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous if previous is not None else signal.SIG_DFL)

    return restore


def _run(ctx: RunContext) -> int:
    firewall = output.StdoutFirewall()
    try:
        with firewall:
            restore = _install_alarm(ctx)
            try:
                run_cfg = {**ctx.cfg, "news_region": news_region_for_ticker(ctx.ticker or "")}
                with run_config(run_cfg):
                    outcome = execute(ctx)
            finally:
                restore()
            emit(ctx, outcome, firewall)
    except output.GuardViolation as exc:
        output.stderr_line("swing: output guard refused the contract lines: ", exc.reason)
        return C.RC_FAILURE
    except KeyboardInterrupt:
        raise
    except BaseException:  # rc 1 with the traceback, a SystemExit(0) too; stdout stays empty
        traceback.print_exc(file=sys.stderr)
        return C.RC_FAILURE
    return C.RC_OK


# --- backtest (§6.6, P4A; rulings R-32 … R-34, R-46, R-62, R-66, R-74, R-78) ----------------


@dataclass(frozen=True)
class BacktestContext:
    request: backtest.BacktestRequest
    cfg: dict
    roots: config.SwingRoots
    clock: Callable[[], datetime]
    run_id: str
    trace: int
    started_monotonic: float
    backtest_id: str
    run_dir: Path


def _backtest_tickers(raw: str) -> list[str]:
    """TICKERS split on ``,``: each item in argv order is non-empty, a market ticker, and new."""
    tickers: list[str] = []
    for item in raw.split(","):
        if not item:
            raise InputError(C.TICKER_INVALID, f"tickers {raw!r} have an empty item")
        _check_ticker(item)
        if item in tickers:
            raise InputError(C.TICKER_INVALID, f"ticker {item!r} is listed twice")
        tickers.append(item)
    return tickers


def _backtest_date(raw: str) -> date:
    try:
        day = sessions.parse_date_arg(raw)
    except ValueError:
        raise InputError(C.DATE_INVALID, f"{raw!r} is not YYYYMMDD or YYYY-MM-DD") from None
    if day < sessions.EARLIEST_RUN_DATE:
        raise InputError(C.DATE_INVALID, f"{day.isoformat()} is before "
                                         f"{sessions.EARLIEST_RUN_DATE.isoformat()}")
    return day


def _backtest_dates(raw_start: str, raw_end: str, now: datetime) -> tuple[date, date]:
    """``--start`` and ``--end``: dates, in order, and ``--end`` 21:30 KST already past."""
    start, end = _backtest_date(raw_start), _backtest_date(raw_end)
    if start > end:
        raise InputError(C.DATE_INVALID, f"--start {start.isoformat()} is after --end "
                                         f"{end.isoformat()}")
    today = sessions.kst_date(now)
    if end > today:
        raise InputError(C.DATE_INVALID, f"{end.isoformat()} is after today "
                                         f"{today.isoformat()} (Asia/Seoul)")
    as_of = sessions.historical_as_of(end)
    if as_of > now:
        raise InputError(C.DATE_INVALID, f"historical as_of {as_of.isoformat()} is after the "
                                         f"clock {now.isoformat()}")
    return start, end


def prepare_backtest(ns: argparse.Namespace, environ: Mapping[str, str],
                     clock: Callable[[], datetime] | None) -> BacktestContext:
    """The backtest's §2.8 steps (ruling R-78); raises InputError/SwingConfigError.

    The live level and the test clock are validated, then ignored: every cell runs at live
    level off and the env book is never read (ruling R-39). Writes nothing except the
    ``<swing_cache>/yfinance`` directory.
    """
    tickers = _backtest_tickers(ns.tickers)
    live_level = config.resolve_live_level(environ)
    run_clock = config.resolve_clock(environ, live_level, clock)
    flags = C.RunFlags(C.LIVE_OFF, historical=True, trace=ns.trace)
    roots = config.resolve_roots(environ, flags)
    cfg = config.build_swing_config(environ, flags)
    config.validate_swing_config(cfg, lt_results_dir=roots.lt_results_dir,
                                 lt_cache_dir=roots.lt_cache_dir)
    configure_yfinance_cache(roots.swing_cache / YF_CACHE_DIRNAME)  # §2.8 step 5, I8
    now = run_clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise RuntimeError("the swing clock must return an aware datetime")
    start, end = _backtest_dates(ns.start, ns.end, now)
    request = backtest.BacktestRequest(tuple(sorted(tickers)), start, end, bool(ns.llm))
    backtest_id = backtest.backtest_id_for(request)
    return BacktestContext(request=request, cfg=cfg, roots=roots, clock=run_clock,
                           run_id=uuid.uuid4().hex, trace=ns.trace,
                           started_monotonic=time.monotonic(), backtest_id=backtest_id,
                           run_dir=backtest.run_dir_for(roots.swing_root, backtest_id))


class _BacktestAlarm:
    """SIGALRM of a backtest (ruling R-46): the engine re-arms it before the grid, every settle,
    every cell and each finish phase; a timeout writes the marker on fd 2 and, inside a cell, one
    ``CELL_TIMEOUT`` ledger line (so a resume counts the cell as complete), then ``os._exit(1)``.
    ``phase`` (the sources' ``phase``) names a DART retry the timeout interrupted (final review
    M2). ``_timeout_seconds`` is looked up at call time (the subprocess harness patches it)."""

    def __init__(self, ctx: BacktestContext,
                 phase: Callable[[], str | None] | None = None) -> None:
        self.ctx = ctx
        self.phase = phase
        self.mode = C.MODE_ENTRY
        self.cell: backtest.CellRef | None = None

    def arm(self, mode: str, cell: backtest.CellRef | None) -> None:
        self.mode, self.cell = mode, cell
        signal.alarm(_timeout_seconds(mode))

    def on_timeout(self) -> None:
        try:
            seconds = _timeout_seconds(self.mode)
            doing = None
            with contextlib.suppress(Exception):  # the marker is written whatever phase() does
                doing = self.phase() if self.phase is not None else None
            note = f" ({doing})" if isinstance(doing, str) and doing else ""
            message = f"{C.TIMEOUT_MARKER} {C.MODE_BACKTEST} exceeded {seconds}s{note}\n"
            os.write(2, message.encode("ascii", errors="replace"))
            if self.cell is not None:
                record = backtest.cell_record(
                    backtest_id=self.ctx.backtest_id, run_id=self.ctx.run_id, cell=self.cell,
                    status=C.CELL_TIMEOUT, detail=f"exceeded {seconds}s", at=self.ctx.clock())
                backtest.append_cell_line(self.ctx.run_dir / backtest.CELLS_FILENAME, record)
        except BaseException:  # the exit below must happen whatever failed
            pass
        finally:
            os._exit(C.RC_FAILURE)

    def install(self) -> Callable[[], None]:
        """Install the handler and arm the entry timeout (the engine re-arms it at once)."""

        def handler(signum: int, frame: Any) -> None:
            self.on_timeout()

        previous = signal.signal(signal.SIGALRM, handler)
        self.arm(C.MODE_ENTRY, None)

        def restore() -> None:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous if previous is not None else signal.SIG_DFL)

        return restore


def emit_backtest(ctx: BacktestContext, result: backtest.BacktestResult,
                  firewall: output.StdoutFirewall) -> None:
    """The one ``SWING_BACKTEST_JSON:`` line (ruling R-34): built, re-validated, guarded,
    written; then ``SWING_STATS`` (ruling R-66)."""
    payload = schemas.build_backtest_summary(
        backtest_id=result.backtest_id, run_id=ctx.run_id, tickers=ctx.request.tickers,
        start=ctx.request.start, end=ctx.request.end, llm=ctx.request.llm, cells=result.cells,
        summary_path=str(result.summary_path), as_of=result.as_of,
    ).model_dump(mode="json")
    model = schemas.SwingBacktestSummary.model_validate(payload)
    if C.canonical_json(model.model_dump(mode="json")) != C.canonical_json(payload):
        raise RuntimeError("the payload is not the canonical dump of its model")
    lines = output.format_contract_lines(C.MODE_BACKTEST, payload=payload, report_path=None)
    output.guard_lines(lines, mode=C.MODE_BACKTEST)
    firewall.write_contract_lines(lines)
    with contextlib.suppress(OSError, TypeError, ValueError):
        output.stderr_line(C.STATS_PREFIX, {
            "mode": C.MODE_BACKTEST,
            "backtest_id": result.backtest_id,
            "run_id": ctx.run_id,
            "wall_s": round(time.monotonic() - ctx.started_monotonic, 3),
            **result.stats,
        })


def _run_backtest(ctx: BacktestContext) -> int:
    firewall = output.StdoutFirewall()
    try:
        with firewall:
            sources = builder.backtest_sources()
            alarm = _BacktestAlarm(ctx, phase=getattr(sources, "phase", None))
            restore = alarm.install()
            try:
                result = backtest.run_swing_backtest(
                    ctx.request, cfg=ctx.cfg, clock=ctx.clock, run_id=ctx.run_id,
                    sources=sources, trace=ctx.trace, arm=alarm.arm)
            finally:
                restore()
            emit_backtest(ctx, result, firewall)
    except output.GuardViolation as exc:
        output.stderr_line("swing: output guard refused the contract lines: ", exc.reason)
        return C.RC_FAILURE
    except backtest.BacktestStopped:  # its one stderr line is already out (ruling R-74)
        return C.RC_FAILURE
    except KeyboardInterrupt:
        raise
    except BaseException:  # rc 1 with the traceback, after the engine's [swing error] line
        traceback.print_exc(file=sys.stderr)
        return C.RC_FAILURE
    return C.RC_OK


def _main_backtest(ns: argparse.Namespace, environ: Mapping[str, str],
                   clock: Callable[[], datetime] | None) -> int:
    try:
        ctx = prepare_backtest(ns, environ, clock)
    except (InputError, config.SwingConfigError, book.BookError) as exc:
        output.stderr_line(C.INPUT_ERROR_PREFIX, f"{exc.code} {exc.detail}".rstrip())
        return C.RC_INPUT
    except KeyboardInterrupt:
        raise
    except BaseException:  # an unexpected failure (a SystemExit too) is rc 1, never rc 3
        traceback.print_exc(file=sys.stderr)
        return C.RC_FAILURE
    return _run_backtest(ctx)


def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None,
         clock: Callable[[], datetime] | None = None) -> int:
    """Run one swing request; returns the process exit code (0, 1, 2 or 3)."""
    if not _platform_supported():
        output.stderr_line(C.INPUT_ERROR_PREFIX, f"{C.PLATFORM_UNSUPPORTED} swing needs a POSIX "
                                                 "platform with signal.SIGALRM")
        return C.RC_INPUT
    try:
        ns = parse_argv(sys.argv[1:] if argv is None else list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else C.RC_USAGE
    if ns.mode == C.MODE_BACKTEST:
        return _main_backtest(ns, {} if environ is None else environ, clock)
    try:
        ctx = prepare(ns, {} if environ is None else environ, clock)
    except (InputError, config.SwingConfigError, book.BookError) as exc:
        output.stderr_line(C.INPUT_ERROR_PREFIX, f"{exc.code} {exc.detail}".rstrip())
        return C.RC_INPUT
    except KeyboardInterrupt:
        raise
    except BaseException:  # an unexpected failure (a SystemExit too) is rc 1, never rc 3
        traceback.print_exc(file=sys.stderr)
        return C.RC_FAILURE
    return _run(ctx)
