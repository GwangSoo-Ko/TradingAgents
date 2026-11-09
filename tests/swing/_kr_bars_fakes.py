"""In-process Naver KR bar fakes (P4B-2, design C10).

Every helper builds Naver's answer from one synthetic bar frame, so a bundle built from the
frame Yahoo serves agrees with it ("match, no correction") and a test changes one side to make
them disagree:

* ``list_rows_from``: the daily list (raw KRX rows; ``base_price`` = the previous close);
* ``minute_bars_from``: KRX minute bars whose regular-session aggregate is the frame row;
* ``chart_rows_from``: the adjusted chart (prices times the factors of later events);
* ``bundle_from`` / ``kr_daily_fetcher``: a ``KrDailyBundle`` and a ``QuantFetchers.kr_daily``;
* ``kr_bars_body``: the JSON body Naver answers for one list, minute or chart request;
* ``split_frame`` / ``edit_frame``: raw prints around a split, a frame with cells edited.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time
from typing import Any

import pandas as pd

from tradingagents.dataflows import swing_naver
from tradingagents.dataflows.swing_naver import ChartRow, DailyListRow, KrDailyBundle, MinuteBar
from tradingagents.swing.quant import ticks
from tradingagents.swing.quant.sessions import KST

_PRICES = ("Open", "High", "Low", "Close", "Adj Close")


def nearest_tick(x: float) -> int:
    """The KRX tick price nearest ``x`` (a tie goes to the lower one)."""
    low, high, d = ticks.floor_tick(x, "KR"), ticks.ceil_tick(x, "KR"), ticks.D(x)
    return int(low if d - low <= high - d else high)


def list_rows_from(frame: pd.DataFrame, *,
                   after_hours: Mapping[date, tuple[int, int, int]] | None = None,
                   halted: Iterable[date] = (), base_override: Mapping[date, int] | None = None,
                   events: Mapping[date, float] | None = None) -> list[DailyListRow]:
    """The daily list of ``frame``, ascending. ``base_price(d)`` is Close(d-1) (the first row:
    its Open); on an ``events`` day it is the nearest tick price to Close(d-1) x f;
    ``base_override`` replaces it. ``after_hours[d] = (H, L, C)`` replaces the row's H/L/C (the
    KRX after-hours prints of 2026-09-14+). A ``halted`` day is O=H=L=0, V=0, C=base."""
    stops, rows, prev = set(halted), [], None
    for ts, row in frame.iterrows():
        day = ts.date()
        base = int(row["Open"]) if prev is None else int(prev)
        if events and day in events and prev is not None:
            base = nearest_tick(prev * events[day])
        if base_override and day in base_override:
            base = int(base_override[day])
        if day in stops:
            rows.append(DailyListRow(day, base, 0, 0, 0, base, 0))
        else:
            high, low, close = (after_hours or {}).get(
                day, (row["High"], row["Low"], row["Close"]))
            rows.append(DailyListRow(day, base, int(row["Open"]), int(high), int(low),
                                     int(close), int(row["Volume"])))
        prev = float(row["Close"])
    return rows


def minute_bars_from(frame: pd.DataFrame, sessions: Iterable[date], *,
                     late_close: Iterable[date] = ()) -> list[MinuteBar]:
    """KRX minute bars of ``sessions``: 09:00 (O, H, L, O), 15:30 at C, 15:40 at C, a 15:45 bar
    one tick above C on a ``late_close`` day, 16:10 at C (after hours). The 09:00 bar carries the
    session volume less one share per other bar. A halted (Volume 0) session has none."""
    wanted, late, out = set(sessions), set(late_close), []
    for ts, row in frame.iterrows():
        day = ts.date()
        if day not in wanted or float(row["Volume"]) == 0:
            continue
        o, h, lo, c = (int(row[k]) for k in ("Open", "High", "Low", "Close"))
        prints = [((9, 0), o, h, lo, o), ((15, 30), c, c, c, c), ((15, 40), c, c, c, c)]
        if day in late:
            up = int(ticks.tick_up(c, "KR"))
            prints.append(((15, 45), up, up, up, up))
        prints.append(((16, 10), c, c, c, c))
        for i, ((hh, mm), bo, bh, bl, bc) in enumerate(prints):
            volume = int(row["Volume"]) - (len(prints) - 1) if i == 0 else 1
            at = datetime.combine(day, time(hh, mm), tzinfo=KST)
            out.append(MinuteBar(at, bo, bh, bl, bc, volume))
    return sorted(out, key=lambda b: b.at)


def chart_rows_from(frame: pd.DataFrame, *,
                    events: Mapping[date, float] | None = None) -> list[ChartRow]:
    """Naver's adjusted chart of ``frame``: every price times the product of the ``events``
    factors after its session, every volume divided by it (untruncated floats)."""
    out = []
    for ts, row in frame.iterrows():
        day, cum = ts.date(), 1.0
        for event_day, factor in (events or {}).items():
            if event_day > day:
                cum *= factor
        out.append(ChartRow(day, float(row["Open"]) * cum, float(row["High"]) * cum,
                            float(row["Low"]) * cum, float(row["Close"]) * cum,
                            float(row["Volume"]) / cum))
    return out


def bundle_from(frame: pd.DataFrame, *, signal_date: date, realtime: bool = True,
                minute_sessions: int = swing_naver.MINUTE_RETENTION_SESSIONS,
                events: Mapping[date, float] | None = None,
                chart_events: Mapping[date, float] | None = None,
                after_hours: Mapping[date, tuple[int, int, int]] | None = None,
                halted: Iterable[date] = (), base_override: Mapping[date, int] | None = None,
                stored: dict | None = None, chart: bool = True, minute: bool = True,
                list_complete: bool = True, list_from: date | None = None,
                list_drop: Iterable[date] = (), keep_future: bool = False) -> KrDailyBundle:
    """A ``KrDailyBundle`` of ``frame``.

    ``events`` feeds the list base prices and the chart; ``chart_events`` (default ``events``)
    feeds only the chart, so a test can make the chart contradict ``basePrice``. Realtime: list
    and chart rows after ``signal_date`` are dropped (``keep_future`` keeps them, the shape the
    subprocess harness serves) and the minute bars are the last ``minute_sessions`` sessions up
    to ``signal_date``; non-realtime: every row is kept and there are no minute bars.
    ``minute=False`` / ``chart=False`` is a failed request (``None``). ``list_from`` drops the
    list rows before it, ``list_drop`` the named sessions."""
    rows = list_rows_from(frame, after_hours=after_hours, halted=halted,
                          base_override=base_override, events=events)
    dropped = set(list_drop)
    rows = [r for r in rows
            if r.session not in dropped and (list_from is None or r.session >= list_from)]
    cut = realtime and not keep_future
    if cut:
        rows = [r for r in rows if r.session <= signal_date]
    days = [ts.date() for ts in frame.index if ts.date() <= signal_date]
    minute_bars: tuple[MinuteBar, ...] | None = None
    if minute:
        minute_bars = ()
        if realtime and minute_sessions > 0:  # never days[-0:], which is every session
            minute_bars = tuple(minute_bars_from(frame, days[-minute_sessions:]))
    chart_rows = None
    if chart:
        factors = events if chart_events is None else chart_events
        chart_rows = tuple(c for c in chart_rows_from(frame, events=factors)
                           if not cut or c.session <= signal_date)
    return KrDailyBundle(list_rows=tuple(rows), list_complete=list_complete,
                         minute_bars=minute_bars, chart_rows=chart_rows, stored=stored)


def kr_daily_fetcher(frame: pd.DataFrame, **kw: Any) -> Callable[..., KrDailyBundle]:
    """A ``QuantFetchers.kr_daily`` over ``frame``. With ``minute_end`` it builds the realtime
    bundle of the last frame session up to ``minute_end``; without, the non-realtime bundle of
    the whole frame. ``since``, ``minute_start`` and ``use_store`` are ignored; ``kw`` goes to
    ``bundle_from``."""

    def kr_daily(ticker: str, *, since: date, minute_start: date | None,
                 minute_end: date | None, use_store: bool) -> KrDailyBundle:
        if minute_end is not None:
            day = max(ts.date() for ts in frame.index if ts.date() <= minute_end)
            return bundle_from(frame, signal_date=day, realtime=True, **kw)
        return bundle_from(frame, signal_date=frame.index[-1].date(), realtime=False, **kw)

    return kr_daily


def _list_item(r: DailyListRow) -> dict:
    return {"tradingDateKst": r.session.isoformat(), "basePrice": str(r.base_price),
            "openingPrice": str(r.open), "highPrice": str(r.high), "lowPrice": str(r.low),
            "closingPrice": str(r.close), "tradingVolume": str(r.volume),
            "tradingValue": "1.000"}


def _minute_item(b: MinuteBar) -> dict:
    return {"localDateTime": b.at.strftime("%Y%m%d%H%M%S"), "openPrice": b.open,
            "highPrice": b.high, "lowPrice": b.low, "currentPrice": b.close,
            "accumulatedTradingVolume": b.volume}


def _chart_item(c: ChartRow) -> dict:
    return {"localDate": c.session.strftime("%Y%m%d"), "openPrice": c.open,
            "highPrice": c.high, "lowPrice": c.low, "closePrice": c.close,
            "accumulatedTradingVolume": c.volume}


def kr_bars_body(kind: str, params: Mapping[str, Any], frame: pd.DataFrame) -> Any:
    """The JSON body Naver answers for one P4B-2 request over ``frame`` (design Appendix A).

    ``list`` pages newest first by ``size``: without ``cursor`` from the newest row, with one
    the rows strictly before its date. ``minute`` serves the bars of the sessions in
    ``startDateTime``..``endDateTime``, ``chart`` the chart rows in it (no events)."""
    if kind == "list":
        rows = list_rows_from(frame)
        if "cursor" in params:
            cursor = str(params["cursor"])
            text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
            end = datetime.strptime(text, "%Y%m%d").date()
            rows = [r for r in rows if r.session < end]
        page = rows[::-1][: int(params["size"])]
        return {"isSuccess": True, "result": {
            "hasNext": len(rows) > len(page),
            "cursor": swing_naver.daily_list_cursor(page[-1].session) if page else None,
            "items": [_list_item(r) for r in page]}}
    start = datetime.strptime(str(params["startDateTime"])[:8], "%Y%m%d").date()
    end = datetime.strptime(str(params["endDateTime"])[:8], "%Y%m%d").date()
    days = [ts.date() for ts in frame.index if start <= ts.date() <= end]
    if kind == "minute":
        return {"isSuccess": True, "result": {
            "priceInfos": [_minute_item(b) for b in minute_bars_from(frame, days)]}}
    return [_chart_item(c) for c in chart_rows_from(frame) if start <= c.session <= end]


def split_frame(frame: pd.DataFrame, day: date, *, ratio: int) -> pd.DataFrame:
    """Raw KRX prints around a 1:``ratio`` split on ``day``: from ``day`` on, every price (Adj
    Close included) is divided by ``ratio`` and floored to the tick, and the volume multiplied."""
    out = frame.copy()
    rows = out.index >= pd.Timestamp(day)
    for column in _PRICES:
        out.loc[rows, column] = [float(ticks.floor_tick(ticks.D(v) / ratio, "KR"))
                                 for v in out.loc[rows, column]]
    out.loc[rows, "Volume"] = out.loc[rows, "Volume"] * ratio
    return out


def edit_frame(frame: pd.DataFrame, day: date, **cells: float) -> pd.DataFrame:
    """A copy of ``frame`` with the named cells of ``day`` set; ``Adj Close`` follows ``Close``."""
    out = frame.copy()
    stamp = pd.Timestamp(day)
    for column, value in cells.items():
        out.loc[stamp, column] = float(value)
        if column == "Close":
            out.loc[stamp, "Adj Close"] = float(value)
    return out
