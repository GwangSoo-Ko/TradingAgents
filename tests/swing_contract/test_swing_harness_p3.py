"""P3 harness sanity (rulings R-49, R-51, R-52): the real KR ENTER claim and its copy, the golden
shape check and the Naver basic / DART B overrides of the fake data layer. ``manage`` is still the
P0 skeleton when this lands (P3-12 flips it), so the one subprocess run here is the LIVE=entry
claim. Every docstring names the harness change it catches (mutation rule, README)."""

from __future__ import annotations

import copy
import json

from tests.alphapulse_contract import _runtime as rt
from tests.swing._manage_samples import kr_enter_plan
from tests.swing.test_manage_validator import _m, _state
from tests.swing_contract import _fake_swing_data
from tests.swing_contract.harness_swing import (
    FIXTURES,
    claim_kr_enter,
    manage_spec,
    seed_store,
    shape_mismatches,
    store_lines,
)
from tradingagents.swing import contract as C

BASIC_URL = "https://m.stock.naver.com/api/stock/005930/basic"
DART_B_URL = ("https://opendart.fss.or.kr/api/list.json?crtfc_key=k&corp_code=00999901"
              "&pblntf_ty=B&page_no=1")


def _golden(stem: str) -> dict:
    return json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))


def _routes(monkeypatch, swing_data: dict) -> None:
    monkeypatch.setattr(_fake_swing_data, "_STATE", {})
    monkeypatch.setitem(rt.CAPTURES, "network", {"blocked": [], "unrouted": []})
    monkeypatch.setitem(rt.CAPTURES, "data_calls", [])
    _fake_swing_data.configure({"swing_data": swing_data}, FIXTURES)


def test_claim_kr_enter_claims_the_real_enter(tmp_path):
    """Break: claim the ENTER with LIVE off, the env test clock or no DART key -- the claim is
    the shadow (another plan id) or rc 3, and no manage scenario finds its entry plan."""
    proc = claim_kr_enter(tmp_path, tmp_path / "seed")
    assert proc.captures["bootstrap_mode"] == "library"
    assert proc.lines[0] == "SWING_DECISION: ENTER"
    [line] = store_lines(tmp_path / "seed")
    record = json.loads(line)
    assert (record["key"]["mode"], record["claims_key"], record["eval_source"]) == (
        "entry", True, "ENTER")
    seed_store(tmp_path / "copy", [line])
    assert store_lines(tmp_path / "copy") == [line]


def test_shape_mismatches_compare_keys_lists_and_leaf_types():
    """Break: compare values instead of shapes, or let an int stand for a float -- a golden check
    would fail on every real plan id or miss a type change alpha-pulse parses."""
    golden = {"a": 1, "b": [{"c": "x"}], "d": None, "e": 1.5}
    assert shape_mismatches(copy.deepcopy(golden), golden) == []
    assert shape_mismatches({**golden, "a": 1.0}, golden) == ["$.a: float where the golden has int"]
    assert shape_mismatches({**golden, "a": True}, golden) == ["$.a: bool where the golden has int"]
    assert shape_mismatches({**golden, "z": 1}, golden) == ["$: keys differ ['z']"]
    assert shape_mismatches({**golden, "b": [{"c": 2}]}, golden) == [
        "$.b[0].c: int where the golden has str"]
    assert shape_mismatches({**golden, "b": "x"}, golden) == ["$.b: expected an array"]
    assert shape_mismatches({**golden, "d": {"any": 1}}, golden) == []


def test_real_plans_have_the_golden_shapes():
    """Break: add, drop or retype a payload field -- the frozen goldens alpha-pulse was built on
    no longer describe what swing prints (R-49: shape, not value)."""
    assert shape_mismatches(kr_enter_plan(), _golden("entry_enter_kr")) == []
    hold = _m(_state()).payload
    assert shape_mismatches(hold, _golden("manage_hold_kr")) == []
    exit_ = _m(_state(current_stop=77200)).payload
    assert shape_mismatches(exit_, _golden("manage_exit_forced_kr")) == []
    dev = _m(_state(flags=C.RunFlags(C.LIVE_OFF, dev=True))).payload
    assert shape_mismatches(dev, _golden("manage_review_dev_mode_kr")) == []


def test_the_basic_override_and_the_b_list_route(monkeypatch):
    """Break: ignore `swing_data.kr_basic` / `dart_b_list`, or re-encode the basic without an
    override -- the stale-night and landmine scenarios test the wrong data, or every P1/P2
    scenario a different byte stream."""
    _routes(monkeypatch, {"dart_b_status": "013"})
    assert _fake_swing_data.route(BASIC_URL)[1] == (
        FIXTURES / "naver" / "basic_005930.json").read_bytes()
    assert _fake_swing_data.route(DART_B_URL)[1] == (
        FIXTURES / "dart" / "list_B_013.json").read_bytes()
    _routes(monkeypatch, {"dart_b_status": "013", "dart_b_list": "list_B_landmine_005930.json",
                          "kr_basic": {"localTradedAt": "2026-09-28T20:00:00+09:00",
                                       "tradeStopType": None}})
    status, body, _, rule = _fake_swing_data.route(BASIC_URL)
    basic = json.loads(body)
    assert (status, rule) == (200, "naver basic")
    assert basic["localTradedAt"] == "2026-09-28T20:00:00+09:00"
    assert "tradeStopType" not in basic and basic["tradableStatus"] == "tradable"
    assert _fake_swing_data.route(DART_B_URL)[1] == (
        FIXTURES / "dart" / "list_B_landmine_005930.json").read_bytes()


def test_manage_spec_serves_the_nights_own_basic():
    """Break: drop the fresh ``localTradedAt`` (every subprocess manage night would read the
    2026-09-17 fixture quote and turn KR_STATUS_UNVERIFIED, ruling R-65) or let a scenario's
    ``kr_basic`` replace it instead of merging over it."""
    assert manage_spec("2026-09-22") == {"swing_data": {
        "dart_b_status": "013", "kr_basic": {"localTradedAt": "2026-09-22T20:00:00+09:00"}}}
    assert manage_spec("2026-09-22", kr_basic={"tradeStopType": None},
                       dart_b_list="list_B_landmine_005930.json") == {"swing_data": {
        "dart_b_status": "013", "dart_b_list": "list_B_landmine_005930.json",
        "kr_basic": {"localTradedAt": "2026-09-22T20:00:00+09:00", "tradeStopType": None}}}
