"""P1-03: Naver KR sources — parsers, scope guard, request budget, flow rows, notices, news."""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tradingagents.dataflows import swing_naver
from tradingagents.dataflows.errors import VendorOutOfScopeError
from tradingagents.dataflows.swing_naver import (
    NewsPages,
    fetch_kr_news,
    get_kr_exchange_notices,
    get_kr_investor_flow,
    get_kr_quote_status,
    naver_datetime,
    naver_int,
    naver_int_or_none,
    parse_basic,
    render_kr_news,
)

KST = ZoneInfo("Asia/Seoul")
AS_OF = datetime(2026, 9, 17, 23, 0, tzinfo=KST)
BUDGET = {"timeout": 6.0, "max_retries": 2}

BASIC_PAYLOAD = {
    "stockEndType": "stock",
    "itemCode": "005930",
    "stockName": "삼성전자",
    "closePrice": "71,400",
    "tradeStopType": {"code": "1", "text": "운영.Trading", "name": "TRADING"},
    "tradableStatus": "tradable",
    "marketSessionType": "AFTER_MARKET",
    "localTradedAt": "2026-09-17T20:00:00+09:00",
    "overMarketPriceInfo": {"tradingSessionType": "AFTER_MARKET", "overMarketStatus": "CLOSE",
                            "overPrice": "71,400"},
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def json(self):
        return self._payload


class Recorder:
    """Replaces ``swing_naver.safe_get``: records every call, answers from ``route(url, params)``."""

    def __init__(self, route=None):
        self.route = route or (lambda url, params: [])
        self.calls: list[dict] = []

    def __call__(self, url, *, params=None, timeout, max_retries, **kwargs):
        self.calls.append({"url": url, "params": dict(params or {}), "timeout": timeout,
                           "max_retries": max_retries, **kwargs})
        return FakeResponse(self.route(url, dict(params or {})))


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(swing_naver, "safe_get", rec)
    return rec


def _parse_all():
    return [naver_datetime("2026-09-01T17:28:00"), naver_datetime("202609171530"),
            naver_datetime("2026-09-17T11:00:00Z"), naver_datetime("2026-09-17T07:00:00-04:00")]


def test_naver_numeric_strings_and_naive_datetimes(monkeypatch):
    assert naver_int("-1,234,567") == -1234567
    assert naver_int("+500") == 500
    assert naver_int("71,200") == 71200
    assert naver_int(71200) == 71200
    assert naver_int(" 0 ") == 0
    for bad in ("", "-", "+", "1.5", "1,2a", None, True):
        with pytest.raises(ValueError):
            naver_int(bad)
    assert naver_int_or_none(None) is None
    assert naver_int_or_none("") is None
    assert naver_int_or_none("-") is None
    assert naver_int_or_none("N/A") is None
    assert naver_int_or_none("71,400") == 71400

    baseline = _parse_all()
    assert baseline[0] == datetime(2026, 9, 1, 17, 28, tzinfo=KST)
    assert baseline[0].isoformat() == "2026-09-01T17:28:00+09:00"
    assert baseline[1].isoformat() == "2026-09-17T15:30:00+09:00"
    assert baseline[2].isoformat() == "2026-09-17T20:00:00+09:00"
    assert baseline[3].isoformat() == "2026-09-17T20:00:00+09:00"
    for tz in ("UTC", "America/New_York"):
        with monkeypatch.context() as mp:
            mp.setenv("TZ", tz)
            time.tzset()
            again = _parse_all()
        time.tzset()
        assert [d.isoformat() for d in again] == [d.isoformat() for d in baseline]


def test_kr_functions_never_request_for_us_symbols(recorder):
    calls = [
        lambda: get_kr_quote_status("AAPL", AS_OF, **BUDGET),
        lambda: get_kr_investor_flow("AAPL", AS_OF, **BUDGET),
        lambda: get_kr_exchange_notices("AAPL", AS_OF, window_days=30, max_pages=3, **BUDGET),
        lambda: fetch_kr_news("AAPL", AS_OF - timedelta(days=7), AS_OF, max_pages=5, **BUDGET),
    ]
    for call in calls:
        with pytest.raises(VendorOutOfScopeError):
            call()
    assert recorder.calls == []


def test_requests_pass_timeout_and_retries(recorder):
    recorder.route = lambda url, params: BASIC_PAYLOAD
    get_kr_quote_status("005930.KS", AS_OF, timeout=6.0, max_retries=2)
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["url"] == "https://m.stock.naver.com/api/stock/005930/basic"
    assert call["timeout"] == 6.0
    assert call["max_retries"] == 2


def test_parse_basic_fields_and_halt():
    status = parse_basic("005930", BASIC_PAYLOAD)
    assert status.code == "005930"
    assert status.stock_name == "삼성전자"
    assert status.stock_end_type == "stock"
    assert status.trade_stop_name == "TRADING"
    assert status.tradable_status == "tradable"
    assert status.after_market_price == 71400
    assert status.local_traded_at == datetime(2026, 9, 17, 20, 0, tzinfo=KST)
    assert status.local_traded_at.utcoffset() == timedelta(hours=9)
    assert status.market_session_type == "AFTER_MARKET"
    assert status.halted is False

    stopped = parse_basic("005930", {**BASIC_PAYLOAD, "tradeStopType": {"name": "STOP"}})
    assert stopped.halted is True
    untradable = parse_basic("005930", {**BASIC_PAYLOAD, "tradableStatus": "untradable"})
    assert untradable.halted is True
    bare = parse_basic("005930", {"stockName": "삼성전자"})
    assert bare.halted is True
    assert bare.after_market_price is None and bare.local_traded_at is None
    no_over = parse_basic("005930", {**BASIC_PAYLOAD, "overMarketPriceInfo": {"overPrice": "-"}})
    assert no_over.after_market_price is None


def _trend_row(bizdate: str, close: str, compare: str) -> dict:
    return {"bizdate": bizdate, "foreignerPureBuyQuant": "+12,000",
            "organPureBuyQuant": "-3,000", "individualPureBuyQuant": "-9,000",
            "closePrice": close, "compareToPreviousClosePrice": compare}


def test_trend_rows_signed_and_cut_at_as_of(recorder):
    recorder.route = lambda url, params: [
        _trend_row("20260918", "72,400", "+1,200"),     # after as_of: dropped
        _trend_row("20260917", "71,200", "0"),
        _trend_row("20260916", "71,200", "+100"),
        _trend_row("20260915", "71,100", "-1,100"),
    ]
    rows = get_kr_investor_flow("005930.KS", AS_OF, **BUDGET)

    call = recorder.calls[0]
    assert call["url"] == "https://m.stock.naver.com/api/stock/005930/trend"
    assert call["params"] == {"pageSize": 21, "bizdate": "20260918"}
    assert (call["timeout"], call["max_retries"]) == (6.0, 2)
    assert [r.bizdate for r in rows] == [date(2026, 9, 15), date(2026, 9, 16), date(2026, 9, 17)]
    first = rows[0]
    assert (first.foreign_net, first.institution_net, first.individual_net) == (12000, -3000, -9000)
    assert (first.close_price, first.compare_to_prev_close) == (71100, -1100)
    assert rows[1].compare_to_prev_close == 100
    assert rows[2].close_price - rows[2].compare_to_prev_close == 71200


def test_trend_newest_row_placeholder_close_pair_keeps_its_flows(recorder):
    """The live 22:3x KST shape (2026-11-09): Naver publishes the newest session's flows before
    its close pair, which reads ``"-"``; the flows stand and the close pair is ``None``."""
    recorder.route = lambda url, params: [
        _trend_row("20260918", "-", "-"),               # after as_of: dropped, never parsed
        _trend_row("20260917", "-", "-"),
        _trend_row("20260916", "71,200", "+100"),
        _trend_row("20260915", "71,100", "-1,100"),
    ]
    rows = get_kr_investor_flow("005930.KS", AS_OF, **BUDGET)

    assert [r.bizdate for r in rows] == [date(2026, 9, 15), date(2026, 9, 16), date(2026, 9, 17)]
    newest = rows[-1]
    assert (newest.foreign_net, newest.institution_net, newest.individual_net) == (
        12000, -3000, -9000)
    assert (newest.close_price, newest.compare_to_prev_close) == (None, None)
    assert (rows[1].close_price, rows[1].compare_to_prev_close) == (71200, 100)


@pytest.mark.parametrize(
    "payload",
    [
        # an older row is final: its placeholder is a broken payload
        [_trend_row("20260917", "71,200", "0"), _trend_row("20260916", "-", "-")],
        # only half of the newest close pair is a placeholder
        [_trend_row("20260917", "-", "0"), _trend_row("20260916", "71,200", "+100")],
        [_trend_row("20260917", "71,200", "-"), _trend_row("20260916", "71,200", "+100")],
        # another empty marker is not the observed placeholder
        [_trend_row("20260917", "", ""), _trend_row("20260916", "71,200", "+100")],
        [_trend_row("20260917", "N/A", "N/A"), _trend_row("20260916", "71,200", "+100")],
    ],
    ids=["older-row", "close-only", "compare-only", "empty-string", "n-a"],
)
def test_trend_placeholder_close_elsewhere_still_fails_closed(recorder, payload):
    recorder.route = lambda url, params: payload
    with pytest.raises(ValueError):
        get_kr_investor_flow("005930.KS", AS_OF, **BUDGET)


def test_trend_placeholder_row_still_needs_numeric_flows(recorder):
    bad = _trend_row("20260917", "-", "-")
    bad["foreignerPureBuyQuant"] = "-"
    recorder.route = lambda url, params: [bad, _trend_row("20260916", "71,200", "+100")]
    with pytest.raises(ValueError):
        get_kr_investor_flow("005930.KS", AS_OF, **BUDGET)


def _notices(start: datetime, n: int, step: timedelta) -> list[dict]:
    return [{"datetime": (start - step * k).strftime("%Y-%m-%dT%H:%M:%S"),
             "title": f"공지 {k}"} for k in range(n)]


def test_notices_complete_and_partial(recorder):
    one_page = [
        {"datetime": "2026-09-18T08:00:00", "title": "after as_of"},
        {"datetime": "2026-09-10T09:00:00", "title": "투자주의종목 지정"},
        {"datetime": "2026-09-01T17:28:00", "title": "주주총회소집결의"},
        {"datetime": "2026-08-01T17:00:00", "title": "too old"},
    ]
    recorder.route = lambda url, params: one_page if params["page"] == 1 else []
    got = get_kr_exchange_notices("005930.KS", AS_OF, window_days=30, max_pages=3, **BUDGET)
    assert got.complete is True
    assert got.pages_fetched == 1
    assert [n.title for n in got.notices] == ["투자주의종목 지정", "주주총회소집결의"]
    assert got.notices[0].datetime_kst == datetime(2026, 9, 10, 9, 0, tzinfo=KST)
    assert recorder.calls[0]["url"] == "https://m.stock.naver.com/api/stock/005930/disclosure"
    assert recorder.calls[0]["params"] == {"page": 1, "pageSize": 20}

    recorder.calls.clear()
    busy = _notices(datetime(2026, 9, 17, 20, 0), 60, timedelta(hours=1))
    recorder.route = lambda url, params: busy[(params["page"] - 1) * 20: params["page"] * 20]
    got = get_kr_exchange_notices("005930.KS", AS_OF, window_days=30, max_pages=3, **BUDGET)
    assert got.complete is False
    assert got.pages_fetched == 3
    assert len(got.notices) == 60
    assert [c["params"]["page"] for c in recorder.calls] == [1, 2, 3]

    recorder.calls.clear()
    covered = _notices(datetime(2026, 9, 17, 20, 0), 40, timedelta(days=1))
    recorder.route = lambda url, params: covered[(params["page"] - 1) * 20: params["page"] * 20]
    got = get_kr_exchange_notices("005930.KS", AS_OF, window_days=30, max_pages=3, **BUDGET)
    assert got.complete is True
    assert got.pages_fetched == 2
    assert min(n.datetime_kst for n in got.notices) >= AS_OF - timedelta(days=30)


def _news(items: list[tuple[str, str]]) -> list[dict]:
    return [{"total": len(items), "items": [
        {"datetime": stamp, "titleFull": title, "officeName": "연합뉴스", "body": "본문 " * 150}
        for stamp, title in items]}]


def test_news_minute_cutoff(recorder):
    recorder.route = lambda url, params: _news([
        ("202609172301", "one minute after as_of"),
        ("202609172300", "삼성전자, 신규 라인 가동"),
        ("202609101300", "older than start"),
    ]) if params["page"] == 1 else []
    pages = fetch_kr_news("005930.KS", AS_OF - timedelta(days=7), AS_OF, max_pages=5, **BUDGET)

    assert [i.title for i in pages.items] == ["삼성전자, 신규 라인 가동"]
    assert pages.items[0].datetime_kst == datetime(2026, 9, 17, 23, 0, tzinfo=KST)
    assert pages.pages_fetched == 1
    assert recorder.calls[0]["url"] == "https://m.stock.naver.com/api/news/stock/005930"
    assert recorder.calls[0]["params"] == {"pageSize": 20, "page": 1}
    text = render_kr_news(pages)
    assert text.startswith("- 2026-09-17 23:00 KST | 연합뉴스 | 삼성전자, 신규 라인 가동 — 본문 ")
    assert len(text.split(" — ", 1)[1]) == 200
    assert "\n" not in text
    assert render_kr_news(NewsPages(items=(), pages_fetched=1)) == "(no Korean news in the window)"

    recorder.calls.clear()
    full = _news([(f"2026091720{m:02d}", f"뉴스 {m}") for m in range(20)])
    recorder.route = lambda url, params: full if params["page"] == 1 else []
    pages = fetch_kr_news("005930.KS", AS_OF - timedelta(days=7), AS_OF, max_pages=5, **BUDGET)
    assert pages.pages_fetched == 2
    assert len(pages.items) == 20
    assert pages.items[0].title == "뉴스 19"


# --- P4B2-02: the daily list, KRX minute bars, the adjusted chart and the bar store -------------


def _list_body(items, *, has_next=True):
    return {"isSuccess": True, "result": {"hasNext": has_next, "cursor": "x", "items": items}}


def _item(day, base, o, h, low, c, v):
    return {"tradingDateKst": day, "basePrice": str(base), "closingPrice": str(c),
            "openingPrice": str(o), "highPrice": str(h), "lowPrice": str(low),
            "tradingVolume": str(v), "tradingValue": "1.000"}


def test_parse_daily_list_ascending_halts_and_listing_eve():
    page = swing_naver.parse_daily_list(_list_body([
        _item("2026-10-20", "218,000", 219500, 219500, 208750, 210500, 15193583),
        _item("2024-09-26", 290000, 0, 0, 0, 290000, 0),  # halted
        _item("2024-07-10", 0, 0, 0, 0, 0, 0),  # listing eve: dropped
    ]))
    assert [r.session for r in page.rows] == [date(2024, 9, 26), date(2026, 10, 20)]
    assert page.rows[0] == swing_naver.DailyListRow(date(2024, 9, 26), 290000, 0, 0, 0, 290000, 0)
    assert page.rows[1] == swing_naver.DailyListRow(date(2026, 10, 20), 218000, 219500, 219500,
                                                    208750, 210500, 15193583)
    assert page.has_next is True
    twice = swing_naver.parse_daily_list(_list_body(
        [_item("2026-10-20", 1, 2, 3, 1, 2, 9), _item("2026-10-20", 5, 5, 5, 5, 5, 5)],
        has_next=False))
    assert [(r.base_price, r.volume) for r in twice.rows] == [(1, 9)] and not twice.has_next


def test_daily_list_envelope_failures():
    for bad in ({"isSuccess": True, "result": {"hasNext": False, "items": [], "cursor": None}},
                {"isSuccess": False, "result": {}}, [], {"isSuccess": True},
                _list_body([_item("2026-10-20", "x", 1, 1, 1, 1, 1)]),
                _list_body([{"tradingDateKst": "2026/10/20"}])):
        with pytest.raises(ValueError):
            swing_naver.parse_daily_list(bad)


def test_daily_list_cursor_and_request():
    assert swing_naver.daily_list_cursor(date(2026, 10, 21)) == "MjAyNjEwMjE"
    calls = []

    def get(url, *, params=None, timeout, max_retries):
        calls.append((url, params, timeout, max_retries))
        return FakeResponse(_list_body([_item("2026-10-19", 215500, 207000, 224000, 206500,
                                              223500, 1)]))

    page = swing_naver.get_kr_daily_list("005930.KS", before=date(2026, 10, 21), **BUDGET,
                                         get=get)
    swing_naver.get_kr_daily_list("005930.KS", **BUDGET, get=get)
    assert [r.session for r in page.rows] == [date(2026, 10, 19)]
    assert calls == [
        (swing_naver.DAILY_LIST_URL, {"code": "005930", "size": 100, "cursor": "MjAyNjEwMjE"},
         6.0, 2),
        (swing_naver.DAILY_LIST_URL, {"code": "005930", "size": 100}, 6.0, 2),
    ]


def test_kr_bar_getters_never_request_for_us_symbols(recorder):
    calls = [
        lambda: swing_naver.get_kr_daily_list("AAPL", **BUDGET),
        lambda: swing_naver.get_kr_minute_bars("AAPL", start=date(2026, 10, 14),
                                               end=date(2026, 10, 20), **BUDGET),
        lambda: swing_naver.get_kr_adjusted_chart("AAPL", start=date(2025, 7, 25),
                                                  end=date(2026, 10, 20), **BUDGET),
    ]
    for call in calls:
        with pytest.raises(VendorOutOfScopeError):
            call()
    assert recorder.calls == []


def test_minute_bars_parse_and_request(recorder):
    body = {"isSuccess": True, "result": {"lastClosePrice": 218000, "priceInfos": [
        {"localDateTime": "20261020153000", "openPrice": 211500, "highPrice": 211500,
         "lowPrice": 211500, "currentPrice": 211500, "accumulatedTradingVolume": 1040941},
        {"localDateTime": "20261020090000", "openPrice": 219500, "highPrice": 219500,
         "lowPrice": 218000, "currentPrice": 218500, "accumulatedTradingVolume": 716929}]}}
    bars = swing_naver.parse_minute_bars(body)
    assert [b.at for b in bars] == [datetime(2026, 10, 20, 9, 0, tzinfo=KST),
                                    datetime(2026, 10, 20, 15, 30, tzinfo=KST)]
    assert bars[0] == swing_naver.MinuteBar(datetime(2026, 10, 20, 9, 0, tzinfo=KST), 219500,
                                            219500, 218000, 218500, 716929)
    assert swing_naver.parse_minute_bars({"isSuccess": True, "result": {"priceInfos": []}}) == []
    for bad in ({"isSuccess": False}, {"isSuccess": True, "result": {}}, []):
        with pytest.raises(ValueError):
            swing_naver.parse_minute_bars(bad)
    recorder.route = lambda url, params: body
    got = swing_naver.get_kr_minute_bars("005930.KS", start=date(2026, 10, 14),
                                         end=date(2026, 10, 20), **BUDGET)
    assert got == bars
    assert recorder.calls == [{"url": swing_naver.MINUTE_URL, "params": {
        "chartInfoType": "item", "reutersCode": "005930", "timeFrame": "minute",
        "startDateTime": "20261014000000", "endDateTime": "20261020235959",
        "exchangeType": "KRX"}, "timeout": 6.0, "max_retries": 2}]
    assert swing_naver.MINUTE_RETENTION_SESSIONS == 7


def test_adjusted_chart_parse_and_request(recorder):
    item = {"localDate": "20261002", "openPrice": 1398505.25, "highPrice": "1,400,000",
            "lowPrice": 1.0, "closePrice": 1, "accumulatedTradingVolume": 10.0,
            "foreignRetentionRate": 50.1}
    rows = swing_naver.parse_adjusted_chart([item])
    assert rows == [swing_naver.ChartRow(date(2026, 10, 2), 1398505.25, 1400000.0, 1.0, 1.0,
                                         10.0)]
    assert swing_naver.parse_adjusted_chart({"priceInfos": [item]}) == rows
    for bad in ([], {"priceInfos": []}, [{**item, "openPrice": "x"}],
                [{**item, "localDate": "2026-10-02"}], "x"):
        with pytest.raises(ValueError):
            swing_naver.parse_adjusted_chart(bad)
    assert swing_naver.naver_float("1,234.5") == 1234.5 and swing_naver.naver_float(7) == 7.0
    for bad in ("x", None, True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            swing_naver.naver_float(bad)
    recorder.route = lambda url, params: [item]
    swing_naver.get_kr_adjusted_chart("005930.KS", start=date(2025, 7, 25),
                                      end=date(2026, 10, 20), **BUDGET)
    assert recorder.calls == [{
        "url": "https://api.stock.naver.com/chart/domestic/item/005930/day",
        "params": {"startDateTime": "202507250000", "endDateTime": "202610202359"},
        "timeout": 6.0, "max_retries": 2}]


def test_store_round_trip_and_corrupt_file(tmp_path):
    cache = tmp_path / "cache"  # does not exist yet: save creates <cache>/kr_bars/
    payload = {
        "list_rows": [{"session": "2026-10-19", "base_price": 215500, "open": 207000,
                       "high": 224000, "low": 206500, "close": 223500, "volume": 1}],
        "regular_bars": [{"session": "2026-10-19", "open": 207000, "high": 224000,
                          "low": 206500, "close": 218000,
                          "fetched_at": "2026-10-19T21:30:00+09:00", "factor": "1"}],
        "events": [{"session": "2026-10-02", "factor": "0.992302", "method": "chart_stable"}],
        "events_through": "2026-10-19",
    }
    swing_naver.save_kr_bar_store(cache, "005930.KS", payload)  # stamps "v" itself
    path = swing_naver.kr_bar_store_path(cache, "005930.KS")
    assert path == cache / "kr_bars" / "005930.KS.json"
    assert swing_naver.load_kr_bar_store(cache, "005930.KS") == {**payload, "v": 1}
    assert json.loads(path.read_text(encoding="utf-8"))["v"] == swing_naver.KR_BAR_STORE_VERSION
    malformed_row = {**payload, "v": 1, "list_rows": [{"session": "2026-10-19"}]}
    for text in ("{", "[]", json.dumps({**payload, "v": 99}), json.dumps(malformed_row),
                 json.dumps({**payload, "v": 1, "events_through": 20261019})):
        path.write_text(text, encoding="utf-8")  # written directly: save always stamps v=1
        assert swing_naver.load_kr_bar_store(cache, "005930.KS") is None, text
    assert swing_naver.load_kr_bar_store(cache, "000660.KS") is None
    with pytest.raises(ValueError):  # allow_nan=False: the caller records the failure
        swing_naver.save_kr_bar_store(cache, "005930.KS",
                                      {**payload, "events_through": float("nan")})
