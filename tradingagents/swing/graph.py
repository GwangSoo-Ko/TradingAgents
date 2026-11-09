"""``SwingTradingGraph`` (spec §2.2, §2.8 step 9).

peek → replay, or run → state log → report → store (an append race replays the winner; the
loser's SWING_STATS keep the LLM requests it made, and its report directory is an orphan).

Not a ``TradingAgentsGraph`` subclass (§2.2: that constructor builds the long-term graph and
rewrites the process-wide data config). ``run_entry`` runs ``workflow(C.variant_of(flags))``:
the standard LLM workflow or the quant-only one, each compiled once per instance and only after
the replay check, so a replay builds no LLM client and makes no request. ``run_manage`` runs the
deterministic manage workflow over the stored ENTER the runner found (same replay, state log,
report and store order; no LLM client). Every fresh run resets the per-run request counter to
its mode's cap, ``RULES.llm_request_cap["entry"]`` or ``RULES.llm_request_cap["manage"]``.
"""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from tradingagents.agents.context import build_instrument_context
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.swing import contract as C
from tradingagents.swing.agents.decision_facts import role_recommendations
from tradingagents.swing.agents.llm import SwingCallCounter, llm_record, llm_stats
from tradingagents.swing.book import (
    ParsedBook,
    book_to_state,
    is_long_term_holding,
    manage_stop_price,
    position_from_state,
    position_state,
)
from tradingagents.swing.output import stderr_line
from tradingagents.swing.quant import builder
from tradingagents.swing.quant.manage import existing_exit_before
from tradingagents.swing.quant.sessions import KST
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.reporting import (
    write_minimal_report,
    write_state_log,
    write_swing_report_tree,
)
from tradingagents.swing.rules import RULES
from tradingagents.swing.schemas import (
    SwingSettleSummary,
    build_entry_plan,
    build_manage_plan,
    entry_envelope,
    manage_envelope,
)
from tradingagents.swing.settle import settle_all
from tradingagents.swing.setup import (
    build_entry_workflow,
    build_manage_workflow,
    build_quant_only_workflow,
)
from tradingagents.swing.state import initial_state
from tradingagents.swing.store import StoreKey, StoreView, SwingStore, claims_key_for, plan_record
from tradingagents.swing.validator import bracket_for_eval

_NO_LLM = {"requests": 0, "misses": []}


@dataclass(frozen=True)
class SwingRunResult:
    mode: str
    ticker: str
    trade_date: str
    signal_date: str
    outcome: str
    payload: dict
    report_path: Path
    state_log_path: Path | None
    replayed: bool
    stats: dict


def _stats(
    payload: Mapping[str, Any],
    signal_date: str,
    snapshot: QuantSnapshot | None = None,
    llm: Mapping[str, Any] | None = None,
) -> dict:
    """SWING_STATS body; ``source_detail`` (§3.1 failure kinds) only for a fresh run's snapshot,
    ``llm`` (requests, misses, cap, by_role, tokens) only for a fresh standard run."""
    return {
        "sources": dict(payload["sources"]),
        "llm": dict(llm) if llm is not None else dict(_NO_LLM),
        "signal_date": signal_date,
        "source_detail": {} if snapshot is None else dict(snapshot.source_detail),
    }


def _llm_entry_summary(entry: Mapping[str, Any]) -> str:
    """``<role> requests=N miss=<code or ->``, plus `` reask=<kind>`` after a re-ask (R13)."""
    line = (f"{entry.get('role')} requests={entry.get('requests')} "
            f"miss={entry.get('miss_code') or '-'}")
    detail = entry.get("detail")
    reask = detail.get("reask") if isinstance(detail, Mapping) else None
    if isinstance(reask, Mapping):
        line += f" reask={reask.get('kind')}"
    return line


def _summary(update: Mapping[str, Any]) -> str:
    if "swing_manage_precheck" in update:
        p = update["swing_manage_precheck"] or {}
        return (f"verified={p.get('verified')} forced={p.get('forced_by') or '-'} "
                f"codes={','.join(p.get('codes') or []) or '-'}")
    if "swing_pregate" in update:
        p = update["swing_pregate"]
        return f"passed={p.get('passed')} codes={','.join(p.get('codes') or []) or '-'}"
    if "swing_quant_pick" in update:
        pick = update["swing_quant_pick"] or {}
        return f"{pick.get('bracket_id')} {pick.get('tier')}"
    if "swing_plan" in update:
        plan = update["swing_plan"] or {}
        return f"{update.get('swing_outcome')} {','.join(plan.get('reason_codes') or []) or '-'}"
    if "swing_quant" in update:
        q = update["swing_quant"] or {}
        menu = q.get("menu")
        return f"signal {q.get('signal_date')} menu {len(menu) if menu is not None else '-'}"
    if "swing_gate" in update:
        g = update["swing_gate"] or {}
        return (
            f"passed={g.get('passed')} bracket={g.get('bracket_id') or '-'} "
            f"codes={','.join(g.get('codes') or []) or '-'}"
        )
    if "swing_llm_log" in update:
        return "; ".join(_llm_entry_summary(e) for e in update["swing_llm_log"] or [])
    return ",".join(sorted(update))


class SwingTradingGraph:
    """Runs swing workflows with an injected clock, store and fetchers (no wall clock reads)."""

    # The four long-term resolver methods, borrowed by attribute (§2.2, §7.6): they read only
    # config, _llm_cache, callbacks and each other, and resolve create_llm_client and
    # build_llm_kwargs in trading_graph, so swing builds its clients exactly as main.py does
    # without running the long-term constructor. _llm_for is swing's own (below).
    _provider_kwargs_for = TradingAgentsGraph._provider_kwargs_for
    _base_url_for = TradingAgentsGraph._base_url_for
    _build_cached = TradingAgentsGraph._build_cached
    _llm_for_tier = TradingAgentsGraph._llm_for_tier

    def __init__(
        self,
        config: dict,
        *,
        store: SwingStore,
        clock: Callable[[], datetime],
        callbacks: list | None = None,
        fetchers: builder.QuantFetchers | None = None,
        ops_store: SwingStore | None = None,
        trace: int = 0,
        report_dirs: Callable[[str, str, str], Path] | None = None,
    ) -> None:
        self.config = config
        # (ticker, trade_date, variant) -> a fresh report directory (a backtest cell's, spec
        # §6.6); None: the writers' report_dir_for (the realtime naming)
        self.report_dirs = report_dirs
        self.store = store
        self.ops_store = ops_store or store
        self.clock = clock
        self.callbacks = list(callbacks or [])
        self.fetchers = fetchers or builder.default_fetchers()
        self.trace = trace
        self._compiled: dict[str, Any] = {}
        # No client is built here: _llm_for builds (and caches) one on a workflow's first use.
        self._llm_cache: dict = {}
        # Travels only in the invoke config, never in self.callbacks (so it never reaches a
        # client's constructor and counts exactly one run's requests).
        self.counter = SwingCallCounter(cap=RULES.llm_request_cap[C.MODE_ENTRY])

    @property
    def swing_root(self) -> Path:
        return Path(self.config["swing_root"])

    def _report_dir(self, ticker: str, trade_date: str, variant: str) -> Path | None:
        """The strategy's fresh directory, or None for the writers' ``report_dir_for``."""
        return None if self.report_dirs is None else self.report_dirs(ticker, trade_date, variant)

    def _llm_for(self, role: str) -> Any:
        """The LLM of a swing role (§2.7; ruling R-36).

        Quick roles share the quick tier client (``_llm_for_tier("quick")``); a deep role
        (``C.SWING_DEEP_ROLES``) takes its ``role_models`` spec -- a missing spec is a KeyError,
        never a tier fallback -- plus the run's ``llm_max_retries``. A role outside
        ``C.SWING_ROLE_KEYS`` is a KeyError.
        """
        if role not in C.SWING_ROLE_KEYS:
            raise KeyError(f"{role!r} is not a swing role (contract.SWING_ROLE_KEYS)")
        if role not in C.SWING_DEEP_ROLES:
            return self._llm_for_tier("quick")
        spec = (self.config.get("role_models") or {})[role]
        kwargs = self._provider_kwargs_for(spec)
        if self.config.get("llm_max_retries") is not None:
            kwargs["max_retries"] = self.config["llm_max_retries"]
        location = spec.get("location") or self.config.get("vertex_location")
        return self._build_cached(spec["provider"], spec["model"], location, kwargs)

    def workflow(self, name: str):
        """The compiled workflow of one variant, built on first use and once per instance.

        Building ``C.VARIANT_STANDARD`` resolves its eight role LLMs through ``_llm_for`` (the
        quick tier client and the PM's deep client), so only a fresh standard run constructs a
        client (§2.4 "only the role LLMs the mode needs").
        """
        if name not in self._compiled:
            if name == C.VARIANT_STANDARD:
                graph = build_entry_workflow(
                    fetchers=self.fetchers,
                    clock=self.clock,
                    llm_for=self._llm_for,
                    counter=self.counter,
                )
            elif name == C.VARIANT_QUANT_ONLY:
                graph = build_quant_only_workflow(fetchers=self.fetchers, clock=self.clock)
            elif name == C.MODE_MANAGE:
                graph = build_manage_workflow(fetchers=self.fetchers, clock=self.clock)
            else:
                raise ValueError(
                    f"unknown swing workflow {name!r} (one of {(*C.VARIANTS, C.MODE_MANAGE)})"
                )
            self._compiled[name] = graph.compile()
        return self._compiled[name]

    def _invoke(self, app: Any, state: dict) -> dict:
        config = {"callbacks": [*self.callbacks, self.counter]}
        if self.trace < 1:
            return app.invoke(state, config=config)
        final = None
        for mode, chunk in app.stream(state, config=config, stream_mode=["updates", "values"]):
            if mode == "values":
                final = chunk
                continue
            for node, update in chunk.items():
                stamp = self.clock().astimezone(KST).strftime("%H:%M:%S")
                sys.stderr.write(f"[swing {stamp}] {node} {_summary(update or {})}\n")
        return final

    def run_entry(
        self,
        ticker: str,
        trade_date: str,
        *,
        as_of: datetime,
        book: ParsedBook | None,
        flags: C.RunFlags,
        run_id: str,
    ) -> SwingRunResult:
        variant = C.variant_of(flags)
        signal_date = builder.peek_signal_date(ticker, as_of=as_of, fetchers=self.fetchers)
        key = StoreKey(ticker, signal_date, C.MODE_ENTRY, C.variant_of(flags))
        view = self.store.view()
        claimed = view.claimed(key)
        if claimed is not None:
            return self._replay(
                claimed, key, trade_date=trade_date, book=book, run_id=run_id, view=view
            )
        ops_view = view if self.ops_store.path == self.store.path else self.ops_store.view()
        state = initial_state(
            ticker=ticker,
            trade_date=trade_date,
            mode=C.MODE_ENTRY,
            run_id=run_id,
            as_of=as_of,
            flags=flags,
            book=book_to_state(book.book) if book else None,
            position=None,
            manage_since=None,
            track_record=self.ops_store.track_record(as_of=as_of, ticker=ticker, view=ops_view),
            instrument_context=build_instrument_context(ticker),
            prior_plans=self.ops_store.prior_entry_plans(
                ticker=ticker, variant=variant, signal_date=signal_date, as_of=as_of,
                view=ops_view,
            ),
        )
        self.counter.reset(cap=RULES.llm_request_cap[C.MODE_ENTRY])  # this run's budget
        final = self._invoke(self.workflow(variant), state)
        payload = final["swing_plan"]
        llm_log = final.get("swing_llm_log") or []
        q = QuantSnapshot.from_state(final["swing_quant"])
        record_key = StoreKey(ticker, payload["signal_date"], C.MODE_ENTRY, C.variant_of(flags))
        log_path = write_state_log(
            final,
            swing_root=self.swing_root,
            ticker=ticker,
            mode=C.MODE_ENTRY,
            signal_date=payload["signal_date"],
            now=self.clock(),
            run_id=run_id,
        )
        report = write_swing_report_tree(
            final,
            swing_root=self.swing_root,
            ticker=ticker,
            company=q.company_name,
            mode=C.MODE_ENTRY,
            signal_date=payload["signal_date"],
            now=self.clock(),
            cfg=self.config,
            report_dir=self._report_dir(ticker, trade_date, variant),
        )
        record = plan_record(
            key=record_key,
            payload=payload,
            claims_key=claims_key_for(payload),
            run_id=run_id,
            created_at=self.clock(),
            report_path=report,
            bracket_for_eval=bracket_for_eval(final),
            eval_source=(final.get("swing_eval") or {}).get("eval_source"),
            pm_thesis=str((final.get("swing_pm_obj") or {}).get("thesis") or ""),
            brief_digest=q.brief_digest,
            llm=llm_record(llm_log, self.counter),
            pm_memo=final.get("swing_pm_obj"),
            recommendations=(role_recommendations(final)
                             if variant == C.VARIANT_STANDARD else None),
            kr_bars=q.kr.bars_audit if q.kr else None,
        )
        if not self.store.append_plan(record, view=view):
            winner = view.claimed(record_key)
            if winner is None:
                raise RuntimeError(f"append_plan refused {record_key} but no claim was found")
            replay = self._replay(
                winner, record_key, trade_date=trade_date, book=book, run_id=run_id, view=view
            )
            if variant != C.VARIANT_STANDARD:
                return replay
            # The loser replays the winner's lines, but the requests it spent are this run's
            # (final review M7); its report directory stays behind as an orphan (§2.8 9.5).
            llm = llm_stats(llm_log, self.counter)
            return dataclasses.replace(replay, stats={**replay.stats, "llm": llm})
        return SwingRunResult(
            mode=C.MODE_ENTRY,
            ticker=ticker,
            trade_date=trade_date,
            signal_date=payload["signal_date"],
            outcome=payload["action"],
            payload=payload,
            report_path=report,
            state_log_path=log_path,
            replayed=False,
            stats=_stats(
                payload,
                payload["signal_date"],
                q,
                llm=llm_stats(llm_log, self.counter) if variant == C.VARIANT_STANDARD else None,
            ),
        )

    def run_manage(
        self,
        ticker: str,
        trade_date: str,
        position_id: str,
        *,
        as_of: datetime,
        book: ParsedBook,
        flags: C.RunFlags,
        run_id: str,
        entry_record: Mapping[str, Any],
        ops_view: StoreView | None = None,
    ) -> SwingRunResult:
        """One MANAGE run (spec §2.2, §2.8 step 9; rulings R-05, R-33 … R-37)."""
        signal_date = builder.peek_signal_date(ticker, as_of=as_of, fetchers=self.fetchers)
        key = StoreKey(ticker, signal_date, C.MODE_MANAGE, C.VARIANT_STANDARD, position_id)
        view = (ops_view if ops_view is not None and ops_view.path == self.store.path
                else self.store.view())
        claimed = view.claimed(key)
        if claimed is not None:
            return self._replay(claimed, key, trade_date=trade_date, book=book, run_id=run_id,
                                view=view, entry_record=entry_record)
        position = position_state(book, position_id, entry_record["plan"])
        state = initial_state(
            ticker=ticker,
            trade_date=trade_date,
            mode=C.MODE_MANAGE,
            run_id=run_id,
            as_of=as_of,
            flags=flags,
            book=book_to_state(book.book),
            position=position,
            manage_since=position["fill_date"],
            track_record="",
            instrument_context=build_instrument_context(ticker),
        )
        self.counter.reset(cap=RULES.llm_request_cap[C.MODE_MANAGE])  # proves 0 requests
        final = self._invoke(self.workflow(C.MODE_MANAGE), state)
        payload = final["swing_plan"]
        llm_log = final.get("swing_llm_log") or []
        q = QuantSnapshot.from_state(final["swing_quant"])
        record_key = StoreKey(ticker, payload["signal_date"], C.MODE_MANAGE, C.VARIANT_STANDARD,
                              position_id)
        log_path = write_state_log(final, swing_root=self.swing_root, ticker=ticker,
                                   mode=C.MODE_MANAGE, signal_date=payload["signal_date"],
                                   now=self.clock(), run_id=run_id)
        report = write_swing_report_tree(final, swing_root=self.swing_root, ticker=ticker,
                                         company=q.company_name, mode=C.MODE_MANAGE,
                                         signal_date=payload["signal_date"], now=self.clock(),
                                         cfg=self.config)
        record = plan_record(key=record_key, payload=payload, claims_key=claims_key_for(payload),
                             run_id=run_id, created_at=self.clock(), report_path=report,
                             bracket_for_eval=None, eval_source=None, pm_thesis="",
                             brief_digest=q.brief_digest, llm=llm_record(llm_log, self.counter),
                             kr_bars=q.kr.bars_audit if q.kr else None)
        llm = llm_stats(llm_log, self.counter)
        if not self.store.append_plan(record, view=view):
            winner = view.claimed(record_key)
            if winner is None:
                raise RuntimeError(f"append_plan refused {record_key} but no claim was found")
            replay = self._replay(winner, record_key, trade_date=trade_date, book=book,
                                  run_id=run_id, view=view, entry_record=entry_record)
            return dataclasses.replace(replay, stats={**replay.stats, "llm": llm})
        return SwingRunResult(
            mode=C.MODE_MANAGE, ticker=ticker, trade_date=trade_date,
            signal_date=payload["signal_date"], outcome=payload["action"], payload=payload,
            report_path=report, state_log_path=log_path, replayed=False,
            stats=_stats(payload, payload["signal_date"], q, llm=llm),
        )

    def settle(self, *, as_of: datetime, run_id: str,
               persist_kr_bars: bool = False) -> SwingSettleSummary:
        """Score every pending plan of the operational store by bar walk (spec §6.3).

        Only the operational store is settled: the runner passes it as ``ops_store`` (and, for
        ``settle``, as ``store``); ``nonrealtime.jsonl`` is never settled. ``persist_kr_bars``
        (an operational settle, P-13) verifies KR bars realtime and writes the KR bar store.
        Every settle here writes the operational store, so a KR plan whose signal-session bar
        Naver could not confirm stays pending (``hold_unconfirmed_signal_bar``, final review F1;
        the backtest engine calls ``settle_all`` itself with the default).
        """
        return settle_all(
            self.ops_store, as_of=as_of, fetchers=self.fetchers, run_id=run_id, now=self.clock(),
            persist_kr_bars=persist_kr_bars, hold_unconfirmed_signal_bar=True,
        )

    def _replay(
        self,
        claimed: Mapping[str, Any],
        key: StoreKey,
        *,
        trade_date: str,
        book: ParsedBook | None,
        run_id: str,
        view: StoreView,
        entry_record: Mapping[str, Any] | None = None,
    ) -> SwingRunResult:
        if key.mode == C.MODE_MANAGE and (book is None or entry_record is None):
            raise ValueError("a manage replay needs the book and the entry record")  # K23
        stored = claimed["plan"]
        same = stored["trade_date"] == trade_date
        stderr_line(
            C.REPLAY_PREFIX,
            {"plan_id": stored["plan_id"], "key": key.to_json(), "same_trade_date": same},
        )
        if same:
            return SwingRunResult(
                mode=key.mode,
                ticker=key.ticker,
                trade_date=trade_date,
                signal_date=key.signal_date,
                outcome=stored["action"],
                payload=dict(stored),
                report_path=Path(claimed["report_path"]),
                state_log_path=None,
                replayed=True,
                stats=_stats(stored, key.signal_date),
            )
        if key.mode == C.MODE_MANAGE:
            payload = self._manage_already_decided(key, trade_date=trade_date, book=book,
                                                   run_id=run_id, entry_record=entry_record)
        else:
            env = entry_envelope(
                run_id=run_id,
                ticker=key.ticker,
                trade_date=date.fromisoformat(trade_date),
                signal_date=date.fromisoformat(key.signal_date),
                generated_at=self.clock(),
                long_term_holding=is_long_term_holding(book.book if book else None, key.ticker),
                sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED),
            )
            payload = build_entry_plan(
                env,
                action=C.ACTION_NO_TRADE,
                decided_by=C.STAGE_RUNNER,
                reason_codes=[C.ALREADY_DECIDED],
                warnings=[],
            ).model_dump(mode="json")
        report = write_minimal_report(
            swing_root=self.swing_root,
            ticker=key.ticker,
            company=None,
            mode=key.mode,
            signal_date=key.signal_date,
            payload=payload,
            now=self.clock(),
            note=f"original plan_id: {stored['plan_id']}",
            report_dir=self._report_dir(key.ticker, trade_date, key.variant),
        )
        self.store.append_plan(
            plan_record(
                key=key,
                payload=payload,
                claims_key=claims_key_for(payload),
                run_id=run_id,
                created_at=self.clock(),
                report_path=report,
                llm=dict(_NO_LLM),
            ),
            view=view,
        )
        return SwingRunResult(
            mode=key.mode,
            ticker=key.ticker,
            trade_date=trade_date,
            signal_date=key.signal_date,
            outcome=payload["action"],
            payload=payload,
            report_path=report,
            state_log_path=None,
            replayed=True,
            stats=_stats(payload, key.signal_date),
        )

    def _manage_already_decided(self, key: StoreKey, *, trade_date: str, book: ParsedBook,
                                run_id: str, entry_record: Mapping[str, Any]) -> dict:
        """REVIEW(ALREADY_DECIDED) for this request's position (spec:679-681; ruling R-37)."""
        position = position_state(book, key.position_id, entry_record["plan"])
        env = manage_envelope(
            run_id=run_id,
            ticker=key.ticker,
            trade_date=date.fromisoformat(trade_date),
            signal_date=date.fromisoformat(key.signal_date),
            generated_at=self.clock(),
            sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED),
            position_id=key.position_id,
            entry_plan_id=position["entry_plan_id"],
            position_snapshot_sha=position["snapshot_sha"],
            previous_stop_price=manage_stop_price(position_from_state(position),
                                                  C.market_of(key.ticker)),
            exit_before=existing_exit_before(position),
        )
        return build_manage_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_RUNNER,
                                 reason_codes=[C.ALREADY_DECIDED],
                                 warnings=[]).model_dump(mode="json")
