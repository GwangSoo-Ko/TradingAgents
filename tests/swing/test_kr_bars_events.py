"""P4B2-04: corporate-action factors and the as-of-anchored indicator frame (design §5.2,
§5.6; rulings P-1, P-21)."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from tests.swing._kr_bars_fakes import bundle_from, split_frame
from tests.swing._synthetic import KR_LAST_DATE, kr_breakout_frame
from tradingagents.swing import rules
from tradingagents.swing.quant import kr_bars

REPO_ROOT = Path(__file__).resolve().parents[2]
D = KR_LAST_DATE  # 2026-09-17, the signal session of kr_breakout_frame()
SPLIT = date(2026, 8, 5)  # row 268: O 70,900 C 71,000; eve 08-04 C 70,900; 08-03 C 70,800


def _halt(frame: pd.DataFrame, day: date) -> pd.DataFrame:
    """A halted session: O=H=L=C=Adj = the previous close, Volume 0 (the frame side; the list
    side comes from ``bundle_from(..., halted=[day])`` with open == high == low == 0)."""
    out = frame.copy()
    i = out.index.get_loc(pd.Timestamp(day))
    prev = float(out["Close"].iloc[i - 1])
    for col in ("Open", "High", "Low", "Close", "Adj Close"):
        out.iloc[i, out.columns.get_loc(col)] = prev
    out.iloc[i, out.columns.get_loc("Volume")] = 0.0
    return out


def _stored(events, through, regular_bars=()):
    """A loaded store payload (the P4B2-02 schema)."""
    return {"v": 1, "list_rows": [], "regular_bars": list(regular_bars),
            "events": [{"session": s.isoformat(), "factor": f, "method": "exact"}
                       for s, f in events],
            "events_through": None if through is None else through.isoformat()}


def test_events_from_chart_and_confirmation():
    framed = split_frame(kr_breakout_frame(), SPLIT, ratio=5)  # 08-05 becomes a 1:5 split day
    b = bundle_from(framed, signal_date=D, events={SPLIT: 0.2})
    assert kr_bars.chart_steps(b) == {SPLIT: Decimal("0.2")}
    no_chart = bundle_from(framed, signal_date=D, events={SPLIT: 0.2}, chart=False)
    assert kr_bars.chart_steps(no_chart) is None
    assert {r.session: r.base_price for r in b.list_rows}[SPLIT] == 14_180  # 70,900 x 0.2
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    eve = ref[date(2026, 8, 4)]
    assert eve.close == 70_900 and eve.independent_close  # the list close, before 2026-09-14
    events, reason = kr_bars.corporate_events(b, ref, signal_date=D)
    assert reason is None and [(e.session, e.method) for e in events] == [(SPLIT, "exact")]
    assert events[0].factor == Decimal("0.2")  # 0.200000 after the 6-decimal rounding


def test_event_after_extended_hours_is_chart_stable():
    # Signal session 09-25 (with_future frame): the 7-session minute window is 09-17..09-25, so
    # the eve 09-15 and the event day 09-16 have left it; five usable rows on each side
    # (09-09..09-15 at 0.5, 09-16..09-22 at 1).
    sd, e, eve = date(2026, 9, 25), date(2026, 9, 16), date(2026, 9, 15)
    framed = split_frame(kr_breakout_frame(with_future=True), e, ratio=2)
    b = bundle_from(framed, signal_date=sd, events={e: 0.5})
    assert min(m.at.date() for m in b.minute_bars) == date(2026, 9, 17)
    steps = kr_bars.chart_steps(b)
    assert steps == {e: Decimal("0.5")}
    ref = kr_bars.reference_bars(b, signal_date=sd, realtime=True, events=steps)
    assert ref[eve].close_source == "derived" and ref[eve].close == 71_200  # 35,600 / 0.5
    events, reason = kr_bars.corporate_events(b, ref, signal_date=sd)
    assert reason is None
    assert [(x.session, x.factor, x.method) for x in events] == \
        [(e, Decimal("0.5"), "chart_stable")]
    # The same event seen from D = 09-17 with only D's minute bars: two rows after the event
    # (09-16, 09-17) are fewer than KR_BARS_CHART_STABLE_ROWS, so it is unconfirmed, never
    # guessed.
    short = split_frame(kr_breakout_frame(), e, ratio=2)
    b2 = bundle_from(short, signal_date=D, events={e: 0.5}, minute_sessions=1)
    ref2 = kr_bars.reference_bars(b2, signal_date=D, realtime=True,
                                  events=kr_bars.chart_steps(b2))
    assert kr_bars.corporate_events(b2, ref2, signal_date=D)[1] == "event_unconfirmed"


def test_stored_eve_bar_confirms_a_post_extension_event_or_contradicts_it():
    """P-21: after 2026-09-14 an eve's close is independent only from a stored or minute bar. On
    a tentative event day that bar is checked by its open alone (its close is what rule 1
    tests), so a chart that contradicts basePrice is caught and the stored bar is kept."""
    e, eve = date(2026, 9, 16), date(2026, 9, 15)
    framed = split_frame(kr_breakout_frame(), e, ratio=2)
    bar = {"session": "2026-09-15", "open": 71_200, "high": 72_300, "low": 70_100,
           "close": 71_200, "fetched_at": "2026-09-15T21:30:00+09:00", "factor": "1"}
    stored = _stored((), None, regular_bars=[bar])
    good = bundle_from(framed, signal_date=D, events={e: 0.5}, minute_sessions=1, stored=stored)
    steps = kr_bars.chart_steps(good)
    assert steps == {e: Decimal("0.5")}
    ref = kr_bars.reference_bars(good, signal_date=D, realtime=True, events=steps)
    assert (ref[eve].source, ref[eve].close_source, ref[eve].close) == ("stored", "stored",
                                                                          71_200)
    events, reason = kr_bars.corporate_events(good, ref, signal_date=D)
    assert reason is None and [(x.session, x.method) for x in events] == [(e, "exact")]
    # the chart says 0.4 while basePrice(e) = 35,600 says 0.5: rule 1 refuses the factor, and
    # the stored eve bar stays the eve's reference (never dropped as a mismatch)
    bad = bundle_from(framed, signal_date=D, events={e: 0.5}, chart_events={e: 0.4},
                      minute_sessions=1, stored=stored)
    steps = kr_bars.chart_steps(bad)
    assert steps == {e: Decimal("0.4")}
    ref = kr_bars.reference_bars(bad, signal_date=D, realtime=True, events=steps)
    assert (ref[eve].source, ref[eve].close) == ("stored", 71_200)
    assert kr_bars.corporate_events(bad, ref, signal_date=D)[1] == "event_unconfirmed"


def test_unconfirmed_event_falls_back():
    framed = split_frame(kr_breakout_frame(), SPLIT, ratio=5)
    b = bundle_from(framed, signal_date=D, events={SPLIT: 0.2},
                    chart_events={SPLIT: 0.25})  # chart contradicts basePrice
    assert kr_bars.chart_steps(b) == {SPLIT: Decimal("0.25")}
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    # |basePrice 14,180 - 70,900 x 0.25 = 17,725| = 3,545 > one tick (10)
    assert kr_bars.corporate_events(b, ref, signal_date=D)[1] == "event_unconfirmed"


def test_adj_anchored_at_signal_session():
    events = (kr_bars.CorpEvent(SPLIT, Decimal("0.2"), "exact"),)
    pre = date(2026, 8, 4)
    assert kr_bars.cumulative_factor(events, pre, anchor=D) == Decimal("0.2")
    assert kr_bars.cumulative_factor(events, pre, anchor=pre) == 1
    assert kr_bars.cumulative_factor(events, SPLIT, anchor=D) == 1
    raw = split_frame(kr_breakout_frame(), SPLIT, ratio=5)
    ones = pd.Series(1.0, index=raw.index)
    adj = kr_bars.adjust_frame(raw, events, anchor=D, dividend_ratio=ones)
    assert adj.index.equals(raw.index) and adj.index.name == "Date"
    assert list(adj.columns) == list(raw.columns) and (adj.dtypes == "float64").all()
    t_split, t_pre = pd.Timestamp(SPLIT), pd.Timestamp(pre)
    assert adj.loc[t_split, "Close"] == raw.loc[t_split, "Close"] == 14_200
    assert adj.loc[t_pre, "Close"] == pytest.approx(70_900 * 0.2)
    assert adj.loc[t_pre, "Volume"] == pytest.approx(580_000 / 0.2)
    assert adj.loc[t_pre, "Adj Close"] == pytest.approx(adj.loc[t_pre, "Close"])
    assert not adj.isna().any().any()
    # anchored before the event: nothing is adjusted (a cell before a later event keeps units)
    pd.testing.assert_frame_equal(
        kr_bars.adjust_frame(raw, events, anchor=pre, dividend_ratio=ones), raw)
    # dividend ratio: a NaN takes the previous row's ratio, a leading NaN is 1
    ratio = ones.copy()
    ratio.iloc[0] = float("nan")
    ratio[pd.Timestamp(date(2026, 8, 3))] = 0.99
    ratio[t_pre] = float("nan")
    div = kr_bars.adjust_frame(raw, events, anchor=D, dividend_ratio=ratio)
    assert div["Adj Close"].iloc[0] == div["Close"].iloc[0]
    assert div.loc[t_pre, "Adj Close"] == pytest.approx(div.loc[t_pre, "Close"] * 0.99)
    assert div.loc[t_split, "Adj Close"] == div.loc[t_split, "Close"]


def test_halt_across_the_event_day_bridges_the_factor():
    eve = date(2026, 8, 4)  # halted: list O=H=L=0, V=0, C = basePrice = 08-03 close 70,800
    framed = _halt(split_frame(kr_breakout_frame(), SPLIT, ratio=5), eve)
    b = bundle_from(framed, signal_date=D, events={SPLIT: 0.2}, halted=[eve])
    rows = {r.session: r for r in b.list_rows}
    assert (rows[eve].open, rows[eve].volume, rows[eve].close) == (0, 0, 70_800)
    assert rows[SPLIT].base_price == 14_160  # 70,800 x 0.2
    # no ratio on the halted row (list open 0): the step lands on 08-05, not on 08-04
    assert kr_bars.chart_steps(b) == {SPLIT: Decimal("0.2")}
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    assert ref[eve].halted and ref[eve].close == 70_800
    events, reason = kr_bars.corporate_events(b, ref, signal_date=D)
    assert reason is None
    assert [(x.session, x.factor, x.method) for x in events] == \
        [(SPLIT, Decimal("0.2"), "exact")]
    # a re-listing shape (design §5.6, C4): adj close(e-1) meets basePrice(e)
    adj = kr_bars.adjust_frame(framed, events, anchor=D,
                               dividend_ratio=pd.Series(1.0, index=framed.index))
    assert adj.loc[pd.Timestamp(eve), "Close"] == pytest.approx(14_160)


def test_split_and_rights_issue_in_one_frame():
    rights = date(2026, 8, 20)  # basePrice 13,940 = nearest valid price to 14,240 x 0.97903
    framed = split_frame(kr_breakout_frame(), SPLIT, ratio=5)
    b = bundle_from(framed, signal_date=D, events={SPLIT: 0.2, rights: 0.97903})
    rows = {r.session: r for r in b.list_rows}
    assert (rows[SPLIT].base_price, rows[rights].base_price) == (14_180, 13_940)
    assert kr_bars.chart_steps(b) == {SPLIT: Decimal("0.2"), rights: Decimal("0.97903")}
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=True)
    events, reason = kr_bars.corporate_events(b, ref, signal_date=D)
    assert reason is None
    assert [(x.session, x.factor, x.method) for x in events] == \
        [(SPLIT, Decimal("0.2"), "exact"), (rights, Decimal("0.97903"), "exact")]
    assert kr_bars.cumulative_factor(events, date(2026, 8, 4), anchor=D) == Decimal("0.195806")
    assert kr_bars.cumulative_factor(events, SPLIT, anchor=D) == Decimal("0.97903")
    assert kr_bars.cumulative_factor(events, date(2026, 8, 4), anchor=date(2026, 8, 19)) == \
        Decimal("0.2")
    adj = kr_bars.adjust_frame(framed, events, anchor=D,
                               dividend_ratio=pd.Series(1.0, index=framed.index))
    # neither unit leaks: adj close(e-1) meets basePrice(e) at D's basis within one tick
    for e in (SPLIT, rights):
        prev = framed.index[framed.index.get_loc(pd.Timestamp(e)) - 1]
        at_d = rows[e].base_price * float(kr_bars.cumulative_factor(events, e, anchor=D))
        assert abs(adj.loc[prev, "Close"] - at_d) <= 10
    assert adj.loc[pd.Timestamp(date(2026, 8, 4)), "Close"] == pytest.approx(70_900 * 0.195806)
    assert adj.loc[pd.Timestamp(D), "Close"] == framed.loc[pd.Timestamp(D), "Close"] == 14_240


def test_chart_failure_uses_stored_events_only_when_proven():
    framed = split_frame(kr_breakout_frame(), SPLIT, ratio=5)
    stored = _stored([(SPLIT, "0.200000")], date(2026, 9, 10))
    ok = bundle_from(framed, signal_date=D, events={SPLIT: 0.2}, chart=False, stored=stored)
    ref = kr_bars.reference_bars(ok, signal_date=D, realtime=True)
    # 09-11..09-17: each basePrice equals an independent exact close (list before 09-14,
    # minute bars 09-14..09-16)
    assert kr_bars.corporate_events(ok, ref, signal_date=D) == \
        ((kr_bars.CorpEvent(SPLIT, Decimal("0.2"), "stored"),), None)
    for st in (None, _stored([(SPLIT, "0.200000")], date(2026, 8, 4))):  # none / not through
        bb = bundle_from(framed, signal_date=D, events={SPLIT: 0.2}, chart=False, stored=st)
        rr = kr_bars.reference_bars(bb, signal_date=D, realtime=True)
        assert kr_bars.corporate_events(bb, rr, signal_date=D)[1] == "chart_unavailable"
    # an unknown 1:2 split on 09-15, after events_through, whose eve 09-14 has no minute or
    # stored bar: R.C(09-14) would be basePrice(09-15) itself, which proves nothing
    late = date(2026, 9, 15)
    bb = bundle_from(split_frame(framed, late, ratio=2), signal_date=D,
                     events={SPLIT: 0.2, late: 0.5}, chart=False, stored=stored,
                     minute_sessions=1)
    rr = kr_bars.reference_bars(bb, signal_date=D, realtime=True)
    assert kr_bars.corporate_events(bb, rr, signal_date=D)[1] == "chart_unavailable"


def test_chart_stable_rows_is_a_backtest_constant(tmp_path):
    """P-1: the number lives in rules.py (outside SwingRules) and kr_bars reads it there."""
    constants = rules.backtest_constants()
    assert constants["KR_BARS_CHART_STABLE_ROWS"] == rules.KR_BARS_CHART_STABLE_ROWS == 5
    assert list(constants) == sorted(constants)
    assert "kr_bars_chart_stable_rows" not in rules.rules_as_dict()
    assert (rules.rules_hash(), len(rules.rules_as_dict())) == ("0dca08ac3a8a", 104)
    # no import cycle: either module imports first in a fresh process
    for first in ("tradingagents.swing.quant.kr_bars", "tradingagents.swing.rules"):
        code = ("import sys, importlib; sys.path.insert(0, sys.argv[1]); "
                f"importlib.import_module({first!r}); "
                "from tradingagents.swing import rules; "
                "from tradingagents.swing.quant import kr_bars; "
                "assert rules.backtest_constants()['KR_BARS_CHART_STABLE_ROWS'] == 5")
        proc = subprocess.run([sys.executable, "-c", code, str(REPO_ROOT)], cwd=str(tmp_path),
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                              capture_output=True, timeout=120, check=False)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-4000:]


def test_steps_after_the_signal_session_are_unconfirmed(monkeypatch):
    """Carry-forward (P4B2-03 -> P4B2-04): the non-realtime cut keeps the chart row of the first
    list session after D, so a step on D+1 shows up; neither rule can confirm it, so it is
    ``event_unconfirmed``, never dropped. Rule 2 counts only usable sessions <= D, and a chart
    outage with a list row after D is ``chart_unavailable`` whatever the store holds."""
    nxt = date(2026, 9, 18)
    full = bundle_from(kr_breakout_frame(with_future=True), signal_date=D, realtime=False,
                       events={nxt: 0.99})
    b = kr_bars.cut_bundle(full, signal_date=D, realtime=False)
    steps = kr_bars.chart_steps(b)
    assert steps == {nxt: Decimal("0.99")}
    ref = kr_bars.reference_bars(b, signal_date=D, realtime=False, events=steps)
    assert kr_bars.corporate_events(b, ref, signal_date=D) == ((), "event_unconfirmed")
    # rule 2 with N = 3 around a 1:2 split on 09-16: 09-16 and 09-17 are the only usable rows
    # <= D after it (the non-realtime cut also holds 09-18), in either mode
    monkeypatch.setattr(rules, "KR_BARS_CHART_STABLE_ROWS", 3)
    e = date(2026, 9, 16)
    framed = split_frame(kr_breakout_frame(with_future=True), e, ratio=2)
    for realtime in (True, False):
        bb = kr_bars.cut_bundle(
            bundle_from(framed, signal_date=D, realtime=realtime, events={e: 0.5},
                        minute_sessions=1),
            signal_date=D, realtime=realtime)
        assert kr_bars.chart_steps(bb) == {e: Decimal("0.5")}
        rr = kr_bars.reference_bars(bb, signal_date=D, realtime=realtime,
                                    events=kr_bars.chart_steps(bb))
        assert rr[date(2026, 9, 15)].close_source == "derived"
        assert kr_bars.corporate_events(bb, rr, signal_date=D)[1] == "event_unconfirmed"
    # a chart outage whose store would prove itself (no event, events_through D) still cannot
    # vouch for the list row after D
    no_chart = kr_bars.cut_bundle(
        bundle_from(kr_breakout_frame(with_future=True), signal_date=D, realtime=False,
                    chart=False, stored=_stored((), D)),
        signal_date=D, realtime=False)
    assert any(r.session > D for r in no_chart.list_rows)
    rr = kr_bars.reference_bars(no_chart, signal_date=D, realtime=False)
    assert kr_bars.corporate_events(no_chart, rr, signal_date=D) == ((), "chart_unavailable")
    realtime_no_chart = bundle_from(kr_breakout_frame(), signal_date=D, chart=False,
                                    stored=_stored((), D))
    rr = kr_bars.reference_bars(realtime_no_chart, signal_date=D, realtime=True)
    assert kr_bars.corporate_events(realtime_no_chart, rr, signal_date=D) == ((), None)


def _chart_only(bundle, keep):
    """``bundle`` whose chart holds only the rows ``keep(session)`` accepts."""
    return dataclasses.replace(
        bundle, chart_rows=tuple(c for c in bundle.chart_rows if keep(c.session)))


def test_chart_that_does_not_reach_the_signal_session_fails_closed():
    """Fix round 1: a chart that stops before the newest usable list session (an adjusted chart
    lagging the daily list) shows no step for an event it has not reached; that is
    ``chart_unavailable``, never "no corporate action"."""
    e = date(2026, 9, 16)
    framed = split_frame(kr_breakout_frame(), e, ratio=2)
    full = bundle_from(framed, signal_date=D, events={e: 0.5})
    for last in (date(2026, 9, 15), date(2026, 9, 16)):  # the event day and D, or D alone
        lagging = _chart_only(full, lambda s, last=last: s <= last)
        steps = kr_bars.chart_steps(lagging)
        assert steps == ({} if last < e else {e: Decimal("0.5")})
        ref = kr_bars.reference_bars(lagging, signal_date=D, realtime=True, events=steps)
        assert kr_bars.corporate_events(lagging, ref, signal_date=D) == \
            ((), "chart_unavailable")
    # realtime: D is the newest session, so the chart's basis is D's and the last ratio is 1;
    # a chart already at another basis (here 0.5 for every row <= D, no step) is refused too
    ahead = bundle_from(kr_breakout_frame(with_future=True), signal_date=D,
                        chart_events={date(2026, 9, 18): 0.5})
    assert kr_bars.chart_steps(ahead) == {}
    ref = kr_bars.reference_bars(ahead, signal_date=D, realtime=True, events={})
    assert kr_bars.corporate_events(ahead, ref, signal_date=D) == ((), "chart_unavailable")
    # the covering chart of the same event still confirms it
    ref = kr_bars.reference_bars(full, signal_date=D, realtime=True,
                                 events=kr_bars.chart_steps(full))
    assert [(x.session, x.method) for x in kr_bars.corporate_events(full, ref,
                                                                    signal_date=D)[0]] == \
        [(e, "exact")]


def test_chart_that_starts_after_the_list_fails_closed():
    """Fix round 1: a chart whose first row comes after an older split hides the split's step;
    the oldest usable list session on or after ``since`` (default: the whole merged list) must
    have a chart row, else ``chart_unavailable``."""
    framed = split_frame(kr_breakout_frame(), SPLIT, ratio=5)
    full = bundle_from(framed, signal_date=D, events={SPLIT: 0.2})
    late = _chart_only(full, lambda s: s > SPLIT)
    assert kr_bars.chart_steps(late) == {}
    ref = kr_bars.reference_bars(late, signal_date=D, realtime=True, events={})
    first = framed.index[0].date()
    for since in (None, first):
        assert kr_bars.corporate_events(late, ref, signal_date=D, since=since) == \
            ((), "chart_unavailable")
    # a frame that starts after the split needs no factor: the chart covers it from ``since``
    assert kr_bars.corporate_events(late, ref, signal_date=D, since=date(2026, 8, 6)) == \
        ((), None)
    # the production shape: list pages reach before ``since`` (page boundary, stored rows), the
    # chart is asked from ``since``; with ``since`` nothing is missing
    plain = bundle_from(kr_breakout_frame(), signal_date=D)
    since = date(2026, 1, 2)
    asked = _chart_only(plain, lambda s: s >= since)
    ref = kr_bars.reference_bars(asked, signal_date=D, realtime=True, events={})
    assert kr_bars.corporate_events(asked, ref, signal_date=D, since=since) == ((), None)
    assert kr_bars.corporate_events(asked, ref, signal_date=D)[1] == "chart_unavailable"
    # an empty chart answer covers nothing
    empty = dataclasses.replace(plain, chart_rows=())
    assert kr_bars.chart_steps(empty) == {}
    ref = kr_bars.reference_bars(empty, signal_date=D, realtime=True, events={})
    assert kr_bars.corporate_events(empty, ref, signal_date=D, since=since) == \
        ((), "chart_unavailable")
