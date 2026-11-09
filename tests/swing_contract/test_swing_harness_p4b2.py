# tests/swing_contract/test_swing_harness_p4b2.py
"""P4B-2: the harness answers the Naver daily list, KRX minute bars and adjusted chart from the
bars CSV exactly as the in-process fakes build them (design C10), in process."""

from __future__ import annotations

import json
from datetime import date
from urllib.parse import urlencode

from tests.alphapulse_contract import _runtime as rt
from tests.swing._kr_bars_fakes import chart_rows_from, list_rows_from, minute_bars_from
from tests.swing_contract import _fake_swing_data
from tests.swing_contract.harness_swing import FIXTURES
from tradingagents.dataflows import swing_naver

CODE = "005930"


def _routes(monkeypatch) -> None:
    monkeypatch.setattr(_fake_swing_data, "_STATE", {})
    monkeypatch.setitem(rt.CAPTURES, "network", {"blocked": [], "unrouted": []})
    monkeypatch.setitem(rt.CAPTURES, "data_calls", [])
    _fake_swing_data.configure({"swing_data": {}}, FIXTURES)


def _get(url: str, params: dict):
    status, body, _, rule = _fake_swing_data.route(f"{url}?{urlencode(params)}")
    assert status == 200 and rule is not None, (url, params)
    return json.loads(body)


def test_fake_kr_bars_match_the_in_process_fakes(monkeypatch):
    _routes(monkeypatch)
    frame = _fake_swing_data.read_bars(FIXTURES / "bars" / "005930.KS.csv")
    rows = list_rows_from(frame)
    first = swing_naver.parse_daily_list(
        _get(swing_naver.DAILY_LIST_URL, {"code": CODE, "size": 100}))
    assert first.rows == tuple(rows[-100:]) and first.has_next is True
    cursor = swing_naver.daily_list_cursor(date(2026, 9, 17))
    older = swing_naver.parse_daily_list(
        _get(swing_naver.DAILY_LIST_URL, {"code": CODE, "size": 100, "cursor": cursor}))
    assert older.rows == tuple([r for r in rows if r.session < date(2026, 9, 17)][-100:])
    minute = swing_naver.parse_minute_bars(_get(swing_naver.MINUTE_URL, {
        "chartInfoType": "item", "reutersCode": CODE, "timeFrame": "minute",
        "startDateTime": "20260909000000", "endDateTime": "20260917235959",
        "exchangeType": "KRX"}))
    days = [r.session for r in rows if date(2026, 9, 9) <= r.session <= date(2026, 9, 17)]
    assert minute == minute_bars_from(frame, days)
    chart = swing_naver.parse_adjusted_chart(_get(
        swing_naver.ADJUSTED_CHART_URL.format(code=CODE),
        {"startDateTime": "202507250000", "endDateTime": "202610202359"}))
    assert chart == chart_rows_from(frame)
    assert rt.CAPTURES["network"]["unrouted"] == []
    # another code stays unrouted, as for every other endpoint
    other = f"{swing_naver.DAILY_LIST_URL}?{urlencode({'code': '000660', 'size': 100})}"
    status, _, _, rule = _fake_swing_data.route(other)
    assert (status, rule) == (404, None)
    assert len(rt.CAPTURES["network"]["unrouted"]) == 1
