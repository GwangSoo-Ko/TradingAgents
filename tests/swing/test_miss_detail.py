"""P4B3-02: the code-built facts and correction texts of a structured miss (design §4)."""

from __future__ import annotations

import collections.abc
from typing import Any, get_args, get_origin

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel, ValidationError

from tradingagents.swing.agents import llm
from tradingagents.swing.agents.miss_detail import (
    ERRORS_MAX,
    MODEL_LOC,
    memo_correction,
    reply_facts,
    schema_tool_calls,
    validation_correction,
    validation_errors,
)
from tradingagents.swing.agents.picks import (
    SwingCatalystPick,
    SwingCriticPick,
    SwingPMPick,
    setup_pick_schema,
    trader_pick_schema,
)

SENTINEL = "ZQX_SENTINEL_7731"
MENU = ("B1", "B2")
CRITIC_OK = {"verdict": "acceptable", "critique": "c"}
CATALYST_OK = {"catalyst_bias": "neutral", "flow_bias": "neutral", "narrative": "n"}
SETUP_OK = {"overall_grade": "B", "narrative": "n"}
TRADER_OK = {"decision": "PROPOSE", "bracket_id": "B1", "rationale": "r"}
PM_OK = {"decision": "NO_TRADE", "no_trade_reason": "regime", "decisive_evidence": "e",
         "objections": [], "would_be_wrong_if": "w", "thesis": "t"}
PM_BAD_SOURCE = {**PM_OK, "objections": [{"source": SENTINEL, "issue": "i", "response": "r"}]}
# an ENTER whose tier and reduced_for disagree: only the model-level rule rejects it
PM_BREAKS_DECISION_RULES = {**PM_OK, "decision": "ENTER", "risk_tier": "reduced",
                            "reduced_for": [], "no_trade_reason": None}


def _err(schema: type[BaseModel], payload: dict) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        schema.model_validate(payload)
    return caught.value


def _call(schema: type[BaseModel], args: dict) -> dict:
    return {"name": schema.__name__, "args": args, "id": "toolu_1", "type": "tool_call"}


def test_validation_errors_are_loc_and_type_only():
    e = _err(SwingCriticPick, {**CRITIC_OK, "verdict": SENTINEL})
    assert validation_errors(e) == ["verdict:literal_error"]
    assert validation_errors(_err(SwingCriticPick, {"verdict": "reject"})) == ["critique:missing"]


def test_nested_and_model_level_errors():
    assert "objections.0.source:literal_error" in validation_errors(_err(SwingPMPick, PM_BAD_SOURCE))
    assert "_model:value_error" in validation_errors(
        _err(SwingPMPick, PM_BREAKS_DECISION_RULES))
    assert MODEL_LOC == "_model"


def test_errors_are_capped_and_deduplicated():
    lines = [{"type": "missing", "loc": (f"field_{i}",), "input": {}} for i in range(12)]
    e = ValidationError.from_exception_data("Wide", lines)
    assert validation_errors(e) == [f"field_{i}:missing" for i in range(ERRORS_MAX)]
    assert validation_errors(e, limit=3) == ["field_0:missing", "field_1:missing",
                                             "field_2:missing"]
    repeats = ValidationError.from_exception_data("Wide", [
        {"type": "missing", "loc": ("a",), "input": {}},
        {"type": "missing", "loc": ("a",), "input": {}},
        {"type": "string_type", "loc": ("a",), "input": 1},
        {"type": "missing", "loc": ("b",), "input": {}},
    ])
    assert validation_errors(repeats) == ["a:missing", "a:string_type", "b:missing"]


def test_loc_and_type_keep_only_safe_characters():
    e = ValidationError.from_exception_data("Wide", [
        {"type": "missing", "loc": ("a b/c", 3, "d-e"), "input": {}},
        {"type": "missing", "loc": (), "input": {}},
    ])
    assert validation_errors(e) == ["abc.3.de:missing", "_model:missing"]


def test_reply_facts_reads_calls_stop_and_tokens():
    raw = AIMessage("", tool_calls=[_call(SwingCriticPick, {}), _call(SwingCriticPick, {})],
                    response_metadata={"stop_reason": "tool_use"},
                    usage_metadata={"input_tokens": 1, "output_tokens": 42, "total_tokens": 43})
    assert reply_facts(raw, SwingCriticPick) == {
        "schema_calls": 2, "stop_reason": "tool_use", "output_tokens": 42}
    assert reply_facts(AIMessage("x"), SwingCriticPick) == {
        "schema_calls": 0, "stop_reason": None, "output_tokens": None}


def test_reply_facts_refuses_unsafe_values():
    raw = AIMessage("", response_metadata={"stop_reason": SENTINEL},
                    usage_metadata={"input_tokens": 1, "output_tokens": 2, "total_tokens": 3})
    assert reply_facts(raw, SwingCriticPick)["stop_reason"] is None
    raw = AIMessage("", response_metadata={"stop_reason": "x" * 33})
    assert reply_facts(raw, SwingCriticPick)["stop_reason"] is None
    assert reply_facts(None, SwingCriticPick) == {
        "schema_calls": 0, "stop_reason": None, "output_tokens": None}
    assert reply_facts("not a message", SwingCriticPick)["schema_calls"] == 0


def test_schema_tool_calls_moved_here_and_stays_exported_from_llm():
    assert llm.schema_tool_calls is schema_tool_calls
    raw = AIMessage("", tool_calls=[_call(SwingCriticPick, {}), _call(SwingCatalystPick, {})])
    assert schema_tool_calls(raw, SwingCriticPick) == 1
    assert schema_tool_calls(None, SwingCriticPick) == 0


def test_validation_correction_lists_allowed_values():
    text = validation_correction(SwingCriticPick, _err(SwingCriticPick, {**CRITIC_OK, "verdict": "x"}),
                                 name="SwingCriticPick")
    assert text.startswith("Your previous answer through the `SwingCriticPick` tool was not valid.")
    assert "`verdict` must be one of: `acceptable`, `reduce_risk`, `reject`." in text
    assert text.endswith("Call the `SwingCriticPick` tool once more with your complete corrected answer.")


def test_correction_resolves_values_through_nesting_lists_and_optionals():
    text = validation_correction(SwingPMPick, _err(SwingPMPick, PM_BAD_SOURCE), name="SwingPMPick")
    assert "`objections.0.source` must be one of: `advocate`, `skeptic`" in text
    reduced = {**PM_OK, "decision": "ENTER", "risk_tier": "reduced", "no_trade_reason": None,
               "reduced_for": [SENTINEL]}
    text = validation_correction(SwingPMPick, _err(SwingPMPick, reduced), name="SwingPMPick")
    assert "`reduced_for.0` must be one of: `" in text
    critic = {**CRITIC_OK, "concern_codes": "gap_risk"}  # lenient: a string becomes a list
    assert SwingCriticPick.model_validate(critic).concern_codes == ["gap_risk"]
    bad_id = setup_pick_schema(MENU)
    text = validation_correction(bad_id, _err(bad_id, {**SETUP_OK, "preferred_bracket_id": "B9"}),
                                 name="SwingSetupPick")
    assert "must be one of: `B1`, `B2`." in text


def test_correction_texts_per_error_type():
    e = ValidationError.from_exception_data("Wide", [
        {"type": "missing", "loc": ("critique",), "input": {}},
        {"type": "string_type", "loc": ("critique",), "input": 1},
        {"type": "string_type", "loc": ("narrative",), "input": 1},
        {"type": "list_type", "loc": ("concern_codes",), "input": 1},
        {"type": "int_parsing", "loc": ("verdict",), "input": "x"},
        {"type": "literal_error", "loc": ("nothing_here",), "input": "x",
         "ctx": {"expected": "'a'"}},
        {"type": "value_error", "loc": (), "input": {}, "ctx": {"error": ValueError("x")}},
    ])
    text = validation_correction(SwingCriticPick, e, name="SwingCriticPick")
    assert "`critique` is required." in text
    assert "`critique` must be a single string." not in text  # one sentence per distinct loc
    assert "`narrative` must be a single string." in text
    assert "`concern_codes` must be a list." in text
    assert "`verdict` does not match the tool schema." in text
    assert "`nothing_here` must be one of the values the tool schema lists." in text
    assert "The fields together break a rule stated in your instructions; check them " \
           "against it." in text


def test_model_level_correction_is_generic():
    text = validation_correction(SwingPMPick, _err(SwingPMPick, PM_BREAKS_DECISION_RULES),
                                 name="SwingPMPick")
    assert "The fields together break a rule stated in your instructions" in text
    assert "_model" not in text


def _sentinel_cases():
    setup, trader = setup_pick_schema(MENU), trader_pick_schema(MENU)
    return [
        (setup, {**SETUP_OK, "overall_grade": SENTINEL}),
        (setup, {**SETUP_OK, "preferred_bracket_id": SENTINEL}),
        (setup, {**SETUP_OK, "narrative": [SENTINEL]}),
        (trader, {**TRADER_OK, "decision": SENTINEL}),
        (trader, {**TRADER_OK, "bracket_id": SENTINEL}),
        (trader, {**TRADER_OK, "rationale": [SENTINEL]}),
        (SwingCatalystPick, {**CATALYST_OK, "catalyst_bias": SENTINEL}),
        (SwingCatalystPick, {**CATALYST_OK, "flow_bias": SENTINEL}),
        (SwingCatalystPick, {**CATALYST_OK, "narrative": [SENTINEL]}),
        (SwingCriticPick, {**CRITIC_OK, "verdict": SENTINEL}),
        (SwingCriticPick, {**CRITIC_OK, "critique": [SENTINEL]}),
        (SwingPMPick, {**PM_OK, "decision": SENTINEL}),
        (SwingPMPick, {**PM_OK, "thesis": [SENTINEL]}),
        (SwingPMPick, PM_BAD_SOURCE),
        (SwingPMPick, {**PM_OK, "objections": [{"source": "skeptic", "issue": [SENTINEL],
                                                  "response": "r"}]}),
        (SwingPMPick, {**PM_BREAKS_DECISION_RULES, "thesis": SENTINEL, "reduced_for": []}),
        (SwingPMPick, {**PM_OK, "decision": "ENTER", "risk_tier": SENTINEL,
                       "no_trade_reason": None}),
        (SwingPMPick, {**PM_OK, "decision": "ENTER", "no_trade_reason": None,
                       "reduced_for": [SENTINEL]}),
        (SwingPMPick, {**PM_OK, "decision": "NO_TRADE", "no_trade_reason": None,
                       "decisive_evidence": SENTINEL}),
    ]


def test_no_model_text_in_errors_or_corrections():
    for schema, payload in _sentinel_cases():
        e = _err(schema, payload)
        assert SENTINEL not in " ".join(validation_errors(e)), payload
        assert SENTINEL not in validation_correction(schema, e, name=schema.__name__), payload


def test_memo_correction_names_only_the_sources():
    text = memo_correction(["skeptic", "critic:gap_risk"], name="SwingPMPick")
    assert "`skeptic`, `critic:gap_risk`" in text
    assert not any(w in text for w in ("ENTER", "NO_TRADE", "keep", "change"))
    assert text == (
        "Your memo does not answer these required objections: `skeptic`, `critic:gap_risk`. "
        "Add one objection for each, then call the `SwingPMPick` tool once more with your "
        "complete answer.")


def _pick_models(annotation, seen):
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation not in seen:
            seen.append(annotation)
            for f in annotation.model_fields.values():
                _pick_models(f.annotation, seen)
        return
    for arg in get_args(annotation):
        _pick_models(arg, seen)


def _keyed(annotation):
    if annotation is Any or annotation is dict:
        return True
    if get_origin(annotation) in (dict, collections.abc.Mapping, collections.abc.MutableMapping):
        return True
    return any(_keyed(a) for a in get_args(annotation) if not isinstance(a, str))


def test_no_pick_schema_can_put_a_model_key_in_a_loc():
    """A ``loc`` part reaches the store, ``SWING_STATS``, the trace-0 stderr line and the re-ask
    text; it holds no model text only because every pick model ignores extra keys and has no
    dict, ``Mapping`` or ``Any`` field. Break: ``extra="forbid"`` or a dict field on a pick."""
    seen = []
    for schema in (SwingCatalystPick, SwingCriticPick, SwingPMPick,
                   setup_pick_schema(MENU), trader_pick_schema(MENU)):
        _pick_models(schema, seen)
    assert {m.__name__ for m in seen} == {
        "SwingCatalystPick", "SwingCriticPick", "SwingPMPick", "SwingObjection",
        "SwingSetupPick", "SwingTraderPick"}
    for model in seen:
        assert model.model_config.get("extra") == "ignore", model.__name__
        assert not [n for n, f in model.model_fields.items() if _keyed(f.annotation)], \
            model.__name__
