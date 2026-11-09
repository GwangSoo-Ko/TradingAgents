"""P2-05: the number-free pick schemas, the per-run bracket-id Literal and the lenient
reason/concern validators (spec §5.2, §4.1; rulings R-29, R-54)."""

from __future__ import annotations

import decimal
import typing

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from tradingagents.swing import contract as C
from tradingagents.swing.agents.picks import (
    OTHER_CONCERN,
    OTHER_REASON,
    SwingCatalystPick,
    SwingCriticPick,
    SwingPMPick,
    fold_token,
    lenient_concerns,
    lenient_reason,
    normalize_id,
    setup_pick_schema,
    trader_pick_schema,
)

MENU = ("B1", "B2")
DESCRIPTIONS = {
    "SwingSetupPick": (
        "The setup analyst's grade of this run's code-built setups. no_setup (nothing "
        "tradeable) is an ordinary answer, judged on the same evidence as a grade: a NO_TRADE "
        "recommendation the portfolio manager weighs, not the end of the run. "
        "preferred_bracket_id is one of this run's bracket ids written exactly as in the "
        "table, or null. Never write a number."),
    "SwingTraderPick": (
        "The trader's recommendation: PROPOSE or NO_TRADE, both ordinary answers judged on the "
        "same evidence, and always one bracket id from this run's table (the bracket to place, "
        "or the one you would place if the desk traded). Write bracket_id exactly as in the "
        "table and no_trade_reason from the fixed list (NO_TRADE only). Never write a number."),
    "SwingCatalystPick": (
        "The catalyst and flow read for a 2-10 session long hold. It never trades by itself: "
        "it can neither ENTER nor force NO_TRADE. Write the enum values exactly as given; never "
        "write a number."),
    "SwingCriticPick": (
        "The risk critic's verdict on the one chosen bracket, a recommendation the portfolio "
        "manager weighs: reject recommends NO_TRADE and needs a specific, evidenced execution "
        "risk; reduce_risk and reject each force the reduced tier if the trade is entered. "
        "Write the verdict and concern codes exactly as given; never write a number."),
    "SwingPMPick": (
        "The portfolio manager's (CIO's) decision memo on the one bracket the trader named: "
        "ENTER or NO_TRADE, both ordinary answers judged on the evidence; an ENTER becomes the "
        "order. There is no bracket_id: you cannot pick another bracket or change a number. "
        "Write the enum values exactly as given; never write a number."),
}
MEMO = {"decision": "NO_TRADE", "no_trade_reason": "regime", "decisive_evidence": "e",
        "objections": [], "would_be_wrong_if": "w", "thesis": "t"}
CRITIC_OK = {"verdict": "acceptable", "critique": "c"}
CATALYST_OK = {"catalyst_bias": "neutral", "flow_bias": "neutral", "narrative": "n"}
PM_NO_TRADE_OK = MEMO
PM_ENTER_REDUCED_OK = {
    "decision": "ENTER", "risk_tier": "reduced", "reduced_for": ["gap_risk"],
    "no_trade_reason": None, "decisive_evidence": "e", "objections": [],
    "would_be_wrong_if": "w", "thesis": "t"}


def _schemas():
    return [setup_pick_schema(MENU), trader_pick_schema(MENU), SwingCatalystPick,
            SwingCriticPick, SwingPMPick]


def _tool(schema) -> dict:
    return convert_to_openai_tool(schema)["function"]


def _props(schema) -> dict:
    return _tool(schema)["parameters"]["properties"]


def _trade(**fields):
    return trader_pick_schema(MENU).model_validate(
        {"decision": "PROPOSE", "bracket_id": "B1", "rationale": "r", **fields})


def test_static_schema_fields():
    assert list(SwingCatalystPick.model_fields) == ["catalyst_bias", "flow_bias", "narrative"]
    assert list(SwingCriticPick.model_fields) == ["verdict", "concern_codes", "critique"]
    assert list(SwingPMPick.model_fields) == [
        "decision", "risk_tier", "reduced_for", "no_trade_reason", "decisive_evidence",
        "objections", "would_be_wrong_if", "thesis"]
    assert "bracket_id" not in SwingPMPick.model_fields
    pm = SwingPMPick.model_validate(MEMO)
    assert (pm.risk_tier, pm.reduced_for, pm.no_trade_reason, pm.objections) == (
        "standard", [], "regime", [])
    critic = SwingCriticPick.model_validate({"verdict": "acceptable", "critique": "c"})
    assert critic.concern_codes == []


def test_per_run_literal_is_this_menu():
    trader, setup = trader_pick_schema(MENU), setup_pick_schema(MENU)
    assert (trader.__name__, setup.__name__) == ("SwingTraderPick", "SwingSetupPick")
    assert (_tool(trader)["name"], _tool(setup)["name"]) == ("SwingTraderPick", "SwingSetupPick")
    props = _props(trader)
    assert props["bracket_id"] == {"enum": ["B1", "B2"], "type": "string"}
    assert _tool(trader)["parameters"]["required"] == ["decision", "bracket_id", "rationale"]
    props = _props(setup)
    assert props["preferred_bracket_id"] == {
        "anyOf": [{"enum": ["B1", "B2"], "type": "string"}, {"type": "null"}], "default": None}
    assert _tool(setup)["parameters"]["required"] == ["overall_grade", "narrative"]
    three = _props(trader_pick_schema(("B1", "B2", "B3")))
    assert three["bracket_id"] == {"enum": ["B1", "B2", "B3"], "type": "string"}


def test_ids_are_normalized_or_refused():
    assert _trade(bracket_id=" b2 ").bracket_id == "B2"
    for placeholder in ("none", "", "N/A", " null ", "-"):
        with pytest.raises(ValidationError):
            _trade(bracket_id=placeholder)
    with pytest.raises(ValidationError):
        _trade(bracket_id=None)
    assert _trade().bracket_id == "B1"
    for bad in ("PB1.B2", "B7", "B3", 1):
        with pytest.raises(ValidationError):
            _trade(bracket_id=bad)
    setup = setup_pick_schema(MENU)
    assert setup.model_validate({"overall_grade": "B", "preferred_bracket_id": "b1",
                                 "narrative": "n"}).preferred_bracket_id == "B1"
    with pytest.raises(ValidationError):
        setup.model_validate({"overall_grade": "B", "preferred_bracket_id": "B5",
                              "narrative": "n"})
    assert (normalize_id(" b2 "), normalize_id("nil"), normalize_id(3)) == ("B2", None, 3)


def test_enum_literals_come_from_contract_tuples():
    setup, trader = _props(setup_pick_schema(MENU)), _props(trader_pick_schema(MENU))
    catalyst, critic, pm = _props(SwingCatalystPick), _props(SwingCriticPick), _props(SwingPMPick)
    assert setup["overall_grade"] == {"enum": list(C.SETUP_GRADES), "type": "string"}
    assert catalyst["catalyst_bias"]["enum"] == list(C.CATALYST_BIASES)
    assert catalyst["flow_bias"]["enum"] == list(C.FLOW_BIASES)
    assert trader["decision"]["enum"] == list(C.TRADER_DECISIONS)
    assert critic["verdict"]["enum"] == list(C.CRITIC_VERDICTS)
    assert pm["decision"]["enum"] == list(C.PM_DECISIONS)
    assert pm["risk_tier"] == {"default": "standard", "enum": list(C.RISK_TIERS),
                               "type": "string"}
    assert trader["no_trade_reason"]["anyOf"][0]["enum"] == list(C.PASS_REASONS)
    assert pm["no_trade_reason"]["anyOf"][0]["enum"] == list(C.PASS_REASONS)
    assert pm["reduced_for"]["items"]["enum"] == list(C.REDUCED_FOR_CODES)
    assert pm["objections"]["items"]["properties"]["source"]["enum"] == list(C.OBJECTION_SOURCES)
    assert critic["concern_codes"] == {
        "items": {"enum": list(C.CRITIC_CONCERN_CODES), "type": "string"}, "type": "array"}
    schema = setup_pick_schema(MENU)
    assert schema.model_validate({"overall_grade": " no_setup ", "narrative": "n"}).overall_grade \
        == "no_setup"
    with pytest.raises(ValidationError):
        schema.model_validate({"overall_grade": "none", "narrative": "n"})


def test_lenient_concerns_and_reasons():
    def critic(codes):
        return SwingCriticPick.model_validate(
            {"verdict": "reduce_risk", "concern_codes": codes, "critique": "c"}).concern_codes

    assert critic(None) == []
    assert critic(["GAP_RISK", "weird", "gap_risk"]) == ["gap_risk", "other"]
    assert critic("Liquidity") == ["other"]
    assert critic(["none", "event_risk", 7]) == ["event_risk", "other"]
    assert _trade(decision="NO_TRADE", no_trade_reason=" Weak_Setup ").no_trade_reason \
        == "weak_setup"
    assert _trade(decision="NO_TRADE", no_trade_reason="nonsense").no_trade_reason == "other"
    assert _trade(decision="NO_TRADE", no_trade_reason="none").no_trade_reason is None
    assert SwingPMPick.model_validate({"decision": "NO_TRADE", "no_trade_reason": "REGIME",
                                       "decisive_evidence": "e", "objections": [],
                                       "would_be_wrong_if": "w", "thesis": "t"}
                                      ).no_trade_reason == "regime"
    assert (lenient_reason(None), lenient_reason(5), lenient_concerns(())) == (None, "other", [])
    assert C.PASS_REASONS[-1] == C.CONCERN_CODES[-1] == OTHER_REASON == OTHER_CONCERN == "other"
    assert C.CRITIC_CONCERN_CODES[-1] == "other"


def test_tool_descriptions_name_no_trade_and_the_id_rule():
    for schema in _schemas():
        tool = _tool(schema)
        description = tool["description"]
        assert description, tool["name"]
        assert " ".join(description.split()) == DESCRIPTIONS[tool["name"]], tool["name"]
        assert "NO_TRADE" in description and "exactly as" in description, tool["name"]
        assert "default" not in description.lower(), tool["name"]


def _leaf_types(annotation) -> set:
    found = {annotation}
    for arg in typing.get_args(annotation):
        found |= _leaf_types(arg)
    return found


def test_no_numeric_field():
    for schema in _schemas():
        assert len(schema.model_fields) <= (8 if schema is SwingPMPick else 4), schema.__name__
        for name, info in schema.model_fields.items():
            leaves = _leaf_types(info.annotation)
            assert not leaves & {int, float, decimal.Decimal, bool}, (schema.__name__, name)
            assert not any(isinstance(t, type) and issubclass(t, (int, float, decimal.Decimal))
                           for t in leaves), (schema.__name__, name)
        for name, prop in _tool(schema)["parameters"]["properties"].items():
            assert prop.get("type") not in ("number", "integer", "object"), schema.__name__
            if prop.get("type") == "array" and "properties" in prop.get("items", {}):
                assert (schema, name) == (SwingPMPick, "objections")
                assert {p.get("type") for p in prop["items"]["properties"].values()} == {
                    "string"}


def test_extra_keys_are_ignored():
    pick = SwingCriticPick.model_validate({"verdict": "acceptable", "critique": "x", "stop": 1})
    assert pick.model_dump() == {"verdict": "acceptable", "concern_codes": [], "critique": "x"}
    pm = SwingPMPick.model_validate({**MEMO, "bracket_id": "B2"})
    assert "bracket_id" not in pm.model_dump()


def test_bad_menus_raise():
    for bad in ((), ("B1", "B1"), ("B9",), ("b1",), "B1"):
        with pytest.raises(ValueError):
            trader_pick_schema(bad)
        with pytest.raises(ValueError):
            setup_pick_schema(bad)


_FOLD_CASES = {
    "setup": (lambda: setup_pick_schema(MENU), {"overall_grade": "B", "narrative": "n"}),
    "trader": (lambda: trader_pick_schema(MENU),
               {"decision": "PROPOSE", "bracket_id": "B1", "rationale": "r"}),
    "critic": (lambda: SwingCriticPick, CRITIC_OK),
    "catalyst": (lambda: SwingCatalystPick, CATALYST_OK),
    "pm": (lambda: SwingPMPick, PM_NO_TRADE_OK),
    "pm_enter": (lambda: SwingPMPick, PM_ENTER_REDUCED_OK),
}


@pytest.mark.parametrize("schema_field, raw, folded", [
    (("critic", "verdict"), "Reduce_Risk", "reduce_risk"),
    (("critic", "verdict"), " reduce risk ", "reduce_risk"),
    (("critic", "verdict"), "reduce-risk", "reduce_risk"),
    (("trader", "decision"), "no-trade", "NO_TRADE"),
    (("trader", "decision"), "propose", "PROPOSE"),
    (("setup", "overall_grade"), "a", "A"),
    (("setup", "overall_grade"), "No Setup", "no_setup"),
    (("setup", "overall_grade"), "NO_SETUP", "no_setup"),
    (("catalyst", "catalyst_bias"), "Binary-Risk", "binary_risk"),
    (("pm", "decision"), "enter", "ENTER"),
    (("pm_enter", "risk_tier"), "Reduced", "reduced"),
])
def test_enum_spelling_folds_to_the_vocabulary(schema_field, raw, folded):
    role, field = schema_field
    build, payload = _FOLD_CASES[role]
    pick = build().model_validate({**payload, field: raw})
    assert getattr(pick, field) == folded


def test_enum_folding_reaches_the_flow_bias():
    pick = SwingCatalystPick.model_validate({**CATALYST_OK, "flow_bias": "Accumulation "})
    assert pick.flow_bias == "accumulation"


@pytest.mark.parametrize("raw", ["감축", "n/a", "reduce", "acceptable reject", "reduce__risk!"])
def test_enum_folding_never_translates(raw):
    with pytest.raises(ValidationError) as exc:
        SwingCriticPick.model_validate({**CRITIC_OK, "verdict": raw})
    assert [(e["loc"], e["type"]) for e in exc.value.errors()] == [(("verdict",), "literal_error")]


def test_fold_token_unit():
    allowed = ("A", "no_setup")
    assert fold_token(" No-Setup ", allowed) == "no_setup"
    assert fold_token("a", allowed) == "A"
    assert fold_token(" zzz ", allowed) == "zzz"
    assert fold_token(3, allowed) == 3
    assert fold_token(None, allowed) is None


def test_pm_moot_no_trade_uses_the_same_fold():
    pick = SwingPMPick.model_validate({**PM_NO_TRADE_OK, "decision": "no-trade",
                                       "risk_tier": "bogus", "reduced_for": ["x"]})
    assert pick.decision == "NO_TRADE" and pick.risk_tier == C.TIER_STANDARD
    assert pick.reduced_for == []
