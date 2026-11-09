"""MANAGE test samples (P3, rulings R-54/R-55): the KR ENTER of ``KR_ENTER_PLAN_ID`` built through
the plan constructor, the 005930.KS position opened from it, the synthetic US ENTER (ruling R-09)
and the manage nights of the P1 breakout fakes.

The ENTER is decided on 2026-09-17 (Thu) 23:00 KST; B1's trigger 72,400 trades on 2026-09-18 and
fills one tick above, at 72,500. A manage run is at 23:00 KST of its night with the book rebuilt at
22:58 KST, and its Naver basic is that night's after-market quote (``localTradedAt`` 20:00 KST,
ruling R-65). The fake bars end 2026-09-25, so 2026-09-28 is the stale night.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from tests.swing._book_samples import book_dict
from tests.swing._fakes import (
    KR_INDEX,
    US_INDEX,
    bars_from,
    kr_basic_payload,
    kr_breakout_fetchers,
    kr_trend_payload,
    us_breakout_fetchers,
)
from tests.swing._llm_states import (
    GOLDEN_NOW,
    GOLDEN_SHADOW,
    KR_ENTER_PLAN_ID,
    KST,
    MARKET_REF,
    OFF_FLAGS,
    RUN_ID,
)
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tests.swing_contract.golden import US_BRACKET, US_MARKET_REF, US_SOURCES
from tradingagents.agents.context import build_instrument_context
from tradingagents.dataflows.swing_naver import KrQuoteStatus, parse_basic, parse_trend
from tradingagents.swing import contract as C
from tradingagents.swing.book import ParsedBook, book_to_state, parse_book, position_state
from tradingagents.swing.quant.builder import QuantFetchers, build_quant
from tradingagents.swing.quant.types import QuantSnapshot
from tradingagents.swing.schemas import build_entry_plan, entry_envelope
from tradingagents.swing.state import initial_state

KR_TICKER = "005930.KS"
KR_POSITION_ID = "swp-0002"
US_TICKER = "ACME"
US_POSITION_ID = "swp-0003"
US_ENTER_PLAN_ID = "sw1-debb95475a2495b9"
N3 = "2026-09-22"
N5 = "2026-09-24"
STALE_NIGHT = "2026-09-28"
SESSIONS_HELD = {"2026-09-18": 1, "2026-09-21": 2, "2026-09-22": 3, "2026-09-23": 4,
                 "2026-09-24": 5, "2026-09-25": 6, "2026-09-28": 7}
ENTER_BRACKET = {k: v for k, v in GOLDEN_SHADOW.items() if k != "pm_decision"}
KR_POSITION_SHA_N3 = "6bd68fc9463b4db3e6d3cbb33e0fe1736fbc7ccbf859267cb2b0baafcad08db9"
KR_POSITION_PYDANTIC_SHA_N3 = "782c5c4316ad2be3d36739565be70a60ca02f4a643ceff406b120965202d709b"
KR_POSITION_SHA_N3_STOP = "4016976dbb2a19b25214e4f5c89aead7e64d9660915f4075441520863e38716c"
KR_POSITION_SHA_N5 = "51be1cde0003d5375bf7d5641f137ce8596ab448aae9b321f9b6c2504b1b08f7"
KR_POSITION_SHA_STALE = "0d321f8483c68565038f6d3a1ca9014e4905a92f39655758ec7853c9fe2a30fb"
US_POSITION_SHA = "8426621cc84ff9d8a646815fd1e89ae0e29ffeff2929118cefeb51acec4e833c"
EARNINGS_TITLE = "연결재무제표기준영업(잠정)실적(공정공시)"
ADVANCE_FILINGS = (("20260701", EARNINGS_TITLE, ""), ("20260402", EARNINGS_TITLE, ""))
STARTED_FILINGS = (("20260326", EARNINGS_TITLE, ""), ("20251114", EARNINGS_TITLE, ""))
# one recent provisional-earnings filing: the fallback window opens Saturday 2026-09-26
SATURDAY_FILINGS = (("20260707", EARNINGS_TITLE, ""),)
KR_LOWER_LIMIT_N3 = 52400  # the day-1 lower limit of the 2026-09-21 close 74,800
US_NOISY_CLOSE = 119.80000305175781  # float(numpy.float32(119.80)): Yahoo's float32 noise
N3_MANAGE_FACTS = {
    "plan_signal_date": "2026-09-17", "fill_date": "2026-09-18", "window_end": "2026-09-30",
    "c_ceil": 219, "risk_per_share": 2419, "sessions_held": 3, "close": 77200.0,
    "index_close_finite": True, "open_r": 1.8524, "mfe_r": 1.9764, "mae_r": -0.1732,
    "to_target_r": 1.2815,
    "events": [{"kind": "EARNINGS_WINDOW_EST", "date_local": "2026-10-03",
                "reaction_date": "2026-10-03", "source": "dart", "confidence": "estimated",
                "blocking": True}],
    "event_candidate": None,
}


def kr_enter_plan() -> dict:
    """The KR ENTER payload a LIVE=entry run claims, built through the plan constructor."""
    env = entry_envelope(run_id=RUN_ID, ticker=KR_TICKER, trade_date=date(2026, 9, 17),
                         signal_date=date(2026, 9, 17), generated_at=GOLDEN_NOW,
                         long_term_holding=False, sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK))
    payload = build_entry_plan(env, action=C.ACTION_ENTER, decided_by=C.STAGE_PM, reason_codes=[],
                               warnings=[], market_ref=MARKET_REF, bracket=ENTER_BRACKET,
                               setup_score=80).model_dump(mode="json")
    assert payload["plan_id"] == KR_ENTER_PLAN_ID, payload["plan_id"]
    return payload


def us_enter_plan() -> dict:
    """The synthetic US ENTER (ruling R-09): golden US_BRACKET without its invalidation."""
    bracket = copy.deepcopy(US_BRACKET)
    bracket["exit_rules"]["invalidation_close_below"] = None
    env = entry_envelope(run_id=RUN_ID, ticker=US_TICKER, trade_date=date(2026, 9, 15),
                         signal_date=date(2026, 9, 15),
                         generated_at=datetime(2026, 9, 15, 23, 0, tzinfo=KST),
                         long_term_holding=False, sources=US_SOURCES)
    payload = build_entry_plan(env, action=C.ACTION_ENTER, decided_by=C.STAGE_PM, reason_codes=[],
                               warnings=[], market_ref=US_MARKET_REF, bracket=bracket,
                               setup_score=80).model_dump(mode="json")
    assert payload["plan_id"] == US_ENTER_PLAN_ID, payload["plan_id"]
    return payload


def kr_position(**overrides: Any) -> dict:
    """The 005930.KS position opened from the KR ENTER (three sessions held: the N3 night)."""
    position = {"position_id": KR_POSITION_ID, "ticker": KR_TICKER,
                "entry_plan_id": KR_ENTER_PLAN_ID, "fill_date": "2026-09-18",
                "avg_fill_price": 72500, "current_stop": 70800, "remaining_pct_of_initial": 100,
                "partial_taken": False, "sessions_held": 3, "exit_before": None, "status": "OPEN"}
    position.update(copy.deepcopy(overrides))
    return position


def us_position(**overrides: Any) -> dict:
    """The ACME position opened from the synthetic US ENTER (filled 2026-09-16)."""
    position = {"position_id": US_POSITION_ID, "ticker": US_TICKER,
                "entry_plan_id": US_ENTER_PLAN_ID, "fill_date": "2026-09-16",
                "avg_fill_price": 123.45, "current_stop": 99.5, "remaining_pct_of_initial": 100,
                "partial_taken": False, "sessions_held": 1, "exit_before": None, "status": "OPEN"}
    position.update(copy.deepcopy(overrides))
    return position


def night_as_of(night: str, hhmm: str = "23:00") -> datetime:
    """The manage run clock of ``night`` (KST)."""
    return datetime.fromisoformat(f"{night}T{hhmm}:00+09:00")


def manage_book_json(night: str = N3, *, as_of: str | None = None,
                     positions: list[dict] | None = None, **position_overrides: Any) -> str:
    """The §5.8 example book rebuilt for one manage night: ``as_of`` 22:58 KST of that night and
    the one KR position (``sessions_held`` of that night unless overridden)."""
    if positions is None:
        overrides = {"sessions_held": SESSIONS_HELD.get(night, 3), **position_overrides}
        positions = [kr_position(**overrides)]
    book = book_dict(as_of=as_of or f"{night}T22:58:00+09:00", positions=positions)
    return json.dumps(book, ensure_ascii=False)


def manage_parsed_book(night: str = N3, **kwargs: Any) -> ParsedBook:
    return parse_book(manage_book_json(night, **kwargs), required=True, now=None)


def kr_position_state(night: str = N3, *, plan: dict | None = None,
                      **position_overrides: Any) -> dict:
    """``swing_position`` as ``run_manage`` builds it (``book.position_state``)."""
    pb = manage_parsed_book(night, **position_overrides)
    return position_state(pb, KR_POSITION_ID, plan if plan is not None else kr_enter_plan())


def us_book_json(*, as_of: str = "2026-09-17T22:58:00+09:00", **position_overrides: Any) -> str:
    return json.dumps(book_dict(as_of=as_of, positions=[us_position(**position_overrides)]),
                      ensure_ascii=False)


def us_position_state(**position_overrides: Any) -> dict:
    pb = parse_book(us_book_json(**position_overrides), required=True, now=None)
    return position_state(pb, US_POSITION_ID, us_enter_plan())


def manage_initial_state(night: str = N3, *, flags: C.RunFlags = OFF_FLAGS,
                         plan: dict | None = None, **position_overrides: Any) -> dict:
    """``initial_state`` of a KR manage run on ``night`` (the state ``run_manage`` builds)."""
    pb = manage_parsed_book(night, **position_overrides)
    position = position_state(pb, KR_POSITION_ID, plan if plan is not None else kr_enter_plan())
    return initial_state(
        ticker=KR_TICKER, trade_date=night, mode=C.MODE_MANAGE, run_id=RUN_ID,
        as_of=night_as_of(night), flags=flags, book=book_to_state(pb.book), position=position,
        manage_since=position["fill_date"], track_record="",
        instrument_context=build_instrument_context(KR_TICKER),
    )


def fresh_kr_quote(basic: dict | None = None,
                   drop_basic: tuple[str, ...] = ()) -> Callable[[str, datetime], KrQuoteStatus]:
    """A fake ``kr_quote`` whose Naver basic is the after-market quote of the run's night:
    ``localTradedAt`` 20:00 KST of the ``as_of`` date (on 2026-09-17 the fixture basic itself);
    ``basic`` replaces payload fields, ``drop_basic`` removes fields (a Naver schema change)."""

    def kr_quote(ticker: str, as_of: datetime) -> KrQuoteStatus:
        night = as_of.astimezone(KST).date().isoformat()
        payload = {**kr_basic_payload(traded_at=f"{night}T20:00:00+09:00"), **(basic or {})}
        for key in drop_basic:
            payload.pop(key, None)
        return parse_basic("005930", payload)

    return kr_quote


def kr_manage_fetchers(log: Any = None, *, basic: dict | None = None,
                       drop_basic: tuple[str, ...] = (), **overrides: Any) -> QuantFetchers:
    """``kr_breakout_fetchers`` with the night's fresh Naver basic (``fresh_kr_quote``)."""
    overrides.setdefault("kr_quote", fresh_kr_quote(basic, drop_basic))
    return kr_breakout_fetchers(log, **overrides)


def manage_snapshot(night: str = N3, *, position: dict | None = None,
                    fetchers: QuantFetchers | None = None) -> QuantSnapshot:
    """``build_quant`` in manage mode on ``night`` (what the manage quant node builds)."""
    pos = position if position is not None else kr_position_state(night)
    return build_quant(pos["ticker"], as_of=night_as_of(night), mode=C.MODE_MANAGE, book=None,
                       position=pos, track_record="", executable=False,
                       fetchers=fetchers or kr_manage_fetchers(), realtime=True)


def us_manage_snapshot(*, fetchers: QuantFetchers | None = None,
                       **position_overrides: Any) -> QuantSnapshot:
    """The ACME manage snapshot at 2026-09-17 23:00 KST (signal 2026-09-16)."""
    return build_quant(US_TICKER, as_of=night_as_of("2026-09-17"), mode=C.MODE_MANAGE, book=None,
                       position=us_position_state(**position_overrides), track_record="",
                       executable=False, fetchers=fetchers or us_breakout_fetchers(),
                       realtime=True)


def locked_limit_down_fetchers(volume: float, log: Any = None, **fetch: Any) -> QuantFetchers:
    """The N3 night with 005930.KS locked at its lower limit (spec:1286): the 2026-09-22 bar is
    O=H=L=C=52,400 with ``volume``, and the trend serves the same closes, so the cross-check
    passes and only the volume decides ``price_verified`` (a zero-volume bar fails)."""
    frame = kr_breakout_frame(with_future=True).copy()
    day = pd.Timestamp(N3)
    frame.loc[day, ["Open", "High", "Low", "Close", "Adj Close"]] = float(KR_LOWER_LIMIT_N3)
    frame.loc[day, "Volume"] = float(volume)

    def kr_flow(ticker: str, as_of: datetime) -> list:
        bizdate = as_of.astimezone(KST).date() + timedelta(days=1)
        return parse_trend(kr_trend_payload(frame, bizdate=bizdate), as_of)

    bars = bars_from({KR_TICKER: frame, KR_INDEX: kr_index_frame(with_future=True)})
    return kr_manage_fetchers(log, bars=bars, kr_flow=kr_flow, **fetch)


def lagging_bars_fetchers(**fetch: Any) -> QuantFetchers:
    """Stock and index bars that end 2026-09-21: Yahoo one session behind on the N3 night."""
    cut = pd.Timestamp("2026-09-21")
    frames = {KR_TICKER: kr_breakout_frame(with_future=True), KR_INDEX: kr_index_frame(
        with_future=True)}
    return kr_manage_fetchers(bars=bars_from({k: f[f.index <= cut] for k, f in frames.items()}),
                              **fetch)


def stock_lagging_frames() -> dict[str, pd.DataFrame]:
    """005930.KS bars that end 2026-09-21 beside the full ^KS11 bars: on the N3 night the index
    is current and the stock has no 2026-09-22 bar (Yahoo lagging the stock, or a halted name)."""
    stock = kr_breakout_frame(with_future=True)
    return {KR_TICKER: stock[stock.index <= pd.Timestamp("2026-09-21")],
            KR_INDEX: kr_index_frame(with_future=True)}


def stock_lagging_fetchers(**fetch: Any) -> QuantFetchers:
    """``kr_manage_fetchers`` over ``stock_lagging_frames`` (final review M1)."""
    return kr_manage_fetchers(bars=bars_from(stock_lagging_frames()), **fetch)


def us_noisy_close_fetchers(close: float = US_NOISY_CLOSE) -> QuantFetchers:
    """ACME whose 2026-09-16 close carries Yahoo's float32 noise (ruling R-26)."""
    frame = us_breakout_frame(partial_today=True).copy()
    frame.loc[pd.Timestamp("2026-09-16"), ["Close", "Adj Close"]] = close
    return us_breakout_fetchers(bars=bars_from({US_TICKER: frame, US_INDEX: us_index_frame(
        partial_today=True)}))
