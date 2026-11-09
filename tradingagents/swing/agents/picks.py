"""Pick schemas of the swing LLM nodes (spec §5.2, §4.1; rulings R-29, R-54).

A pick carries no number: the model chooses an enum value or one of this run's bracket ids, and
code computes every price, size and date. Ids are strict -- a per-run ``Literal`` of the menu,
after strip/upper and placeholder -> ``None`` -- so an id outside the menu fails validation (a
``SCHEMA_INVALID`` miss, never a plan built from another bracket); reasons and concern codes are
lenient (case-folded, unknown -> ``"other"``), since a typo there must not cost the answer.
The CIO memo (``SwingPMPick``, design §5.6) is lenient in spelling only: an objection's source
is the role its words name and a ``reduced_for`` code is read through ``enum_token``, but a
source that names no role, or on an ENTER a risk outside ``REDUCED_FOR_CODES``, fails; a
NO_TRADE's tier and ``reduced_for`` are moot and normalized before validation (ruling P-12).

The class docstrings are the tool descriptions the model reads: each names NO_TRADE as an
ordinary, valid outcome and states the exact-id rule; none calls NO_TRADE the default (that
phrase lives only in the Skeptic's prompt, spec §4.1 over §5.2, ruling R-54). Every enum
``Literal`` is built from a contract tuple (vocabulary rule 2). The per-run schemas pass
``__doc__`` to ``create_model``: a base docstring is not inherited as the description.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args, get_origin

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    create_model,
    field_validator,
    model_validator,
)

from tradingagents.swing import contract as C

PLACEHOLDERS = frozenset({"", "NONE", "NULL", "N/A", "NA", "NIL", "-"})
OTHER_REASON = C.PASS_REASONS[-1]
OTHER_CONCERN = C.CRITIC_CONCERN_CODES[-1]
PassReason = Literal[C.PASS_REASONS]
ConcernCode = Literal[C.CRITIC_CONCERN_CODES]

SETUP_PICK_DOC = (
    "The setup analyst's grade of this run's code-built setups. no_setup (nothing tradeable) is "
    "an ordinary answer, judged on the same evidence as a grade: a NO_TRADE recommendation the "
    "portfolio manager weighs, not the end of the run. preferred_bracket_id is one of this "
    "run's bracket ids written exactly as in the table, or null. Never write a number."
)
TRADER_PICK_DOC = (
    "The trader's recommendation: PROPOSE or NO_TRADE, both ordinary answers judged on the same "
    "evidence, and always one bracket id from this run's table (the bracket to place, or the "
    "one you would place if the desk traded). Write bracket_id exactly as in the table and "
    "no_trade_reason from the fixed list (NO_TRADE only). Never write a number."
)


def normalize_id(value: Any) -> Any:
    """A string id stripped and upper-cased; a placeholder is ``None``; other types unchanged."""
    if not isinstance(value, str):
        return value
    text = value.strip().upper()
    return None if text in PLACEHOLDERS else text


def enum_token(text: str) -> str:
    """``text`` stripped and case-folded, each run of spaces and hyphens one underscore
    (``" Gap-risk "`` -> ``"gap_risk"``): the one spelling rule of the memo's enum words."""
    return re.sub(r"[\s-]+", "_", text.strip().casefold())


def fold_token(value: Any, allowed: Sequence[str]) -> Any:
    """``value`` read as one of ``allowed``: a string is stripped, each run of spaces and
    hyphens becomes one underscore and the result is compared case-insensitively; a match is the
    canonical allowed value, anything else the stripped string (the ``Literal`` then fails).
    It never translates; a non-string is returned as is."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    key = re.sub(r"[\s-]+", "_", text).casefold()
    for candidate in allowed:
        if key == candidate.casefold():
            return candidate
    return text


def _literal_values(annotation: Any) -> tuple[str, ...]:
    """The values of the ``Literal`` in ``annotation``, an ``Optional``/``Union`` unwrapped."""
    if get_origin(annotation) is Literal:
        return tuple(get_args(annotation))
    values: tuple[str, ...] = ()
    for arg in get_args(annotation):
        values += _literal_values(arg)
    return values


def _non_blank(value: Any) -> Any:
    """A string stripped; a blank one is a validation error; other types unchanged."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        raise ValueError("must not be blank")
    return text


def lenient_reason(value: Any) -> Any:
    """``None``/placeholder -> ``None``; a known reason case-folded; anything else ``"other"``."""
    if value is None:
        return None
    if not isinstance(value, str):
        return OTHER_REASON
    text = value.strip().lower()
    if text.upper() in PLACEHOLDERS:
        return None
    return text if text in C.PASS_REASONS else OTHER_REASON


def lenient_concerns(value: Any) -> list[str]:
    """``None`` -> ``[]``; a single string is a list of one; each code case-folded, a
    placeholder dropped, an unknown code (a Critic code removed from ``CRITIC_CONCERN_CODES``
    included) ``"other"``; de-duplicated in order."""
    if value is None:
        return []
    items = list(value) if isinstance(value, (list, tuple)) else [value]
    codes: list[str] = []
    for item in items:
        text = item.strip().lower() if isinstance(item, str) else None
        if text is not None and text.upper() in PLACEHOLDERS:
            continue
        code = text if text in C.CRITIC_CONCERN_CODES else OTHER_CONCERN
        if code not in codes:
            codes.append(code)
    return codes


class _IdNormalizer(BaseModel):
    """Shared before-validators of every pick (fields a schema lacks are skipped)."""

    model_config = ConfigDict(extra="ignore")

    @field_validator("preferred_bracket_id", "bracket_id", mode="before", check_fields=False)
    @classmethod
    def _normalize_ids(cls, value: Any) -> Any:
        return normalize_id(value)

    @field_validator("overall_grade", "decision", "verdict", "risk_tier", "catalyst_bias",
                     "flow_bias", mode="before", check_fields=False)
    @classmethod
    def _fold_enums(cls, value: Any, info: ValidationInfo) -> Any:
        """The value in the field's own ``Literal`` vocabulary, case, space and hyphen spelling
        folded (the per-run schemas included); never translated."""
        allowed = _literal_values(cls.model_fields[info.field_name].annotation)
        return fold_token(value, allowed)

    @field_validator("no_trade_reason", mode="before", check_fields=False)
    @classmethod
    def _lenient_reason(cls, value: Any) -> Any:
        return lenient_reason(value)

    @field_validator("concern_codes", mode="before", check_fields=False)
    @classmethod
    def _lenient_concerns(cls, value: Any) -> list[str]:
        return lenient_concerns(value)


class SwingCatalystPick(_IdNormalizer):
    """The catalyst and flow read for a 2-10 session long hold. It never trades by itself: it
    can neither ENTER nor force NO_TRADE. Write the enum values exactly as given; never write a
    number."""

    catalyst_bias: Literal[C.CATALYST_BIASES]
    flow_bias: Literal[C.FLOW_BIASES]
    narrative: str


class SwingCriticPick(_IdNormalizer):
    """The risk critic's verdict on the one chosen bracket, a recommendation the portfolio
    manager weighs: reject recommends NO_TRADE and needs a specific, evidenced execution risk;
    reduce_risk and reject each force the reduced tier if the trade is entered. Write the
    verdict and concern codes exactly as given; never write a number."""

    verdict: Literal[C.CRITIC_VERDICTS]
    concern_codes: list[ConcernCode] = Field(default_factory=list)
    critique: str


class SwingObjection(BaseModel):
    """One objection or recommendation the memo answers: the role it came from, the issue it
    raised and your response to it."""

    model_config = ConfigDict(extra="ignore")

    source: Literal[C.OBJECTION_SOURCES]
    issue: str
    response: str

    @field_validator("source", mode="before")
    @classmethod
    def _source_role(cls, value: Any) -> Any:
        """The first source, in ``OBJECTION_SOURCES`` order, among the text's letter tokens
        (``"Risk Critic"`` -> critic); with none the folded text stays and fails the Literal."""
        if not isinstance(value, str):
            return value
        tokens = re.findall(r"[a-z]+", value.casefold())
        named = [source for source in C.OBJECTION_SOURCES if source in tokens]
        return named[0] if named else value.strip().casefold()

    @field_validator("issue", "response", mode="before")
    @classmethod
    def _texts(cls, value: Any) -> Any:
        return _non_blank(value)


class SwingPMPick(_IdNormalizer):
    """The portfolio manager's (CIO's) decision memo on the one bracket the trader named: ENTER
    or NO_TRADE, both ordinary answers judged on the evidence; an ENTER becomes the order. There
    is no bracket_id: you cannot pick another bracket or change a number. Write the enum values
    exactly as given; never write a number."""

    decision: Literal[C.PM_DECISIONS]
    risk_tier: Literal[C.RISK_TIERS] = C.TIER_STANDARD
    reduced_for: list[Literal[C.REDUCED_FOR_CODES]] = Field(default_factory=list)
    no_trade_reason: PassReason | None = None
    decisive_evidence: str
    objections: list[SwingObjection]
    would_be_wrong_if: str
    thesis: str

    @model_validator(mode="before")
    @classmethod
    def _moot_no_trade_fields(cls, data: Any) -> Any:
        """A NO_TRADE's tier and ``reduced_for`` are moot (the validator never reads them): set
        to standard and empty before field validation, so no value there costs the memo (P-12)."""
        decision = data.get("decision") if isinstance(data, Mapping) else None
        if fold_token(decision, C.PM_DECISIONS) == C.ACTION_NO_TRADE:
            return {**data, "risk_tier": C.TIER_STANDARD, "reduced_for": []}
        return data

    @field_validator("reduced_for", mode="before")
    @classmethod
    def _reduced_for(cls, value: Any) -> Any:
        """``None`` -> ``[]``; a string is a list of one; each code through ``enum_token``, a
        placeholder dropped, de-duplicated in order; an unknown code stays and fails."""
        if value is None:
            return []
        items = list(value) if isinstance(value, (list, tuple)) else [value]
        codes: list[Any] = []
        for item in items:
            if isinstance(item, str):
                if item.strip().upper() in PLACEHOLDERS:
                    continue
                item = enum_token(item)
            if item not in codes:
                codes.append(item)
        return codes

    @field_validator("decisive_evidence", "would_be_wrong_if", "thesis", mode="before")
    @classmethod
    def _texts(cls, value: Any) -> Any:
        return _non_blank(value)

    @model_validator(mode="after")
    def _decision_rules(self) -> SwingPMPick:
        """A NO_TRADE needs its reason, and its tier and ``reduced_for`` are moot (the validator
        never reads them): standard and empty. An ENTER drops a reason, and is reduced exactly
        when it names a remaining risk."""
        if self.decision == C.ACTION_NO_TRADE:
            if self.no_trade_reason is None:
                raise ValueError("a NO_TRADE memo needs a no_trade_reason")
            self.risk_tier = C.TIER_STANDARD
            self.reduced_for = []
            return self
        self.no_trade_reason = None
        if (self.risk_tier == C.TIER_REDUCED) != bool(self.reduced_for):
            raise ValueError("an ENTER is reduced exactly when reduced_for names a risk")
        return self


def _menu(menu_ids: Sequence[str]) -> tuple[str, ...]:
    """This run's bracket ids; empty, duplicated or malformed -> ValueError (nodes fail closed)."""
    ids = tuple(menu_ids)
    if not ids:
        raise ValueError("the bracket menu is empty")
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate bracket ids in the menu: {list(ids)}")
    bad = [i for i in ids if not (isinstance(i, str) and C.BRACKET_ID_RE.fullmatch(i))]
    if bad:
        raise ValueError(f"malformed bracket ids in the menu: {bad}")
    return ids


def setup_pick_schema(menu_ids: Sequence[str]) -> type[BaseModel]:
    """``SwingSetupPick`` whose ``preferred_bracket_id`` is a ``Literal`` of this run's ids."""
    ids = _menu(menu_ids)
    return create_model(
        "SwingSetupPick",
        __doc__=SETUP_PICK_DOC,
        __base__=_IdNormalizer,
        overall_grade=(Literal[C.SETUP_GRADES], ...),
        preferred_bracket_id=(Literal[ids] | None, None),
        narrative=(str, ...),
    )


def trader_pick_schema(menu_ids: Sequence[str]) -> type[BaseModel]:
    """``SwingTraderPick`` whose required ``bracket_id`` is a ``Literal`` of this run's ids
    (a missing id or a placeholder is a validation error, R3)."""
    ids = _menu(menu_ids)
    return create_model(
        "SwingTraderPick",
        __doc__=TRADER_PICK_DOC,
        __base__=_IdNormalizer,
        decision=(Literal[C.TRADER_DECISIONS], ...),
        bracket_id=(Literal[ids], ...),
        no_trade_reason=(PassReason | None, None),
        rationale=(str, ...),
    )
