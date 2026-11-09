"""``settle``: score every pending plan of the operational store by bar walk (spec §6.3).

Only the ``settle`` command settles. Outcomes are append-only: a plan that has an outcome is
never simulated again, a PENDING simulation writes nothing, and one plan's failure is counted
in ``errors`` without stopping the loop. The store file is parsed once per run: one
``StoreView`` serves the pending scan and every outcome append (F7).

Two kinds of ``VOID`` outcome exist, both counted in ``voided`` and never scored in the track
record: the bar walk's corporate-action void (``VOID_CORP_ACTION``: the signal bar no longer
matches the stored digest) and the expiry void (F6). A plan expires once the KST date of
``as_of`` is past ``settle_expiry_date`` (the end of its holding window plus
``SETTLE_EXPIRY_GRACE_WEEKDAYS`` weekdays); an expired plan that still simulates PENDING, or
whose own fetch or simulation raises, gets a ``VOID`` outcome with ``exit_class`` None and a
detail starting ``"expired: "``. A failing expired plan is voided only while the benchmark of
its market loads live at that moment (``QuantFetchers.live_bars``: no per-run memo, no same-day
cache), because an outage can start mid-run; after one failed probe the run voids no failing
plan more — they stay errors and the next run retries them (ruling R-01). A successful probe
is followed by a fresh fetch of the plan's ticker past the memo (a failure the memo kept from
an earlier plan of this run must not void a plan), both memo entries are replaced, and the plan
is scored again on the fresh frames: it settles, voids by corporate action or by expiry, and
only a ticker refetch or a simulation that raises again voids it with that exception.

A KR plan's own frame is checked against Naver when ``QuantFetchers.kr_daily`` is configured
(P4B-2 design §5.8-§5.10): ``kr_bars.verify_with`` corrects it and the walk runs on its
``adj`` frame, anchored at this run's ``as_of``; the index frame is never verified. The fallback
path is a source outage (``KrBarsUnavailableError``, ruling P-11): the plan stays pending as an
error, is memoized like any failure, and is never voided by expiry, also on the live refetch.
Only an operational settle (``persist_kr_bars``: no DATE, or DATE today) verifies realtime,
reads the KR bar store and writes it (P-13); a failed store write is one stderr line. A settle
that writes the operational store (``hold_unconfirmed_signal_bar``: every runner settle, any
DATE) also keeps a KR plan pending when Naver could not confirm the signal-session bar (design
C12, §2: a failed KRX minute request, no D list row, a failed check such as a late-close day, or
no later list session): ``KrBarsUnavailableError: SIGNAL_BAR_UNVERIFIED``, raised after the store
write, and a later night confirms the bar. The backtest engine keeps the default (False): its
final settle has no list session after the run's last D, so such a D is walked on its clipped or
Yahoo values there. ``kr_daily`` is asked once per distinct pending KR ticker per run; after
``rules.SETTLE_KR_DAILY_BREAKER`` consecutive transport failures (an ``OSError`` with no HTTP
answer below 500: a connection error, a timeout, an HTTP 5xx) the run stops asking and the
remaining KR plans stay pending as ``KrBarsUnavailableError: naver_down``; a return, an HTTP 4xx
answer (a code Naver does not serve) or any other exception (Naver answered) resets the count.
"""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from tradingagents.swing import contract as C, rules
from tradingagents.swing.evaluate import SimResult, simulate_plan, void_result
from tradingagents.swing.quant import kr_bars, kr_signals, sessions
from tradingagents.swing.quant.kr_bars import KrBarsUnavailableError
from tradingagents.swing.rules import SETTLE_EXPIRY_GRACE_WEEKDAYS
from tradingagents.swing.schemas import SwingSettleSummary, build_settle_summary
from tradingagents.swing.store import SwingStore, outcome_record

if TYPE_CHECKING:
    from tradingagents.swing.quant.builder import QuantFetchers

EXPIRED_DETAIL_PREFIX = "expired: "
# The ``KrBarsUnavailableError`` detail of a KR plan settle no longer asks Naver for (F4)
NAVER_DOWN_DETAIL = "naver_down"


def settle_expiry_date(record: Mapping[str, Any]) -> date:
    """The last KST date on which a plan that cannot be scored yet stays pending (F6).

    The end of the plan's holding window (``sessions.holding_window`` of its signal date and
    time stop) plus ``SETTLE_EXPIRY_GRACE_WEEKDAYS`` weekdays; a malformed record raises.
    """
    signal_date = date.fromisoformat(record["key"]["signal_date"])
    time_stop = int(record["bracket_for_eval"]["exit_rules"]["time_stop_sessions"])
    window_end = sessions.holding_window(signal_date, time_stop)[1]
    return sessions.add_weekdays(window_end, SETTLE_EXPIRY_GRACE_WEEKDAYS)


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def settle_all(
    store: SwingStore,
    *,
    as_of: datetime,
    fetchers: QuantFetchers,
    run_id: str,
    now: datetime,
    persist_kr_bars: bool = False,
    hold_unconfirmed_signal_bar: bool = False,
) -> SwingSettleSummary:
    settled = still_pending = voided = errors = 0
    frames: dict[tuple[str, str], Any] = {}
    transport_failures = 0  # consecutive ``kr_daily`` OSErrors of this run (F4)

    def counted_kr_daily(*args: Any, **kwargs: Any) -> Any:
        """``fetchers.kr_daily``, counting consecutive transport failures: an ``OSError`` (every
        requests exception, ``ConnectionError``, ``TimeoutError``, an HTTP 5xx) adds one; a
        return, an ``HTTPError`` whose answer is below 500 or any other exception (Naver
        answered, for example a 404 for one code or a parse ``ValueError``) resets the count."""
        nonlocal transport_failures
        try:
            bundle = fetchers.kr_daily(*args, **kwargs)
        except OSError as exc:
            # never ``exc.response and ...``: a requests Response is falsy for a 4xx
            status = getattr(getattr(exc, "response", None), "status_code", None)
            answered = isinstance(status, int) and status < 500
            transport_failures = 0 if answered else transport_failures + 1
            raise
        except Exception:
            transport_failures = 0
            raise
        transport_failures = 0
        return bundle

    verify_fetchers = (fetchers if fetchers.kr_daily is None
                       else dataclasses.replace(fetchers, kr_daily=counted_kr_daily))

    def verified(symbol: str, market: str, fetched: Any) -> Any:
        """The stock frame the walk reads: ``fetched`` unchanged unless a KR ``kr_daily`` is
        configured, else the verified ``adj`` frame. The fallback path raises
        ``KrBarsUnavailableError`` (P-11), and so does a run past the transport breaker
        (``naver_down``, F4, without asking Naver). Only ``persist_kr_bars`` verifies realtime,
        reads the store and writes it; a failed write is one stderr line, never the plan's
        error. With ``hold_unconfirmed_signal_bar`` a verified frame whose signal-session bar
        Naver did not confirm raises ``SIGNAL_BAR_UNVERIFIED`` after the store write (F1)."""
        if market != C.MARKET_KR or fetchers.kr_daily is None:
            return fetched
        if transport_failures >= rules.SETTLE_KR_DAILY_BREAKER:  # read at call time
            raise KrBarsUnavailableError(NAVER_DOWN_DETAIL)
        result = kr_bars.verify_with(verify_fetchers, symbol, fetched, as_of=as_of,
                                     market=market, realtime=persist_kr_bars,
                                     use_store=persist_kr_bars)
        if result.path != kr_bars.BARS_PATH_VERIFIED or result.adj is None:
            raise KrBarsUnavailableError(result.detail)
        if (persist_kr_bars and result.store_payload is not None
                and fetchers.kr_daily_store is not None):
            try:
                fetchers.kr_daily_store(symbol, result.store_payload)
            except Exception as store_exc:  # noqa: BLE001 — any type is a store failure (P-13)
                sys.stderr.write(f"swing settle: kr_bars_store {type(store_exc).__name__}\n")
        if hold_unconfirmed_signal_bar and result.signal_bar_unverified:
            # design C12/§2: an operational settle never scores a signal-session bar Naver did not
            # confirm; the plan stays pending (P-11) and a later night confirms the bar
            raise KrBarsUnavailableError(kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED)
        return result.adj

    def frame(symbol: str, market: str, *, stock: bool) -> Any:
        key = (symbol, market)
        if key not in frames:  # one fetch per symbol per settle run, failures included
            try:
                fetched = fetchers.bars(symbol, as_of=as_of, market=market).frame
                frames[key] = verified(symbol, market, fetched) if stock else fetched
            except Exception as exc:  # noqa: BLE001 — recorded per plan below
                frames[key] = exc
        value = frames[key]
        if isinstance(value, Exception):
            raise value
        return value

    source_down = False
    unreadable = object()  # the plan's market cannot be read: no probe, no refetch

    def probe_benchmark(plan: Mapping[str, Any], ticker: str) -> Any:
        """The live benchmark frame of the plan's market (ruling R-01): one live request
        (``fetchers.live_bars``, else ``bars``, never the per-run memo), because an outage can
        start mid-run. ``unreadable`` when the plan's market cannot be read (the plan's own
        defect); None when the source is down, and after one failed probe None for the rest of
        the run without asking again."""
        nonlocal source_down
        market = plan.get("market")
        if market not in C.MARKETS:
            return unreadable
        if source_down:
            return None
        live = fetchers.live_bars or fetchers.bars
        try:
            return live(fetchers.benchmark(ticker), as_of=as_of, market=market).frame
        except Exception:  # noqa: BLE001 — an outage decides nothing permanent
            source_down = True
            return None

    def evaluate(record: Mapping[str, Any], bars: Any, index: Any, expired: bool) -> SimResult | None:
        """The plan's outcome, or None while it is still pending and not yet expired."""
        result = simulate_plan(record, bars, index, as_of=as_of)
        if result.status == C.SIM_PENDING:
            if not expired:
                return None
            return void_result(EXPIRED_DETAIL_PREFIX + result.detail)
        return result

    def expiry_result(
        record: Mapping[str, Any], plan: Mapping[str, Any], ticker: str, exc: Exception
    ) -> SimResult | None:
        """What an expired plan whose scoring raised ``exc`` gets, or None (stays an error).

        The memo may hold a transient failure of this run (a benchmark or ticker that failed
        once), so a live benchmark probe that succeeds is followed by a fresh ticker fetch past
        the memo; both memo entries are replaced and the plan is scored again on the fresh
        frames. Only a ticker refetch or a simulation that raises again voids the plan.

        A KR bar outage (``KrBarsUnavailableError``, P-11) is never voided: it returns None
        before the probe, and a refetch that falls back keeps the plan an error."""
        if isinstance(exc, KrBarsUnavailableError):
            return None
        live_index = probe_benchmark(plan, ticker)
        if live_index is unreadable:
            return void_result(EXPIRED_DETAIL_PREFIX + _describe(exc))
        if live_index is None:
            return None
        market = plan["market"]
        live = fetchers.live_bars or fetchers.bars
        frames[(fetchers.benchmark(ticker), market)] = live_index
        try:
            fresh = verified(ticker, market, live(ticker, as_of=as_of, market=market).frame)
        except KrBarsUnavailableError as kr_exc:  # an outage decides nothing permanent (P-11)
            frames[(ticker, market)] = kr_exc
            return None
        except Exception as fetch_exc:  # noqa: BLE001 — the ticker itself is unfetchable
            frames[(ticker, market)] = fetch_exc
            return void_result(EXPIRED_DETAIL_PREFIX + _describe(fetch_exc))
        frames[(ticker, market)] = fresh
        try:
            result = evaluate(record, fresh, live_index, True)
        except Exception as sim_exc:  # noqa: BLE001 — the simulation raises on fresh data too
            return void_result(EXPIRED_DETAIL_PREFIX + _describe(sim_exc))
        return result

    view = store.view()  # F7: one parse for the pending scan and every outcome append

    def append(plan_id: str, result: SimResult) -> None:
        store.append_outcome(
            plan_id,
            outcome_record(
                plan_id=plan_id,
                result=result.to_state(),
                settle_run_id=run_id,
                as_of=as_of,
                created_at=now,
            ),
            view=view,
        )

    for record in view.pending_for_settlement():
        plan = record.get("plan") or {}
        plan_id = plan.get("plan_id", "?")
        ticker = plan.get("ticker", "?")
        expired = False
        failure: BaseException = RuntimeError("scored")  # replaced on any failure
        try:
            expired = sessions.kst_date(as_of) > settle_expiry_date(record)
            market = plan["market"]
            bars = frame(ticker, market, stock=True)
            index = frame(fetchers.benchmark(ticker), market, stock=False)
            result = evaluate(record, bars, index, expired)
            if result is None:
                still_pending += 1
                continue
        except Exception as exc:  # noqa: BLE001 — one bad plan never stops the settle run
            failure = exc
            result = expiry_result(record, plan, ticker, exc) if expired else None
        if result is not None:
            try:
                append(plan_id, result)
            except Exception as append_exc:  # noqa: BLE001 — still this plan's error
                failure = append_exc
            else:
                if result.status == C.SIM_VOID:
                    voided += 1
                else:
                    settled += 1
                continue
        errors += 1
        sys.stderr.write(f"swing settle: {ticker} {plan_id}: {_describe(failure)}\n")
    return build_settle_summary(
        as_of=as_of,
        settled=settled,
        still_pending=still_pending,
        voided=voided,
        errors=errors,
        run_id=run_id,
    )
