"""P4B2-05: reconciliation, the strict window and the result (design §5.4, §5.5, §5.7)."""

from __future__ import annotations

import dataclasses
import json
import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tests.swing._kr_bars_fakes import (
    bundle_from,
    edit_frame,
    list_rows_from,
    minute_bars_from,
    split_frame,
)
from tests.swing._synthetic import kr_breakout_frame
from tradingagents.dataflows import swing_bars, swing_naver
from tradingagents.swing import contract as C, rules, settle
from tradingagents.swing.quant import kr_bars, kr_signals, sessions

KST = ZoneInfo("Asia/Seoul")
GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
D = date(2026, 9, 17)
PRICES = ("Open", "High", "Low", "Close")
YAHOO_K = 0.99326  # Yahoo's own pre-event factor (207940 2026-10-01 shape), not Naver's


def _verify(frame, bundle, *, realtime=True, as_of=GOLDEN_NOW):
    return kr_bars.verify(sessions.confirmed_frame(frame, "KR", as_of), bundle,
                          signal_date=D, as_of=as_of, realtime=realtime)


def _scale(frame, days, k):
    """Yahoo's own back-adjustment of ``days``: O/H/L/C/Adj Close times k, Volume kept."""
    out = frame.copy()
    rows = out.index.isin([pd.Timestamp(d) for d in days])
    out.loc[rows, [*PRICES, "Adj Close"]] *= k
    return out


def _cells(res, *fields):
    return [tuple(getattr(a, f) for f in fields) for a in res.audit]


# --- store entries (the P4B2-02 schema; dates are ISO strings, prices ints) --------------------

def _stored_bar(day, o, h, lo, c):
    return {"session": day.isoformat(), "open": o, "high": h, "low": lo, "close": c,
            "fetched_at": f"{day.isoformat()}T21:30:00+09:00", "factor": "1"}


def _stored_row(day, base, o, h, lo, c, v):
    return {"session": day.isoformat(), "base_price": base, "open": o, "high": h, "low": lo,
            "close": c, "volume": v}


def _stored_rows(rows):
    return [{**dataclasses.asdict(r), "session": r.session.isoformat()} for r in rows]


def _store(*, regular_bars=(), list_rows=()):
    return {"v": 1, "list_rows": list(list_rows), "regular_bars": list(regular_bars),
            "events": [], "events_through": None}


# --- tests ---------------------------------------------------------------------------------------

def test_matching_frame_is_verified_and_unchanged():
    frame = kr_breakout_frame()
    res = _verify(frame, bundle_from(frame, signal_date=D))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok and res.audit == ()
    assert not res.window_unverified and not res.signal_bar_unverified and res.events == ()
    pd.testing.assert_frame_equal(res.raw, frame)
    pd.testing.assert_frame_equal(res.adj, frame)
    assert res.base_price == 71_200 and not res.has_adjusted_rows
    summary = json.loads(json.dumps(res.summary(), allow_nan=False))
    assert (summary["path"], summary["corrections"], summary["corrected"], summary["recent"],
            summary["unverified"], summary["events"], summary["base_price"]) == \
        (kr_bars.BARS_PATH_VERIFIED, {}, 0, [], [], [], 71_200)
    payload = res.store_payload  # design §5.9: the minute-window bars, D too; no "v"
    assert "v" not in payload and payload["events"] == []
    assert payload["events_through"] == "2026-09-17"
    stored = {b["session"] for b in payload["regular_bars"]}
    assert {"2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17"} <= stored
    assert stored <= {ts.date().isoformat() for ts in frame.index[-7:]}
    assert len(payload["list_rows"]) == len(frame) - 1  # rows <= D-1


def test_wrong_old_close_is_corrected_and_recorded():
    true = kr_breakout_frame()
    served = edit_frame(true, date(2026, 7, 23), Close=70_050)
    res = _verify(served, bundle_from(true, signal_date=D))
    assert res.raw.loc["2026-07-23", "Close"] == 70_100
    assert res.raw.loc["2026-07-23", "Adj Close"] == 70_100  # Adj Close follows Close
    assert _cells(res, "session", "column", "kind", "yahoo", "value", "verified") == \
        [(date(2026, 7, 23), "Close", "OFF_TICK", 70_050, 70_100, True)]
    assert res.recent_ok and not res.has_adjusted_rows  # outside the 20-row window
    assert res.summary()["corrections"] == {"OFF_TICK": 1} and res.summary()["recent"] == []
    assert res.summary()["corrected"] == 1


def test_on_tick_mismatch_in_window_is_corrected_and_passes():
    true = kr_breakout_frame()
    served = edit_frame(true, date(2026, 9, 10), Close=71_000)
    res = _verify(served, bundle_from(true, signal_date=D))
    assert res.recent_ok and res.raw.loc["2026-09-10", "Close"] == 71_200
    assert _cells(res, "session", "column", "kind", "yahoo", "value") == \
        [(date(2026, 9, 10), "Close", "ON_TICK_MISMATCH", 71_000, 71_200)]
    assert [(r["session"], r["kind"]) for r in res.summary()["recent"]] == \
        [("2026-09-10", "ON_TICK_MISMATCH")]


def test_confirmed_midpoint_high_passes_unconfirmed_fails():
    day = date(2026, 9, 10)
    true = edit_frame(kr_breakout_frame(), day, High=72_350)
    agreed = _verify(true, bundle_from(true, signal_date=D))  # Naver agrees
    assert agreed.recent_ok and agreed.audit == ()
    assert agreed.raw.loc["2026-09-10", "High"] == 72_350
    served = edit_frame(kr_breakout_frame(), day, High=72_350)
    res = _verify(served, bundle_from(kr_breakout_frame(), signal_date=D))  # Naver: 72,300
    assert res.recent_ok and res.raw.loc["2026-09-10", "High"] == 72_300  # corrected
    # 72,350 is a valid High shape after 2025-03-04, so the kind is ON_TICK_MISMATCH
    assert _cells(res, "session", "column", "kind") == [(day, "High", "ON_TICK_MISMATCH")]
    bad = edit_frame(kr_breakout_frame(), day, High=72_330)
    res = _verify(bad, bundle_from(bad, signal_date=D))  # Naver also bad
    assert not res.recent_ok and res.window_unverified  # the list row fails its self-check
    assert not res.signal_bar_unverified and "2026-09-10" in res.summary()["unverified"]


def test_range_cell_midpoint_passes_within_bounds_u6():
    day = date(2026, 9, 14)
    true = edit_frame(kr_breakout_frame(), day, High=72_350)
    # 09-14 is outside the 3-session minute window; the list H/L/C carry after-hours prints
    b = bundle_from(true, signal_date=D, minute_sessions=3,
                    after_hours={day: (73_100, 70_100, 73_000)})
    res = _verify(true, b)
    assert res.recent_ok and not res.window_unverified and res.audit == ()
    assert res.raw.loc["2026-09-14", "High"] == 72_350  # kept (U6)
    assert res.raw.loc["2026-09-14", "Close"] == 71_200  # not the list's 73,000


def test_range_cell_out_of_bounds_is_clipped_and_blocks_in_window():
    day = date(2026, 9, 14)
    served = edit_frame(kr_breakout_frame(), day, High=73_500)
    b = bundle_from(kr_breakout_frame(), signal_date=D, minute_sessions=3)
    res = _verify(served, b)
    assert res.window_unverified and not res.recent_ok and not res.signal_bar_unverified
    assert res.raw.loc["2026-09-14", "High"] == 72_300
    assert _cells(res, "session", "column", "kind", "yahoo", "value", "verified") == \
        [(day, "High", "CLIPPED", 73_500, 72_300, False)]
    assert res.summary()["unverified"] == ["2026-09-14"]


@pytest.mark.parametrize("naver_factor", [None, 0.99])
def test_scaled_rows_are_reverted_before_range_checks(naver_factor):
    """Yahoo multiplied the seven sessions before an event by its own factor (207940's
    2026-10-01 shape; 036930's when Naver has no event at all). Naver's list is raw.

    ``naver_factor=None``: Naver has no event. ``0.99``: the event is on D with Naver's own
    factor, which (not Yahoo's 0.99326) builds ``adj``. Minute bars cover 09-16 and D, so
    09-14 and 09-15 are range rows whose High/Low are checked only after dividing by k.
    """
    true = kr_breakout_frame()
    scaled_days = [ts.date() for ts in true.index[-8:-1]]  # 09-08 .. 09-16
    served = _scale(true, scaled_days, YAHOO_K)
    events = None if naver_factor is None else {D: naver_factor}
    res = _verify(served, bundle_from(true, signal_date=D, minute_sessions=2, events=events))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok
    assert not res.window_unverified and not res.signal_bar_unverified
    pd.testing.assert_frame_equal(res.raw, true)  # every cell back to raw
    assert (res.raw[list(PRICES)] % 1 == 0).all().all()  # no float value left
    assert sorted(_cells(res, "session", "column")) == \
        sorted((d, c) for d in scaled_days for c in PRICES)
    assert {a.kind for a in res.audit} == {"SCALED"} and all(a.verified for a in res.audit)
    if naver_factor is None:
        assert res.events == () and not res.has_adjusted_rows and res.base_price == 71_200
        pd.testing.assert_frame_equal(res.adj, true)
    else:
        assert [(e.session, e.method) for e in res.events] == [(D, "exact")]
        assert abs(res.events[0].factor - Decimal("0.99")) < Decimal("0.000001")
        assert res.base_price == 70_500 and res.has_adjusted_rows
        pre = true.index < pd.Timestamp(D)
        for col in PRICES:
            assert res.adj.loc[pre, col].tolist() == \
                pytest.approx((true.loc[pre, col] * 0.99).tolist())
        pd.testing.assert_series_equal(res.adj.loc[pd.Timestamp(D)], true.loc[pd.Timestamp(D)])


def test_reconcile_inserts_and_fills_without_nan():
    true = kr_breakout_frame()
    served = true.drop(pd.Timestamp("2026-08-12"))  # Yahoo-missing session
    served.loc[pd.Timestamp("2026-08-03"), "High"] = float("nan")  # old NaN cell
    res = _verify(served, bundle_from(true, signal_date=D))
    assert pd.Timestamp("2026-08-12") in res.raw.index and not res.raw.isna().any().any()
    assert {a.kind for a in res.audit} == {"MISSING_SESSION", "NAN_FILL"}
    pd.testing.assert_frame_equal(res.raw, true)  # both filled from exact values
    assert all(a.verified for a in res.audit) and res.recent_ok
    # the list reaches further back than Yahoo: only sessions after Yahoo's first are inserted
    short = true.iloc[10:]
    res = _verify(short, bundle_from(true, signal_date=D))
    assert res.raw.index[0] == short.index[0] and len(res.raw) == len(short) and res.audit == ()
    # D is the exception: its NaN stays (BAR_NAN downstream), even with the minute bar at hand
    nan_d = true.copy()
    nan_d.loc[pd.Timestamp(D), "Close"] = float("nan")
    res = _verify(nan_d, bundle_from(true, signal_date=D))
    assert math.isnan(res.raw.loc[pd.Timestamp(D), "Close"]) and not res.recent_ok
    assert not res.raw.drop(pd.Timestamp(D)).isna().any().any()
    assert all(a.session != D for a in res.audit)


def test_missing_d_minute_blocks_realtime():
    frame = kr_breakout_frame()
    res = _verify(frame, bundle_from(frame, signal_date=D, minute_sessions=0))
    assert res.path == kr_bars.BARS_PATH_VERIFIED  # older rows still corrected
    assert res.signal_bar_unverified and not res.recent_ok and not res.window_unverified
    # a D close that is wrong but inside the day's range: corrected with the minute bar ...
    served = edit_frame(frame, D, Close=71_100)
    res = _verify(served, bundle_from(frame, signal_date=D))
    assert res.recent_ok and not res.signal_bar_unverified
    assert res.raw.loc[pd.Timestamp(D), "Close"] == 71_200
    assert _cells(res, "session", "column", "kind") == [(D, "Close", "ON_TICK_MISMATCH")]
    # ... and blocked without one: a range check can never pass the signal bar (C12); the
    # unverified D keeps its Yahoo values
    res = _verify(served, bundle_from(frame, signal_date=D, minute_sessions=0))
    assert res.signal_bar_unverified and not res.recent_ok
    assert res.raw.loc[pd.Timestamp(D), "Close"] == 71_100
    # a late-close D (15:40-16:00 trades away from the close) is unverified as well
    late = dataclasses.replace(bundle_from(frame, signal_date=D),
                               minute_bars=tuple(minute_bars_from(frame, [D], late_close=[D])))
    res = _verify(frame, late)
    assert res.signal_bar_unverified and not res.recent_ok


def test_d_needs_a_list_row_and_a_minute_answer():
    """P-20 / P-26 (design §5.8 row 2, C12): a failed minute request and a first page without D
    keep the verified path for the past rows but block D."""
    frame = kr_breakout_frame()
    failed = _verify(frame, bundle_from(frame, signal_date=D, minute=False))
    assert failed.path == kr_bars.BARS_PATH_VERIFIED and failed.signal_bar_unverified
    assert not failed.recent_ok and not failed.window_unverified
    wrong = edit_frame(frame, date(2026, 9, 10), Close=71_000)
    res = _verify(wrong, bundle_from(frame, signal_date=D, minute=False))
    assert res.raw.loc["2026-09-10", "Close"] == 71_200  # past rows still corrected
    no_d = _verify(frame, bundle_from(frame, signal_date=D, list_drop=[D]))
    assert no_d.path == kr_bars.BARS_PATH_VERIFIED and no_d.base_price is None
    assert no_d.signal_bar_unverified and not no_d.recent_ok


def test_future_rows_never_change_a_realtime_verify():
    """P-22: verify cuts the bundle itself; the subprocess harness serves rows after D."""
    frame = kr_breakout_frame(with_future=True)
    plain = _verify(frame, bundle_from(frame, signal_date=D))
    future = _verify(frame, bundle_from(frame, signal_date=D, keep_future=True))
    assert future.path == plain.path == kr_bars.BARS_PATH_VERIFIED and future.recent_ok
    pd.testing.assert_frame_equal(future.raw, plain.raw)
    pd.testing.assert_frame_equal(future.adj, plain.adj)
    assert future.summary() == plain.summary() and future.store_payload == plain.store_payload


def test_list_that_stops_early_leaves_older_rows_uncovered():
    """P-25: Yahoo sessions older than the oldest list row keep their Yahoo values and are
    recorded once (UNCOVERED); a chart step among them cannot be confirmed (fallback). A list
    that does not reach ``since`` (``list_complete=False``) is the fallback (design §5.8)."""
    frame = kr_breakout_frame()
    served = edit_frame(frame, date(2025, 12, 1), Close=53_250)  # true 53,300; nobody can tell
    b = bundle_from(frame, signal_date=D, list_from=date(2026, 1, 2))
    res = _verify(served, b)
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok
    assert [(a.session, a.kind, a.verified) for a in res.audit] == \
        [(date(2026, 1, 1), "UNCOVERED", False)]
    assert res.raw.loc["2025-12-01", "Close"] == 53_250  # kept from Yahoo
    pd.testing.assert_frame_equal(res.raw.loc["2026-01-02":], frame.loc["2026-01-02":])
    split = date(2025, 12, 1)
    raw = split_frame(frame, split, ratio=2)
    b = bundle_from(raw, signal_date=D, list_from=date(2026, 1, 2), events={split: 0.5})
    res = _verify(raw, b)
    assert (res.path, res.detail) == (kr_bars.BARS_PATH_FALLBACK, "event_unconfirmed")
    incomplete = _verify(served, bundle_from(frame, signal_date=D, list_from=date(2026, 1, 2),
                                             list_complete=False))
    assert (incomplete.path, incomplete.detail, incomplete.raw) == \
        (kr_bars.BARS_PATH_FALLBACK, "list_incomplete", None)
    assert incomplete.adj is None and incomplete.store_payload is None
    assert incomplete.audit == ()


def test_stored_bar_mismatch_is_unverified():
    """A stored regular bar is used only when it passes the exact conditions (design §5.3);
    otherwise it is dropped, recorded, the session falls to range, and it is not re-saved."""
    frame, day = kr_breakout_frame(), date(2026, 9, 15)
    good = bundle_from(frame, signal_date=D, minute_sessions=1,
                       stored=_store(regular_bars=[_stored_bar(day, 71_200, 72_300, 70_100,
                                                               71_200)]))
    ref = kr_bars.reference_bars(good, signal_date=D, realtime=True)[day]
    assert (ref.source, ref.close_source) == ("stored", "stored")
    assert {"Open", "High", "Low", "Close"} <= ref.exact
    kept = _verify(frame, good)
    assert kept.recent_ok and kept.audit == ()
    assert {b["session"] for b in kept.store_payload["regular_bars"]} == \
        {"2026-09-15", "2026-09-17"}

    bad = bundle_from(frame, signal_date=D, minute_sessions=1,
                      stored=_store(regular_bars=[_stored_bar(day, 71_200, 72_300, 70_100,
                                                              71_300)]))
    ref = kr_bars.reference_bars(bad, signal_date=D, realtime=True)[day]
    assert ref.source != "stored" and "High" not in ref.exact and ref.close == 71_200
    assert ref.high_bounds == (71_200, 72_300) and ref.low_bounds == (70_100, 71_200)
    res = _verify(frame, bad)
    assert _cells(res, "session", "column", "kind", "source", "verified") == \
        [(day, "Close", "STORED_MISMATCH", "stored", True)]
    assert {b["session"] for b in res.store_payload["regular_bars"]} == {"2026-09-17"}
    # the session is a range row now; Yahoo's in-bounds cells pass (U6), so nothing blocks
    assert res.recent_ok and res.raw.loc["2026-09-15", "High"] == 72_300


def test_stored_list_row_mismatch_marks_the_session_unverifiable():
    """Design §5.9 (P-24): a stored list row whose prices differ from the fetched row makes the
    session unverifiable; a volume-only difference takes the new value and only records it."""
    frame, day = kr_breakout_frame(), date(2026, 9, 10)
    price = _store(list_rows=[_stored_row(day, 71_200, 71_200, 72_300, 70_100, 71_300,
                                          580_000)])
    res = _verify(frame, bundle_from(frame, signal_date=D, stored=price))
    assert res.window_unverified and not res.recent_ok
    assert _cells(res, "session", "column", "kind", "verified") == \
        [(day, "Close", "STORED_MISMATCH", False)]
    assert "2026-09-10" in res.summary()["unverified"]
    volume = _store(list_rows=[_stored_row(day, 71_200, 71_200, 72_300, 70_100, 71_200, 1)])
    res = _verify(frame, bundle_from(frame, signal_date=D, stored=volume))
    assert res.recent_ok and not res.window_unverified
    assert res.raw.loc["2026-09-10", "Volume"] == 580_000
    assert _cells(res, "session", "column", "kind", "verified") == \
        [(day, "Volume", "STORED_MISMATCH", True)]


def test_stored_list_rows_cover_sessions_the_pages_skip():
    """P-24: on a warm cache the fetched pages hold about 100 sessions; the stored rows are the
    reference for the older ones and go back into the payload."""
    frame = kr_breakout_frame()
    rows = list_rows_from(frame)
    stored = _store(list_rows=_stored_rows(r for r in rows if r.session < date(2026, 8, 3)))
    served = edit_frame(frame, date(2026, 7, 23), Close=70_050)
    res = _verify(served, bundle_from(frame, signal_date=D, list_from=date(2026, 8, 3),
                                      stored=stored))
    assert res.recent_ok and res.raw.loc["2026-07-23", "Close"] == 70_100
    assert _cells(res, "session", "column", "kind") == [(date(2026, 7, 23), "Close", "OFF_TICK")]
    assert len(res.store_payload["list_rows"]) == len(frame) - 1


def test_post_extension_eve_close_is_derived_and_adj_close_follows():
    """§5.14 #10-#11: after 2026-09-14 the eve of a chart-stable event closes at basePrice(e) / f
    (never basePrice(e) itself); a Yahoo close that differs is replaced and Adj Close follows."""
    sd, e, eve = date(2026, 9, 25), date(2026, 9, 16), date(2026, 9, 15)
    as_of = datetime(2026, 9, 25, 23, 0, tzinfo=KST)
    raw = split_frame(kr_breakout_frame(with_future=True), e, ratio=2)
    served = edit_frame(raw, eve, Close=71_100)
    res = kr_bars.verify(sessions.confirmed_frame(served, "KR", as_of),
                         bundle_from(raw, signal_date=sd, events={e: 0.5}), signal_date=sd,
                         as_of=as_of, realtime=True)
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok
    assert [(x.session, x.method) for x in res.events] == [(e, "chart_stable")]
    t_eve = pd.Timestamp(eve)
    assert (res.raw.loc[t_eve, "Close"], res.raw.loc[t_eve, "Adj Close"]) == (71_200, 71_200)
    assert _cells(res, "session", "column", "kind", "source") == \
        [(eve, "Close", "ON_TICK_MISMATCH", "derived")]
    assert res.adj.loc[t_eve, "Close"] == 35_600  # = basePrice(e): the adj frame is continuous


def test_minute_volume_never_used():
    """§5.14 #11: minute volumes are regular-session only; the list volume is the day's."""
    frame = kr_breakout_frame()
    b = bundle_from(frame, signal_date=D)
    tiny = dataclasses.replace(b, minute_bars=tuple(dataclasses.replace(m, volume=1)
                                                    for m in b.minute_bars))
    res = _verify(frame, tiny)
    pd.testing.assert_frame_equal(res.raw, frame)
    assert res.audit == ()


def test_fallback_result_shapes(monkeypatch):
    frame = kr_breakout_frame()
    res = kr_bars.verify(frame, None, signal_date=D, as_of=GOLDEN_NOW,
                         realtime=True, unavailable_detail="ConnectionError")
    assert (res.path, res.detail, res.raw, res.adj) == \
        (kr_bars.BARS_PATH_FALLBACK, "ConnectionError", None, None)
    assert res.store_payload is None and res.audit == () and res.events == ()
    assert not res.has_adjusted_rows
    summary = json.loads(json.dumps(res.summary(), allow_nan=False))
    assert (summary["path"], summary["detail"]) == (kr_bars.BARS_PATH_FALLBACK, "ConnectionError")
    plain = kr_bars.verify(frame, None, signal_date=D, as_of=GOLDEN_NOW, realtime=True)
    assert plain.detail == "list_unavailable"
    # no chart and no stored events: nothing proves the history event-free
    no_chart = _verify(frame, bundle_from(frame, signal_date=D, chart=False))
    assert (no_chart.path, no_chart.detail) == (kr_bars.BARS_PATH_FALLBACK, "chart_unavailable")

    def boom(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(kr_bars, "reference_bars", boom)  # P-9
    res = _verify(frame, bundle_from(frame, signal_date=D))
    assert (res.path, res.detail, res.raw) == \
        (kr_bars.BARS_PATH_FALLBACK, "kr_bars_error RuntimeError", None)


def test_reconcile_never_raises_on_degenerate_frames():
    true = kr_breakout_frame()
    bundle = bundle_from(true, signal_date=D)
    for frame in (true.iloc[:1], true.iloc[:0]):  # no D row: a fallback, never an exception
        res = kr_bars.verify(frame, bundle, signal_date=D, as_of=GOLDEN_NOW, realtime=True)
        assert isinstance(res, kr_bars.KrBarsResult)
        assert (res.path, res.detail, res.raw) == \
            (kr_bars.BARS_PATH_FALLBACK, "no_confirmed_bars", None)
        assert res.raw is None or not res.raw.isna().any().any()
        json.dumps(res.summary(), allow_nan=False)
    # a halted session (Yahoo: O/H/L/V 0, C the previous close; list: the halted row)
    halted_day = date(2026, 8, 20)
    served = edit_frame(true, halted_day, Open=0, High=0, Low=0, Volume=0)
    res = _verify(served, bundle_from(true, signal_date=D, halted=[halted_day]))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok  # 08-20 is outside the window
    assert tuple(res.raw.loc[pd.Timestamp(halted_day), [*PRICES, "Volume"]]) == \
        (71_200, 71_200, 71_200, 71_200, 0)
    assert {(a.column, a.kind) for a in res.audit if a.session == halted_day} == \
        {("Open", "OFF_TICK"), ("High", "OFF_TICK"), ("Low", "OFF_TICK")}
    # a Yahoo-missing session after 2026-09-14 outside the minute window: bounds only
    late = date(2026, 9, 14)
    res = _verify(true.drop(pd.Timestamp(late)), bundle_from(true, signal_date=D,
                                                             minute_sessions=3))
    assert not res.raw.isna().any().any()
    assert tuple(res.raw.loc[pd.Timestamp(late), [*PRICES, "Volume"]]) == \
        (71_200, 72_300, 70_100, 71_200, 580_000)
    assert {(a.column, a.kind, a.verified) for a in res.audit if a.session == late} == {
        ("Open", "MISSING_SESSION", True), ("High", "MISSING_SESSION", False),
        ("Low", "MISSING_SESSION", False), ("Close", "MISSING_SESSION", True),
        ("Volume", "MISSING_SESSION", True)}
    assert res.window_unverified and not res.recent_ok


def test_history_adjusted_only_for_confirmed_events():
    split = date(2026, 8, 5)
    raw = split_frame(kr_breakout_frame(), split, ratio=5)  # Yahoo serves the raw prices
    res = _verify(raw, bundle_from(raw, signal_date=D, events={split: 0.2}))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok and res.has_adjusted_rows
    assert [(e.session, e.method) for e in res.events] == [(split, "exact")]
    assert res.audit == () and res.base_price == 14_240
    pd.testing.assert_frame_equal(res.raw, raw)
    pre, on = pd.Timestamp(date(2026, 8, 4)), pd.Timestamp(split)
    assert res.adj.loc[pre, "Close"] == pytest.approx(70_900 * 0.2)
    assert res.adj.loc[pre, "Volume"] == pytest.approx(580_000 / 0.2)
    pd.testing.assert_frame_equal(res.adj.loc[on:], raw.loc[on:])
    plain = kr_breakout_frame()
    assert not _verify(plain, bundle_from(plain, signal_date=D)).has_adjusted_rows
    unconfirmed = _verify(raw, bundle_from(raw, signal_date=D, events={split: 0.2},
                                           chart_events={split: 0.25}))
    assert (unconfirmed.path, unconfirmed.detail, unconfirmed.has_adjusted_rows) == \
        (kr_bars.BARS_PATH_FALLBACK, "event_unconfirmed", False)


def test_minute_window_and_verify_with_call_shape():
    full = kr_breakout_frame(with_future=True)  # verify_with confirms the frame itself
    frame = sessions.confirmed_frame(full, "KR", GOLDEN_NOW)
    assert kr_bars.minute_window(frame, realtime=True) == (date(2026, 9, 9), D)
    assert kr_bars.minute_window(frame, realtime=False) == (None, None)
    assert kr_bars.minute_window(frame.iloc[:0], realtime=True) == (None, None)
    calls = []

    def kr_daily(ticker, **kwargs):
        calls.append((ticker, kwargs))
        return bundle_from(full, signal_date=D)

    fetchers = SimpleNamespace(kr_daily=kr_daily)
    res = kr_bars.verify_with(fetchers, "005930.KS", full, as_of=GOLDEN_NOW, market="KR",
                              realtime=True, use_store=True)
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok
    assert res.raw.index[-1] == pd.Timestamp(D)
    assert calls == [("005930.KS", {"since": date(2025, 7, 25), "minute_start": date(2026, 9, 9),
                                    "minute_end": D, "use_store": True})]
    calls.clear()
    kr_bars.verify_with(fetchers, "005930.KS", full, as_of=GOLDEN_NOW, market="KR",
                        realtime=False, use_store=False)
    assert calls == [("005930.KS", {"since": date(2025, 7, 25), "minute_start": None,
                                    "minute_end": None, "use_store": False})]
    calls.clear()
    empty = kr_bars.verify_with(fetchers, "005930.KS", full.iloc[:0], as_of=GOLDEN_NOW,
                                market="KR", realtime=True, use_store=True)
    assert (empty.path, empty.detail, calls) == (kr_bars.BARS_PATH_FALLBACK,
                                                 "no_confirmed_bars", [])

    def down(ticker, **kwargs):
        raise ConnectionError("naver down")

    res = kr_bars.verify_with(SimpleNamespace(kr_daily=down), "005930.KS", full,
                              as_of=GOLDEN_NOW, market="KR", realtime=True, use_store=True)
    assert (res.path, res.detail, res.raw) == (kr_bars.BARS_PATH_FALLBACK, "ConnectionError", None)


def test_verification_reads_the_last_frame_lookback_days(monkeypatch):
    """Final review F2: ``verify_with`` cuts the confirmed frame to the rows within
    ``FRAME_LOOKBACK_DAYS`` of ``as_of`` (what a fresh ``load_swing_bars`` download holds), so a
    same-day bar cache with an earlier start never moves ``since`` past the list's page cap;
    ``since``, the minute range, ``raw`` and ``adj`` all come from the cut frame."""
    assert kr_bars.FRAME_LOOKBACK_DAYS == swing_bars.DEFAULT_LOOKBACK_DAYS == 800
    monkeypatch.setattr(kr_bars, "FRAME_LOOKBACK_DAYS", 200)  # read at call time
    full = kr_breakout_frame(with_future=True)
    start = sessions.kst_date(GOLDEN_NOW) - timedelta(days=200)
    first = next(ts.date() for ts in full.index if ts.date() >= start)
    calls = []

    def kr_daily(ticker, **kwargs):
        calls.append(kwargs)
        return bundle_from(full, signal_date=D)

    res = kr_bars.verify_with(SimpleNamespace(kr_daily=kr_daily), "005930.KS", full,
                              as_of=GOLDEN_NOW, market="KR", realtime=True, use_store=True)
    assert [c["since"] for c in calls] == [first]
    assert (calls[0]["minute_start"], calls[0]["minute_end"]) == (date(2026, 9, 9), D)
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok
    assert res.raw.index[0] == res.adj.index[0] == pd.Timestamp(first)
    assert res.raw.index[-1] == pd.Timestamp(D)
    # a frame with no row that recent is kept as it is (never empty, never raises)
    old = full.loc[: pd.Timestamp(start) - pd.Timedelta(days=1)]
    assert kr_bars.lookback_frame(old, as_of=GOLDEN_NOW) is old


def test_realtime_signal_bar_outside_its_list_range_keeps_yahoo():
    """Final review F5: a stray minute print above D's list high (the list holds every print of
    the day) never becomes D's exact high: D is unconfirmed and keeps Yahoo's values."""
    true = kr_breakout_frame()
    stray = edit_frame(true, D, High=72_800)  # the minute feed's D high; Yahoo and the list 72,300
    b = bundle_from(stray, signal_date=D)
    rows = tuple(dataclasses.replace(r, high=72_300) if r.session == D else r
                 for r in b.list_rows)
    res = _verify(true, dataclasses.replace(b, list_rows=rows))
    assert res.path == kr_bars.BARS_PATH_VERIFIED
    assert res.signal_bar_unverified and not res.recent_ok
    assert tuple(res.raw.loc[pd.Timestamp(D), list(PRICES)]) == \
        tuple(true.loc[pd.Timestamp(D), list(PRICES)])
    assert all(a.session != D for a in res.audit)
    # the list's own high (72,300) above the minute high: the bar is inside, D is confirmed
    res = _verify(true, bundle_from(true, signal_date=D))
    assert not res.signal_bar_unverified and res.recent_ok


def test_detail_and_path_tokens():
    assert (kr_signals.CROSSCHECK_BARS_UNVERIFIED, kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED) == \
        ("BARS_UNVERIFIED", "SIGNAL_BAR_UNVERIFIED")
    assert (kr_bars.BARS_PATH_VERIFIED, kr_bars.BARS_PATH_FALLBACK) == \
        ("NAVER_VERIFIED", "NAVER_FALLBACK")
    assert time(20, 30) == kr_bars.D_VOLUME_FROM_LIST_AFTER
    vocabulary = {*C.REASON_CODES, *C.WARNING_CODES, *C.SOURCE_KEYS}
    tokens = {kr_signals.CROSSCHECK_BARS_UNVERIFIED, kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED,
              kr_bars.BARS_PATH_VERIFIED, kr_bars.BARS_PATH_FALLBACK, "UNCOVERED",
              "list_incomplete", settle.NAVER_DOWN_DETAIL, "minute_unavailable"}
    assert not tokens & vocabulary
    # P-30: the minute window mirrors the feed fact; P-1: the tolerance is a backtest constant
    assert kr_bars.MINUTE_WINDOW_SESSIONS == swing_naver.MINUTE_RETENTION_SESSIONS == 7
    assert rules.backtest_constants()["KR_BARS_SCALED_RATIO_TOL"] == \
        rules.KR_BARS_SCALED_RATIO_TOL == 0.0005
    # P-29: a result holds DataFrames, so it compares by identity and hashes
    res = _verify(kr_breakout_frame(), bundle_from(kr_breakout_frame(), signal_date=D))
    assert res != dataclasses.replace(res) and len({res}) == 1


# --- carry-forward (pre-flight and P4B2-03 / P4B2-04 rulings) -----------------------------------

def test_d_volume_comes_from_the_list_after_20_30():
    """P-15 (design Appendix C item 1): from 20:30 KST the D list row's volume is final and
    replaces Yahoo's provisional V(D); before that, Yahoo's V(D) stays with no entry (P-28)."""
    frame = kr_breakout_frame()
    yahoo_v = float(frame.loc[pd.Timestamp(D), "Volume"]) + 1_000
    served = edit_frame(frame, D, Volume=yahoo_v)
    bundle = bundle_from(frame, signal_date=D)
    for as_of in (GOLDEN_NOW, datetime(2026, 9, 17, 20, 30, tzinfo=KST)):
        res = _verify(served, bundle, as_of=as_of)
        assert res.raw.loc[pd.Timestamp(D), "Volume"] == 580_000
        assert res.adj.loc[pd.Timestamp(D), "Volume"] == 580_000
        assert _cells(res, "session", "column", "kind", "yahoo", "value", "source", "verified") \
            == [(D, "Volume", "VOLUME", yahoo_v, 580_000, "list", True)]
        assert res.recent_ok
    res = _verify(served, bundle, as_of=datetime(2026, 9, 17, 20, 29, 59, tzinfo=KST))
    assert res.raw.loc[pd.Timestamp(D), "Volume"] == yahoo_v and res.audit == ()
    assert res.recent_ok


def test_non_realtime_step_after_the_signal_session_falls_back():
    """P4B2-03 -> P4B2-05 (1): a non-realtime cut holds the chart row of D+1, whose step neither
    rule can confirm."""
    full = kr_breakout_frame(with_future=True)
    as_of = sessions.historical_as_of(D)
    b = bundle_from(full, signal_date=D, realtime=False, events={date(2026, 9, 18): 0.99})
    res = _verify(full, b, realtime=False, as_of=as_of)
    assert (res.path, res.detail, res.raw) == \
        (kr_bars.BARS_PATH_FALLBACK, "event_unconfirmed", None)


def test_halted_d_is_verified_and_an_unverifiable_d_keeps_its_yahoo_values():
    """P4B2-03 -> P4B2-05 (2): a halted D whose list row passes its self-check is not
    signal_bar_unverified (rule 4 still fails on V = 0); a D whose list row fails its self-check
    is, and keeps its Yahoo values even with a valid minute bar."""
    # Yahoo's halted bar: O = H = L = C = the previous close (71,200), V 0
    halted = edit_frame(kr_breakout_frame(), D, High=71_200, Low=71_200, Volume=0)
    res = _verify(halted, bundle_from(halted, signal_date=D, halted=[D]))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and not res.signal_bar_unverified
    assert not res.window_unverified and not res.recent_ok and res.audit == ()
    frame = kr_breakout_frame()
    served = edit_frame(frame, D, Close=71_100)
    res = _verify(served, bundle_from(frame, signal_date=D, base_override={D: 10_000}))
    assert res.signal_bar_unverified and not res.recent_ok and res.base_price == 10_000
    assert res.raw.loc[pd.Timestamp(D), "Close"] == 71_100
    assert all(a.session != D for a in res.audit)


def test_a_list_gap_leaves_the_previous_session_unverifiable():
    """P4B2-03 -> P4B2-05 (4): basePrice of the row after a session the list skips is not the
    close of the session before it; that session keeps Yahoo's H/L/C and is unverifiable."""
    true = edit_frame(kr_breakout_frame(), date(2026, 9, 15), Close=71_300)
    b = bundle_from(true, signal_date=D, minute_sessions=1, list_drop=[date(2026, 9, 15)])
    res = _verify(true, b)
    assert res.raw.loc["2026-09-14", "Close"] == 71_200
    assert not [a for a in res.audit if (a.session, a.column) == (date(2026, 9, 14), "Close")]
    assert (date(2026, 9, 15), "UNCOVERED", False) in _cells(res, "session", "kind", "verified")
    assert {"2026-09-14", "2026-09-15"} <= set(res.summary()["unverified"])
    assert res.window_unverified and not res.recent_ok


def test_a_stored_bar_that_disagrees_with_the_minute_bar_is_recorded_and_not_saved():
    """P4B2-03 -> P4B2-05 (5): both bars pass the exact conditions but differ; the session is
    unverifiable, one STORED_MISMATCH records the stored and the minute value, and neither bar
    is saved."""
    frame, day = kr_breakout_frame(), date(2026, 9, 15)
    stored = _store(regular_bars=[_stored_bar(day, 71_200, 72_200, 70_100, 71_200)])
    res = _verify(frame, bundle_from(frame, signal_date=D, stored=stored))
    assert _cells(res, "session", "column", "kind", "yahoo", "value", "source", "verified") == \
        [(day, "High", "STORED_MISMATCH", 72_200, 72_300, "stored", False)]
    assert res.window_unverified and not res.recent_ok
    assert "2026-09-15" not in {b["session"] for b in res.store_payload["regular_bars"]}


def test_a_close_less_session_nan_close_is_filled_from_the_open():
    """P4B2-03 -> P4B2-05 (6): without D's list row, D-1 has no close; a Yahoo NaN there is
    filled from the exact list open, unverified, and never raises."""
    frame, eve = kr_breakout_frame(), date(2026, 9, 16)
    served = edit_frame(frame, eve, Close=float("nan"))
    res = _verify(served, bundle_from(frame, signal_date=D, minute_sessions=0, list_drop=[D]))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.signal_bar_unverified
    assert res.raw.loc[pd.Timestamp(eve), "Close"] == 71_200
    assert not res.raw.isna().any().any()
    assert _cells(res, "session", "column", "kind", "verified") == \
        [(eve, "Close", "NAN_FILL", False)]


def test_a_chart_that_misses_rows_of_the_frame_is_a_chart_failure():
    """P4B2-04 -> P4B2-05 (a): a chart without a row for a non-halted list session of the frame
    (its oldest rows across a split, or one interior row) has failed: the stored events stand
    when the list proves them (design §5.8), else ``chart_unavailable``; never a verified adj
    with an event before the chart's first row."""
    split = date(2026, 8, 5)
    raw = split_frame(kr_breakout_frame(), split, ratio=5)
    full = bundle_from(raw, signal_date=D, events={split: 0.2})
    late = dataclasses.replace(full, chart_rows=tuple(c for c in full.chart_rows
                                                      if c.session > split))
    res = _verify(raw, late)
    assert (res.path, res.detail, res.adj) == (kr_bars.BARS_PATH_FALLBACK, "chart_unavailable",
                                               None)
    gap = dataclasses.replace(full, chart_rows=tuple(c for c in full.chart_rows
                                                     if c.session != date(2026, 6, 1)))
    assert _verify(raw, gap).detail == "chart_unavailable"
    event = {"session": "2026-08-05", "factor": "0.200000", "method": "exact"}
    stored = {"v": 1, "list_rows": [], "regular_bars": [], "events": [event],
              "events_through": "2026-09-10"}
    res = _verify(raw, dataclasses.replace(late, stored=stored))
    assert res.path == kr_bars.BARS_PATH_VERIFIED and res.recent_ok and res.has_adjusted_rows
    assert [(e.session, e.factor, e.method) for e in res.events] == \
        [(split, Decimal("0.2"), "stored")]
    assert res.adj.loc[pd.Timestamp(date(2026, 8, 4)), "Close"] == pytest.approx(70_900 * 0.2)
    assert res.store_payload["events"] == [event]
