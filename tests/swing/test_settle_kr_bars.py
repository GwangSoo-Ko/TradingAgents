"""P4B2-09: settle walks the Naver-corrected frame, and a Naver outage decides nothing
(design §5.8, §5.9, §5.10; rulings P-11, P-13)."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime

import pandas as pd
import requests

from tests.swing._eval_samples import (
    KR_PLAN_ID,
    KR_TARGET_GOLDEN,
    US_PLAN_ID,
    kr_shadow_record,
    us_shadow_record,
)
from tests.swing._fakes import (
    KR_INDEX,
    KR_TICKER,
    KST,
    US_INDEX,
    US_TICKER,
    FetchLog,
    bars_from,
    kr_breakout_fetchers,
    us_breakout_fetchers,
)
from tests.swing._kr_bars_fakes import edit_frame, kr_daily_fetcher
from tests.swing._runner_helpers import fixed_clock, payload_of, run, swing_environ
from tests.swing._synthetic import (
    append_rows,
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)
from tests.swing.test_settle import (
    AFTER_EXPIRY,
    BROKEN_ID,
    _counts,
    _fail_once,
    _lines,
    _ops,
    _seed,
    _settle,
)
from tradingagents.swing import contract as C, rules, settle
from tradingagents.swing.quant import builder, kr_signals

SETTLE_CLOCK = "2026-09-25T23:00:00+09:00"
WRONG_DAY = pd.Timestamp("2026-09-21")
WRONG_CLOSE = 71_600.0  # true 74,800; below invalidation_close_below 71,700
FIRST_SESSION = date(2025, 7, 25)  # kr_breakout_frame(with_future=True).index[0]
OUTAGE = f"swing settle: {KR_TICKER} {KR_PLAN_ID}: KrBarsUnavailableError: ConnectionError"
NON_PIT = {"since": FIRST_SESSION, "minute_start": None, "minute_end": None, "use_store": False}


def _raises(exc_type: type[Exception]):
    """A source that always raises ``exc_type`` (a Naver outage, a failing store write)."""

    def source(*args, **kwargs):
        raise exc_type("fake: source down")

    return source


def _true_kr_daily():
    return kr_daily_fetcher(kr_breakout_frame(with_future=True))


def _served() -> pd.DataFrame:
    """The KR breakout bars as a wrong Yahoo feed: the 2026-09-21 Close (and Adj Close) is
    71,600 instead of 74,800; every other cell is true."""
    frame = kr_breakout_frame(with_future=True)
    frame.loc[WRONG_DAY, ["Close", "Adj Close"]] = WRONG_CLOSE
    return frame


def _yahoo(frame: pd.DataFrame):
    return bars_from({KR_TICKER: frame, KR_INDEX: kr_index_frame(with_future=True)})


def _calls(log: FetchLog, name: str) -> list[tuple[tuple, dict]]:
    return [(args, kwargs) for called, args, kwargs in log.calls if called == name]


def _store_recorder():
    written: list[tuple[str, dict]] = []

    def kr_daily_store(ticker, payload):
        written.append((ticker, payload))

    return written, kr_daily_store


def test_settle_scores_on_the_corrected_frame(tmp_path):
    """On Yahoo alone the wrong 09-21 close walks the plan to INVALIDATION_EXIT; with Naver it
    is corrected to basePrice(09-22) = 74,800 and the plan scores the true frame's golden.
    ``settle_all`` without ``persist_kr_bars`` verifies non-PIT (no minute range, no store) and
    never verifies the index."""
    yahoo_only = _ops(tmp_path / "yahoo_only")
    _seed(yahoo_only, kr_shadow_record())
    plain = kr_breakout_fetchers(bars=_yahoo(_served()))
    assert _counts(_settle(yahoo_only, fetchers=plain)) == (1, 0, 0, 0)
    wrong = yahoo_only.outcomes()[KR_PLAN_ID]["result"]
    assert (wrong["exit_class"], wrong["exit_date"], wrong["exit_price"]) == (
        "INVALIDATION_EXIT", "2026-09-22", 74900)
    store = _ops(tmp_path / "verified")
    _seed(store, kr_shadow_record())
    log = FetchLog()
    fx = kr_breakout_fetchers(log, bars=_yahoo(_served()), kr_daily=_true_kr_daily())
    assert _counts(_settle(store, fetchers=fx)) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN
    assert _calls(log, "kr_daily") == [((KR_TICKER,), NON_PIT)]


def test_settle_naver_outage_leaves_plans_pending(tmp_path, capsys):
    """P-11 / design §5.8: a fallback stock frame is a source outage: no outcome, errors + 1,
    the plan stays pending, and the next night with Naver back scores it. The failure is
    memoized like any other, so two plans of one ticker cost one Naver attempt."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    log = FetchLog()
    fx = kr_breakout_fetchers(log, kr_daily=_raises(ConnectionError))
    assert _counts(_settle(store, fetchers=fx)) == (0, 0, 0, 1)  # error, nothing appended
    assert store.outcomes() == {} and len(_lines(store)) == 1
    assert [r["plan"]["plan_id"] for r in store.pending_for_settlement()] == [KR_PLAN_ID]
    assert OUTAGE in capsys.readouterr().err
    assert [n for n in log.names() if n in ("bars", "kr_daily")] == ["bars", "kr_daily"]
    back = kr_breakout_fetchers(kr_daily=_true_kr_daily())
    assert _counts(_settle(store, fetchers=back)) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN

    memo = _ops(tmp_path / "memo")
    second = kr_shadow_record(plan_id=BROKEN_ID)  # same ticker, standard variant
    second["key"] = {**second["key"], "variant": C.VARIANT_STANDARD}
    _seed(memo, kr_shadow_record(), second)
    log = FetchLog()
    fx = kr_breakout_fetchers(log, kr_daily=_raises(ConnectionError))
    assert _counts(_settle(memo, fetchers=fx)) == (0, 0, 0, 2)
    assert log.names().count("kr_daily") == 1


def test_expired_plan_is_not_voided_on_a_naver_outage(tmp_path, capsys):
    """P-11: an expired plan whose ticker fetch fails is voided once the index probe loads
    (``test_unfetchable_plan_is_voided_after_expiry``), but a Naver outage is not that: Yahoo
    answers for the stock and the index, ``kr_daily`` raises, and the plan stays an error with
    no VOID record. ``expiry_result`` returns None before the probe: the index is never asked."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    log = FetchLog()
    fx = kr_breakout_fetchers(log, kr_daily=_raises(ConnectionError))
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=fx)) == (0, 0, 0, 1)
    assert store.outcomes() == {} and len(_lines(store)) == 1  # no VOID record
    assert OUTAGE in capsys.readouterr().err
    assert [args for args, _ in _calls(log, "bars")] == [(KR_TICKER,)]  # no benchmark probe
    back = kr_breakout_fetchers(kr_daily=_true_kr_daily())
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=back)) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN


def test_live_refetch_is_verified_too(tmp_path):
    """F6 refetch: an expired plan whose first ticker fetch failed is scored on the live
    refetch, and that frame goes through the same verification: the live feed's wrong 09-21
    close is corrected (the golden, not INVALIDATION_EXIT). A Naver outage on the refetch keeps
    the plan an error; it is never an expiry VOID."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    calls, true_daily = [], _true_kr_daily()

    def kr_daily(ticker, **kwargs):
        calls.append((ticker, kwargs))
        return true_daily(ticker, **kwargs)

    fx = dataclasses.replace(_fail_once(KR_TICKER), live_bars=_yahoo(_served()),
                             kr_daily=kr_daily)
    assert _counts(_settle(store, as_of=AFTER_EXPIRY, fetchers=fx)) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN
    assert calls == [(KR_TICKER, NON_PIT)]  # the first fetch raised before any verification

    down = _ops(tmp_path / "down")
    _seed(down, kr_shadow_record())
    fx = dataclasses.replace(_fail_once(KR_TICKER), kr_daily=_raises(ConnectionError))
    assert _counts(_settle(down, as_of=AFTER_EXPIRY, fetchers=fx)) == (0, 0, 0, 1)
    assert down.outcomes() == {}  # without the P-11 branch: "expired: ..." VOID


def test_only_operational_settle_persists(tmp_path, capfd, monkeypatch):
    """P-13 (design §5.9): ``settle`` without DATE and ``settle <today>`` verify realtime (the
    last seven confirmed sessions as the minute range, the store read) and write the store once
    for the KR ticker; ``settle <an earlier DATE>`` neither reads nor writes it. All score."""
    seen = {}
    for name, argv in (("live", ["settle"]), ("today", ["settle", "20260925"]),
                       ("earlier", ["settle", "20260924"])):
        root = tmp_path / name
        _seed(_ops(root), kr_shadow_record())
        log = FetchLog()
        written, kr_daily_store = _store_recorder()
        fx = kr_breakout_fetchers(log, kr_daily=_true_kr_daily(), kr_daily_store=kr_daily_store)
        monkeypatch.setattr(builder, "default_fetchers", lambda fx=fx: fx)
        rc, lines, err = run(capfd, argv, swing_environ(root), fixed_clock(SETTLE_CLOCK))
        assert rc == 0, err
        summary = payload_of(lines)
        assert (summary["settled"], summary["still_pending"], summary["voided"],
                summary["errors"]) == (1, 0, 0, 0), name
        assert _ops(root).outcomes()[KR_PLAN_ID]["result"]["exit_class"] == "TARGET"
        assert "kr_bars_store" not in err
        seen[name] = (_calls(log, "kr_daily"), written)
    realtime = [((KR_TICKER,), {"since": FIRST_SESSION, "minute_start": date(2026, 9, 17),
                                "minute_end": date(2026, 9, 25), "use_store": True})]
    for name in ("live", "today"):
        calls, written = seen[name]
        assert calls == realtime, name
        assert [ticker for ticker, _ in written] == [KR_TICKER] and written[0][1], name
    assert seen["earlier"] == ([((KR_TICKER,), NON_PIT)], [])


def test_settle_store_write_failure_is_one_stderr_line(tmp_path, capsys):
    """A failing ``kr_daily_store`` write is one stderr line, never the plan's error."""
    store = _ops(tmp_path)
    _seed(store, kr_shadow_record())
    fx = kr_breakout_fetchers(kr_daily=_true_kr_daily(), kr_daily_store=_raises(OSError))
    assert _counts(_settle(store, fetchers=fx, persist_kr_bars=True)) == (1, 0, 0, 0)
    assert store.outcomes()[KR_PLAN_ID]["result"] == KR_TARGET_GOLDEN
    err = capsys.readouterr().err
    assert [ln for ln in err.splitlines() if ln.startswith("swing settle:")] == [
        "swing settle: kr_bars_store OSError"]


# --- final review F1, F4, F9 ---------------------------------------------------------------------

UNCONFIRMED_NIGHT = datetime(2026, 9, 22, 23, 0, tzinfo=KST)
NEXT_NIGHT = datetime(2026, 9, 23, 23, 0, tzinfo=KST)
HELD = (f"swing settle: {KR_TICKER} {KR_PLAN_ID}: KrBarsUnavailableError: "
        f"{kr_signals.CROSSCHECK_SIGNAL_BAR_UNVERIFIED}")


def _high_served() -> pd.DataFrame:
    """The KR breakout bars with a wrong Yahoo 2026-09-22 High of 80,500 (true 77,500): above
    the plan's 80,300 target, so a walk that trusts it records TARGET on 09-22."""
    return edit_frame(kr_breakout_frame(with_future=True), date(2026, 9, 22), High=80_500)


def test_unconfirmed_signal_bar_keeps_the_plan_pending(tmp_path, capfd, monkeypatch):
    """F1 (design C12, §2): an operational settle never scores a signal-session bar Naver did not
    confirm. A failed minute request leaves the 09-22 D bar with Yahoo's wrong High; the plan
    stays pending as an error (the past rows are verified, so the store is still written), the
    same night with minute bars stays pending, and the next night scores the true TARGET."""
    true = kr_breakout_frame(with_future=True)
    store = _ops(tmp_path / "ops")
    _seed(store, kr_shadow_record())
    written, kr_daily_store = _store_recorder()
    held = kr_breakout_fetchers(bars=_yahoo(_high_served()),
                                kr_daily=kr_daily_fetcher(true, minute=False),
                                kr_daily_store=kr_daily_store)
    kw = {"persist_kr_bars": True, "hold_unconfirmed_signal_bar": True}
    assert _counts(_settle(store, as_of=UNCONFIRMED_NIGHT, fetchers=held, **kw)) == (0, 0, 0, 1)
    assert store.outcomes() == {} and len(_lines(store)) == 1
    assert [ln for ln in capfd.readouterr().err.splitlines()
            if ln.startswith("swing settle:")] == [HELD]
    assert [ticker for ticker, _ in written] == [KR_TICKER]
    # the default (the backtest engine's settle) still walks the unconfirmed D bar
    plain = _ops(tmp_path / "plain")
    _seed(plain, kr_shadow_record())
    assert _counts(_settle(plain, as_of=UNCONFIRMED_NIGHT, fetchers=held,
                           persist_kr_bars=True)) == (1, 0, 0, 0)
    wrong = plain.outcomes()[KR_PLAN_ID]["result"]
    assert (wrong["exit_class"], wrong["exit_date"], wrong["exit_price"]) == (
        "TARGET", "2026-09-22", 80300)
    # (b) the same night with minute bars: D is corrected to 77,500 and the plan stays pending
    confirmed = kr_breakout_fetchers(bars=_yahoo(_high_served()), kr_daily=kr_daily_fetcher(true))
    assert _counts(_settle(store, as_of=UNCONFIRMED_NIGHT, fetchers=confirmed, **kw)) == \
        (0, 1, 0, 0)
    # (c) the next night with minute bars scores the true TARGET
    assert _counts(_settle(store, as_of=NEXT_NIGHT, fetchers=confirmed, **kw)) == (1, 0, 0, 0)
    result = store.outcomes()[KR_PLAN_ID]["result"]
    assert (result["exit_class"], result["exit_date"], result["exit_price"]) == (
        "TARGET", "2026-09-23", 80300)
    # (d) an expired plan whose signal bar is unconfirmed is an error with no VOID record
    expired = _ops(tmp_path / "expired")
    _seed(expired, kr_shadow_record())
    assert _counts(_settle(expired, as_of=AFTER_EXPIRY, fetchers=held, **kw)) == (0, 0, 0, 1)
    assert expired.outcomes() == {} and len(_lines(expired)) == 1
    capfd.readouterr()
    # (e) the runner's settle holds it: SwingTradingGraph.settle passes True
    root = tmp_path / "runner"
    _seed(_ops(root), kr_shadow_record())
    fx = kr_breakout_fetchers(bars=_yahoo(_high_served()),
                              kr_daily=kr_daily_fetcher(true, minute=False))
    monkeypatch.setattr(builder, "default_fetchers", lambda: fx)
    rc, lines, err = run(capfd, ["settle"], swing_environ(root),
                         fixed_clock("2026-09-22T23:00:00+09:00"))
    assert rc == 0, err
    summary = payload_of(lines)
    assert (summary["settled"], summary["errors"]) == (0, 1)
    assert HELD in err and _ops(root).outcomes() == {}


FOUR_TICKERS = (KR_TICKER, "000660.KS", "035420.KS", "051910.KS")


def _four_kr_plans(store) -> list[str]:
    """Four pending KR plans of four distinct tickers; the tickers in settle order."""
    _seed(store, *(kr_shadow_record(ticker=t, plan_id=f"sw1-00000000000000a{i + 1}")
                   for i, t in enumerate(FOUR_TICKERS)))
    return list(FOUR_TICKERS)


def _four_bars():
    """The KR breakout bars for each of the four tickers (``bars_from`` copies per call)."""
    frames = dict.fromkeys(FOUR_TICKERS, kr_breakout_frame(with_future=True))
    return bars_from({**frames, KR_INDEX: kr_index_frame(with_future=True)})


def _settle_lines(err: str) -> list[str]:
    return [ln for ln in err.splitlines() if ln.startswith("swing settle:")]


def test_settle_stops_asking_naver_after_two_transport_failures(tmp_path, capsys):
    """F4: one Naver exhaustion per distinct ticker would pass the settle alarm on a long outage;
    after ``rules.SETTLE_KR_DAILY_BREAKER`` (2) consecutive transport failures (``OSError``)
    settle stops asking and the remaining KR plans stay pending as ``naver_down``. A parse error
    means Naver answered (no breaker), and a success resets the count."""
    assert rules.SETTLE_KR_DAILY_BREAKER == 2
    assert rules.backtest_constants()["SETTLE_KR_DAILY_BREAKER"] == 2
    assert settle.NAVER_DOWN_DETAIL == "naver_down"
    true_daily = _true_kr_daily()

    def counting(outcomes):
        calls = []

        def kr_daily(ticker, **kwargs):
            calls.append(ticker)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, type):
                raise outcome("fake: naver")
            return true_daily(ticker, **kwargs)

        return calls, kr_daily

    store = _ops(tmp_path / "down")
    _four_kr_plans(store)
    calls, kr_daily = counting([ConnectionError] * 4)
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    assert _counts(_settle(store, fetchers=fx)) == (0, 0, 0, 4)
    assert len(calls) == 2 and store.outcomes() == {} and len(_lines(store)) == 4
    lines = _settle_lines(capsys.readouterr().err)
    assert [ln.rsplit(": ", 1)[1] for ln in lines] == \
        ["ConnectionError", "ConnectionError", "naver_down", "naver_down"]
    assert all(ln.endswith("KrBarsUnavailableError: naver_down") for ln in lines[2:])

    store = _ops(tmp_path / "parse")
    _four_kr_plans(store)
    calls, kr_daily = counting([ValueError] * 4)
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    assert _counts(_settle(store, fetchers=fx)) == (0, 0, 0, 4)
    assert len(calls) == 4 and "naver_down" not in capsys.readouterr().err

    store = _ops(tmp_path / "flaky")
    tickers = _four_kr_plans(store)
    calls, kr_daily = counting([ConnectionError, None, ConnectionError, ConnectionError])
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    summary = _settle(store, fetchers=fx)
    assert calls == tickers[:4] and _counts(summary) == (1, 0, 0, 3)
    err = capsys.readouterr().err
    assert "naver_down" not in err and len(_settle_lines(err)) == 3
    # fail, success, fail: three calls and no naver_down
    store = _ops(tmp_path / "three")
    _seed(store, *(kr_shadow_record(ticker=t, plan_id=f"sw1-00000000000000a{i + 1}")
                   for i, t in enumerate(tickers[:3])))
    calls, kr_daily = counting([ConnectionError, None, ConnectionError])
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    assert _counts(_settle(store, fetchers=fx)) == (1, 0, 0, 2)
    assert len(calls) == 3 and "naver_down" not in capsys.readouterr().err


def test_an_http_4xx_answer_never_trips_the_settle_breaker(tmp_path, capsys):
    """Final re-review: ``requests.HTTPError`` is an ``OSError``, but a 4xx (a code Naver no
    longer serves) is Naver answering for that one ticker. Two such stuck plans sorted together
    must not trip the breaker for every later KR plan on every night; a 5xx still counts."""
    true_daily = _true_kr_daily()

    def http_error(status: int) -> requests.HTTPError:
        resp = requests.Response()
        resp.status_code = status
        return requests.HTTPError(f"{status} fake: naver", response=resp)

    def scripted(outcomes):
        calls = []

        def kr_daily(ticker, **kwargs):
            calls.append(ticker)
            outcome = outcomes[len(calls) - 1]
            if outcome is not None:
                raise outcome
            return true_daily(ticker, **kwargs)

        return calls, kr_daily

    store = _ops(tmp_path / "gone")
    _four_kr_plans(store)
    calls, kr_daily = scripted([http_error(404), http_error(404), None, None])
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    assert _counts(_settle(store, fetchers=fx)) == (2, 0, 0, 2)
    assert len(calls) == 4 and "naver_down" not in capsys.readouterr().err

    store = _ops(tmp_path / "5xx")
    _four_kr_plans(store)
    calls, kr_daily = scripted([http_error(503)] * 4)
    fx = kr_breakout_fetchers(bars=_four_bars(), kr_daily=kr_daily)
    assert _counts(_settle(store, fetchers=fx)) == (0, 0, 0, 4)
    assert len(calls) == 2 and "naver_down" in capsys.readouterr().err

def test_us_plan_never_calls_kr_daily(tmp_path):
    """F9: settle verifies KR plans only. Without the market guard the real ``kr_daily`` would
    raise ``VendorOutOfScopeError`` for a US ticker every night and the plan would never score."""
    store = _ops(tmp_path)
    _seed(store, us_shadow_record())
    bars = append_rows(us_breakout_frame(), [
        (date(2026, 9, 17), 120.00, 121.50, 119.80, 121.20, 2_000_000),
        (date(2026, 9, 18), 129.50, 130.00, 129.00, 129.80, 2_000_000),
    ])
    log = FetchLog()
    fx = us_breakout_fetchers(log, bars=bars_from({US_TICKER: bars,
                                                   US_INDEX: us_index_frame(partial_today=True)}),
                              kr_daily=_raises(AssertionError))
    summary = _settle(store, as_of=datetime(2026, 9, 19, 7, 0, tzinfo=KST), fetchers=fx)
    assert _counts(summary) == (1, 0, 0, 0)
    result = store.outcomes()[US_PLAN_ID]["result"]
    assert (result["exit_class"], result["exit_price"]) == ("TARGET", 129.5)
    assert "kr_daily" not in log.names()
