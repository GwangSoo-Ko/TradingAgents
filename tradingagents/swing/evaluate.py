"""Bar-walk evaluator: score one stored plan against confirmed daily bars (spec §6.3).

Only the ``settle`` command calls this module. Prices are ``Decimal`` (floats enter
through ``ticks.to_dec``); slippage is one tick in the adverse direction at the price; R
values, the benchmark return and alpha are rounded half-even to 4 decimals. The intraday
path of a bar is O→L→H→C when C ≥ O, else O→H→L→C. The walk runs over every confirmed stock
session after the signal session; the index is matched to the stock by date (never by
position) and is used only for the benchmark return.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import pandas as pd

from tradingagents.swing import contract as C
from tradingagents.swing.quant import sessions, ticks

(
    TARGET,
    STOP,
    GAP_STOP,
    TIME_STOP,
    EXIT_BEFORE_EVENT,
    INVALIDATION_EXIT,
    NO_FILL,
    CANCEL_GAP_UP,
    CANCEL_GAP_DOWN,
    VOID_CORP_ACTION,
) = C.EXIT_CLASSES

R_QUANTUM = Decimal("0.0001")
_BAR_COLUMNS = ("Open", "High", "Low", "Close")
_DIGEST_FIELDS = ("o", "h", "l", "c")


@dataclass(frozen=True)
class SimResult:
    """Outcome of one simulated plan; ``to_state()`` is the JSON stored in the outcome record."""

    status: str  # C.SIM_SETTLED | C.SIM_PENDING | C.SIM_VOID
    exit_class: str | None
    fill_date: str | None
    fill_price: int | float | None
    exit_date: str | None
    exit_price: int | float | None
    planned_r: float | None
    realized_r: float | None
    mae_r: float | None
    mfe_r: float | None
    sessions_held: int | None
    bench_ret: float | None
    alpha: float | None
    ambiguous: bool
    conservative_r: float | None
    detail: str = ""

    def to_state(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class _Plan:
    market: str
    signal_date: date
    kind: str
    trigger: Decimal | None
    limit: Decimal
    stop: Decimal
    target: Decimal
    time_stop: int
    time_exit: str
    exit_before: date | None
    invalidation: Decimal | None
    risk_per_share: Decimal
    c: Decimal


_Bar = tuple[date, Decimal, Decimal, Decimal, Decimal]


def _result(status: str, **fields: Any) -> SimResult:
    base: dict[str, Any] = {
        "exit_class": None,
        "fill_date": None,
        "fill_price": None,
        "exit_date": None,
        "exit_price": None,
        "planned_r": None,
        "realized_r": None,
        "mae_r": None,
        "mfe_r": None,
        "sessions_held": None,
        "bench_ret": None,
        "alpha": None,
        "ambiguous": False,
        "conservative_r": None,
        "detail": "",
    }
    base.update(fields)
    return SimResult(status=status, **base)


def _pending(detail: str) -> SimResult:
    return _result(C.SIM_PENDING, detail=detail)


def void_result(detail: str) -> SimResult:
    """A ``VOID`` outcome with no exit class: the plan can no longer be scored (settle's expiry,
    backlog F6). Every number is None, so the track record never scores it."""
    return _result(C.SIM_VOID, detail=detail)


def _r4(x: Decimal) -> float:
    return float(x.quantize(R_QUANTUM, rounding=ROUND_HALF_EVEN))


def _price(p: Decimal, market: str) -> int | float:
    try:
        return ticks.price_out(p, market)
    except ValueError:  # a raw bar price off the 2-dp / integer grid
        return float(p)


def _opt_dec(value: Any) -> Decimal | None:
    return None if value is None else ticks.D(value)


def _plan_of(record: Mapping[str, Any]) -> _Plan:
    b = record["bracket_for_eval"]
    market = record["plan"]["market"]
    entry, exit_rules, sizing = b["entry"], b["exit_rules"], b["sizing"]
    limit = ticks.D(entry["limit_price"])
    exit_before = exit_rules.get("exit_before")
    return _Plan(
        market=market,
        signal_date=date.fromisoformat(record["key"]["signal_date"]),
        kind=entry["kind"],
        trigger=_opt_dec(entry.get("trigger_price")),
        limit=limit,
        stop=ticks.D(b["stop"]["price"]),
        target=ticks.D(b["target"]["price"]),
        time_stop=int(exit_rules["time_stop_sessions"]),
        time_exit=exit_rules["time_exit_execution"],
        exit_before=None if exit_before is None else date.fromisoformat(exit_before),
        invalidation=_opt_dec(exit_rules.get("invalidation_close_below")),
        risk_per_share=ticks.D(sizing["risk_per_share"]),
        c=ticks.c_ceil(limit, int(sizing["cost_bps_roundtrip"]), market),
    )


def _bars(frame: pd.DataFrame) -> list[_Bar | None]:
    """(date, O, H, L, C) per row; None for a row with a missing O/H/L/C."""
    out: list[_Bar | None] = []
    for ts, *values in zip(frame.index, *(frame[col] for col in _BAR_COLUMNS), strict=True):
        if any(pd.isna(v) for v in values):
            out.append(None)
            continue
        o, h, lo, c = (ticks.D(float(v)) for v in values)
        out.append((pd.Timestamp(ts).date(), o, h, lo, c))
    return out


def _dates(frame: pd.DataFrame) -> list[date]:
    return [pd.Timestamp(ts).date() for ts in frame.index]


def _path(o: Decimal, h: Decimal, lo: Decimal, c: Decimal) -> list[Decimal]:
    return [o, lo, h, c] if c >= o else [o, h, lo, c]


def _after(points: Sequence[Decimal], level: Decimal, *, rising: bool) -> list[Decimal]:
    """The path from the first point where it reaches ``level`` in the given direction."""
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        if (rising and a < level <= b) or (not rising and a > level > b):
            return [level, *points[i + 1:]]
    raise ValueError(f"the bar path never reaches {level}")


def _walk(
    points: Sequence[Decimal], stop: Decimal, target: Decimal
) -> tuple[str | None, list[Decimal]]:
    """First touch of the stop or the target along a path that starts strictly between them."""
    visited = [points[0]]
    for b in points[1:]:
        if b <= stop:
            visited.append(stop)
            return STOP, visited
        if b >= target:
            visited.append(target)
            return TARGET, visited
        visited.append(b)
    return None, visited


def _corp_action(signal: _Bar, digest: Mapping[str, Any], market: str) -> bool:
    for value, key in zip(signal[1:], _DIGEST_FIELDS, strict=True):
        if digest.get(key) is None:  # a NaN signal-bar field is stored as null (builder)
            continue
        stored = ticks.D(digest[key])
        if abs(value - stored) > ticks.tick_size(stored, market):
            return True
    return False


def _locked(bar: _Bar, level: Decimal) -> bool:
    _, o, h, lo, c = bar
    return o == h == lo == c == level


def simulate_plan(
    record: Mapping[str, Any],
    bars: pd.DataFrame,
    index_bars: pd.DataFrame,
    *,
    as_of: datetime,
) -> SimResult:
    """Walk the stock's confirmed bars after ``signal_date`` and score the stored bracket."""
    p = _plan_of(record)
    stock_frame = sessions.confirmed_frame(bars, p.market, as_of)
    stock_dates = _dates(stock_frame)
    stock = _bars(stock_frame)
    index_rows = [b for b in _bars(sessions.confirmed_frame(index_bars, p.market, as_of)) if b]
    index = {b[0]: (b[1], b[4]) for b in index_rows}

    if p.signal_date not in stock_dates:
        return _pending("signal bar missing")
    sig_pos = stock_dates.index(p.signal_date)
    signal = stock[sig_pos]
    if signal is None:
        return _pending("signal bar has missing values")
    digest = (record.get("brief_digest") or {}).get("signal_bar")
    if digest and _corp_action(signal, digest, p.market):
        return _result(
            C.SIM_VOID,
            exit_class=VOID_CORP_ACTION,
            detail="signal bar differs from the stored digest by more than one tick",
        )
    walk = stock[sig_pos + 1:]
    if not walk:
        return _pending("no session after the signal date")
    return _walk_sessions(p, signal, walk, index)


def _walk_sessions(
    p: _Plan,
    signal: _Bar,
    walk: Sequence[_Bar | None],
    index: Mapping[date, tuple[Decimal, Decimal]],
) -> SimResult:
    first = walk[0]
    if first is None:
        return _pending("first session bar has missing values")
    d1, o, h, lo, c = first

    def no_trade(exit_class: str) -> SimResult:
        return _result(
            C.SIM_SETTLED,
            exit_class=exit_class,
            exit_date=d1.isoformat(),
            planned_r=0.0,
            realized_r=0.0,
            conservative_r=0.0,
            sessions_held=0,
        )

    if p.market == C.MARKET_KR and _locked(first, ticks.krx_daily_limits(signal[4])[1]):
        return no_trade(NO_FILL)
    path = _path(o, h, lo, c)
    if p.kind == C.ENTRY_BUY_STOP_LIMIT:
        if o > p.limit:
            return no_trade(CANCEL_GAP_UP)
        if o <= p.stop:
            return no_trade(CANCEL_GAP_DOWN)
        if p.trigger is not None and p.trigger <= o:
            fill, held = min(p.limit, ticks.tick_up(o, p.market)), path
        elif p.trigger is not None and p.trigger <= h:
            fill = min(p.limit, ticks.tick_up(p.trigger, p.market))
            held = _after(path, p.trigger, rising=True)
        else:
            return no_trade(NO_FILL)
    elif p.kind == C.ENTRY_LIMIT:
        if o <= p.stop:
            return no_trade(CANCEL_GAP_DOWN)
        if o <= p.limit:
            fill, held = o, path
        elif lo < p.limit:
            fill, held = p.limit, _after(path, p.limit, rising=False)
        else:
            return no_trade(NO_FILL)
    else:
        raise ValueError(f"unknown entry kind {p.kind!r}")

    seen: list[Decimal] = []

    def settled(
        exit_class: str, d: date, price: Decimal, k: int, *, ambiguous: bool = False
    ) -> SimResult:
        net = price - fill - p.c
        planned = net / p.risk_per_share
        stop_planned = (ticks.tick_down(p.stop, p.market) - fill - p.c) / p.risk_per_share
        bench = alpha = None
        if d1 in index and d in index:
            bench_dec = index[d][1] / index[d1][0] - 1
            bench = _r4(bench_dec)
            alpha = _r4(price / fill - 1 - bench_dec)
        return _result(
            C.SIM_SETTLED,
            exit_class=exit_class,
            fill_date=d1.isoformat(),
            fill_price=_price(fill, p.market),
            exit_date=d.isoformat(),
            exit_price=_price(price, p.market),
            planned_r=_r4(planned),
            realized_r=_r4(net / (fill - p.stop + p.c)),
            mae_r=_r4((min(seen) - fill - p.c) / p.risk_per_share),
            mfe_r=_r4((max(seen) - fill - p.c) / p.risk_per_share),
            sessions_held=k,
            bench_ret=bench,
            alpha=alpha,
            ambiguous=ambiguous,
            conservative_r=_r4(stop_planned if ambiguous else planned),
        )

    pending_open: str | None = None
    prev_close = signal[4]
    for i, bar in enumerate(walk):
        if bar is None:
            return _pending("a held session bar has missing values")
        d, o, h, lo, c = bar
        k = i + 1
        if k == 1:
            segment = held
        else:
            if p.market == C.MARKET_KR and _locked(bar, ticks.krx_daily_limits(prev_close)[0]):
                seen.append(o)  # limit-down lock: nothing can be sold this session
                prev_close = c
                continue
            if pending_open is not None:
                seen.append(o)
                return settled(pending_open, d, o, k)
            if o <= p.stop:
                seen.append(o)
                return settled(GAP_STOP, d, ticks.tick_down(o, p.market), k)
            if o >= p.target:
                seen.append(o)
                return settled(TARGET, d, o, k)
            segment = _path(o, h, lo, c)
        event, visited = _walk(segment, p.stop, p.target)
        seen.extend(visited)
        if event is not None:
            ambiguous = min(segment) <= p.stop and max(segment) >= p.target
            price = ticks.tick_down(p.stop, p.market) if event == STOP else p.target
            return settled(event, d, price, k, ambiguous=ambiguous)
        nxt = walk[i + 1][0] if i + 1 < len(walk) and walk[i + 1] is not None else None
        if p.exit_before is not None:
            if nxt is None and i + 1 < len(walk):
                return _pending("the next session bar has missing values")
            next_session = nxt if nxt is not None else sessions.next_weekday(d)
            if next_session >= p.exit_before:
                return settled(EXIT_BEFORE_EVENT, d, c, k)
            if nxt is None:
                return _pending("next session versus exit_before is not decidable at the last bar")
        # ``>=`` so a time stop blocked by a limit-down lock fires at the next tradable close.
        if k >= p.time_stop:
            if p.time_exit == C.TIME_EXIT_CLOSING_AUCTION:
                return settled(TIME_STOP, d, c, k)
            pending_open = TIME_STOP
        elif p.invalidation is not None and c < p.invalidation:
            pending_open = INVALIDATION_EXIT
        prev_close = c
    return _pending("the holding window is not fully traded yet")
