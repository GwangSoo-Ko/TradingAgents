"""RULES (spec §3.15): literal values, the frozen hash, the validate_rules bounds."""

from __future__ import annotations

import dataclasses

import pytest

from tradingagents.swing import contract as C
from tradingagents.swing.rules import (
    RULES,
    RULES_VERSION,
    SAME_LEVEL_LOOKBACK_SESSIONS,
    SAME_LEVEL_TRIGGER_ATR,
    SETTLE_EXPIRY_GRACE_WEEKDAYS,
    RulesError,
    effective_stop_cap,
    rules_as_dict,
    rules_hash,
    validate_rules,
)


def test_rules_version_and_hash_literal():
    # A mismatch means the implementation diverged from §3.15 — fix the code, not the literal.
    assert RULES_VERSION == "swing-rules/1"
    assert len(rules_as_dict()) == 104
    assert rules_hash() == "0dca08ac3a8a"


def test_rules_values_match_spec():
    assert RULES.live_markets == ("KR",)
    assert RULES.cost_bps_roundtrip["KR"] == 30
    assert RULES.time_stop_sessions["PULLBACK"] == 7
    assert RULES.atr_stop_multiples == (1.0, 1.5)
    assert RULES.risk_bps == {"standard": 50, "reduced": 25}
    assert RULES.run_timeout_s["entry"] == 1200
    assert RULES.manage_reviewer_enabled is False
    assert RULES.source_timeout_s == 6.0
    assert RULES.dart_page_count == 100
    assert RULES.historical_run_time_kst == "21:30"
    assert RULES.book_max_age_min == 30
    # values are typed exactly as listed: floats stay floats, ints stay ints
    assert type(RULES.source_timeout_s) is float
    assert type(RULES.price_floor["US"]) is float
    assert type(RULES.price_floor["KR"]) is int
    assert type(RULES.bear_drawdown) is float
    assert type(RULES.pb_rsi14[0]) is int


def test_validate_rules_accepts_defaults():
    validate_rules()
    validate_rules(RULES)


@pytest.mark.parametrize(
    "changes",
    [
        {"rr_min_net": 1.9},
        {"stop_atr_window": (0.9, 3.0)},
        {"stop_atr_window": (1.0, 3.5)},
        {"stop_atr_window": (2.0, 2.0)},
        {"atr_stop_multiples": (1.0, 2.0)},
        {"atr_stop_multiples": (0.5, 1.0)},
        {"risk_bps": {"standard": 25, "reduced": 25}},
        {"risk_bps": {"standard": 120, "reduced": 25}},
        {"risk_bps": {"standard": 50, "reduced": 0}},
        {"max_position_bps": 2600},
        {"max_adv_participation_bps": 250},
        {"valid_sessions": 2},
        {"time_stop_sessions": {"BREAKOUT": 1, "PULLBACK": 7}},
        {"time_stop_sessions": {"BREAKOUT": 5, "PULLBACK": 11}},
        {"min_hold_sessions": 3},
        {"entry_cap_atr": 0.6},
        {"cost_bps_roundtrip": {"KR": 15, "US": 10}},
        {"cost_bps_roundtrip": {"KR": 30, "US": 4}},
        {"live_markets": ()},
        {"live_markets": ("KR", "JP")},
        {"manage_reviewer_enabled": 1},
        {"book_max_age_min": 150},
        {"dart_max_pages": 0},
    ],
)
def test_validate_rules_rejects_each_bound(changes):
    with pytest.raises(RulesError):
        validate_rules(dataclasses.replace(RULES, **changes))


def test_validate_rules_accepts_us_as_a_live_market():
    validate_rules(dataclasses.replace(RULES, live_markets=("KR", "US")))


def test_effective_stop_cap():
    assert effective_stop_cap("BREAKOUT") == pytest.approx(1.6770509831)
    assert effective_stop_cap("PULLBACK") == pytest.approx(1.9843134833)
    for m in RULES.atr_stop_multiples:
        assert m <= effective_stop_cap("BREAKOUT")
        assert m <= effective_stop_cap("PULLBACK")


def test_rules_are_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        RULES.rr_min_net = 3.0  # type: ignore[misc]
    with pytest.raises(TypeError):
        RULES.risk_bps["standard"] = 1  # type: ignore[index]
    copy = dataclasses.replace(RULES, risk_bps={"standard": 40, "reduced": 20})
    with pytest.raises(TypeError):
        copy.risk_bps["standard"] = 1  # type: ignore[index]


def test_rules_as_dict_is_json_native():
    d = rules_as_dict()
    C.canonical_json(d)
    assert d["pb_depth_atr"] == [1.0, 4.0]
    assert d["risk_bps"] == {"standard": 50, "reduced": 25}
    assert type(d["risk_bps"]) is dict
    assert d["live_markets"] == ["KR"]


def test_rules_hash_changes_with_any_value():
    assert rules_hash(dataclasses.replace(RULES, live_markets=("KR", "US"))) != rules_hash()
    assert rules_hash(dataclasses.replace(RULES, manage_reviewer_enabled=True)) != rules_hash()


def test_settle_expiry_grace_is_outside_the_rules():
    # Settle bookkeeping (backlog F6, ruling R-01): a module constant, never a SwingRules field,
    # so no emitted plan's rules_hash changes.
    assert SETTLE_EXPIRY_GRACE_WEEKDAYS == 10
    assert "settle_expiry_grace_weekdays" not in rules_as_dict()
    assert not hasattr(RULES, "settle_expiry_grace_weekdays")
    assert rules_hash() == "0dca08ac3a8a"


def test_same_level_thresholds_are_outside_the_rules():
    # The same-level retry history (design §5.5, ruling R8) only renders evidence: module
    # constants, never SwingRules fields, so no emitted plan's rules_hash changes.
    assert (SAME_LEVEL_TRIGGER_ATR, SAME_LEVEL_LOOKBACK_SESSIONS) == (0.25, 20)
    keys = set(rules_as_dict())
    assert not {"same_level_trigger_atr", "same_level_lookback_sessions"} & keys
    assert rules_hash() == "0dca08ac3a8a"
