"""Code-built facts and correction texts of a structured miss (design 2026-10-22 §4).

Everything here is pure and built from pydantic's ``loc`` and ``type`` fields, the schema's own
annotations and the reply's metadata. It never reads ``input``, ``msg`` or ``ctx`` of a
validation error, so no text a model wrote can reach a ``swing_llm_log`` detail, the store, a
stderr line or the re-ask correction. ``llm.py`` imports this module (it re-exports
``schema_tool_calls``), so this module never imports ``llm.py``.
"""

from __future__ import annotations

import re
import types
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ValidationError

ERRORS_MAX = 8
MODEL_LOC = "_model"
_STOP_REASON_RE = re.compile(r"[a-z_]{1,32}")
_LOC_PART_UNSAFE = re.compile(r"[^A-Za-z0-9_]")
_TYPE_UNSAFE = re.compile(r"[^a-z_]")

_LITERAL_ERROR = "literal_error"
_MISSING = "missing"
_STRING_TYPE = "string_type"
_LIST_TYPE = "list_type"

_MODEL_RULE_TEXT = ("The fields together break a rule stated in your instructions; check them "
                    "against it.")


def schema_tool_calls(raw: Any, schema: type[BaseModel]) -> int:
    """How many calls of ``schema``'s tool (the name the auto-tool path binds) ``raw`` carries."""
    name = convert_to_openai_tool(schema)["function"]["name"]
    calls = getattr(raw, "tool_calls", None) or []
    return sum(1 for call in calls if isinstance(call, Mapping) and call.get("name") == name)


def _safe_loc(loc: Sequence[Any]) -> str:
    parts = (_LOC_PART_UNSAFE.sub("", str(part)) for part in loc)
    return ".".join(part for part in parts if part) or MODEL_LOC


def _safe_type(kind: Any) -> str:
    return _TYPE_UNSAFE.sub("", str(kind))


def _distinct(exc: ValidationError) -> list[tuple[str, str, tuple]]:
    """``(safe loc, safe type, raw loc)`` of each error, in order, a repeated loc:type dropped."""
    seen: set[str] = set()
    found: list[tuple[str, str, tuple]] = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        loc = tuple(error.get("loc") or ())
        entry = (_safe_loc(loc), _safe_type(error.get("type")), loc)
        key = f"{entry[0]}:{entry[1]}"
        if key not in seen:
            seen.add(key)
            found.append(entry)
    return found


def validation_errors(exc: ValidationError, *, limit: int = ERRORS_MAX) -> list[str]:
    """``loc:type`` of each distinct error in order, at most ``limit``; nothing else of the error."""
    return [f"{loc}:{kind}" for loc, kind, _ in _distinct(exc)][:limit]


def reply_facts(raw: Any, schema: type[BaseModel]) -> dict:
    """What a reply shows without its text: how many calls of the schema tool it carries, its
    stop reason (only a short lowercase word) and its output token count (only an int)."""
    metadata = getattr(raw, "response_metadata", None)
    stop = metadata.get("stop_reason") if isinstance(metadata, Mapping) else None
    if not (isinstance(stop, str) and _STOP_REASON_RE.fullmatch(stop)):
        stop = None
    usage = getattr(raw, "usage_metadata", None)
    tokens = usage.get("output_tokens") if isinstance(usage, Mapping) else None
    if isinstance(tokens, bool) or not isinstance(tokens, int):
        tokens = None
    return {"schema_calls": schema_tool_calls(raw, schema), "stop_reason": stop,
            "output_tokens": tokens}


def _members(annotation: Any) -> list[Any]:
    """The annotation's alternatives: an ``Annotated`` unwrapped, a union split."""
    if get_origin(annotation) is Annotated:
        return _members(get_args(annotation)[0])
    if get_origin(annotation) in (Union, types.UnionType):
        return [member for arg in get_args(annotation) for member in _members(arg)]
    return [annotation]


def _step(annotation: Any, part: Any) -> Any:
    """The annotation one ``loc`` part further in (a model field, a list item), else the same
    annotation: a part that names nothing in the schema is a union tag."""
    for member in _members(annotation):
        if isinstance(part, int) and get_origin(member) in (list, set, tuple, frozenset):
            args = get_args(member)
            if args:
                return args[0]
        if isinstance(part, str) and isinstance(member, type) and issubclass(member, BaseModel):
            field = member.model_fields.get(part)
            if field is not None:
                return field.annotation
    return annotation


def _allowed(annotation: Any) -> list[str]:
    """The values of the ``Literal`` in ``annotation``, through ``Optional`` and list items."""
    values: list[str] = []
    for member in _members(annotation):
        if get_origin(member) is Literal:
            values += [str(value) for value in get_args(member)]
        elif get_origin(member) in (list, set, tuple, frozenset):
            for arg in get_args(member):
                values += _allowed(arg)
    return list(dict.fromkeys(values))


def _sentence(schema: type[BaseModel], loc: str, kind: str, raw_loc: tuple) -> str:
    if loc == MODEL_LOC:
        return _MODEL_RULE_TEXT
    if kind == _LITERAL_ERROR:
        annotation: Any = schema
        for part in raw_loc:
            annotation = _step(annotation, part)
        values = _allowed(annotation) if annotation is not schema else []
        if values:
            return f"`{loc}` must be one of: {', '.join(f'`{v}`' for v in values)}."
        return f"`{loc}` must be one of the values the tool schema lists."
    if kind == _MISSING:
        return f"`{loc}` is required."
    if kind == _STRING_TYPE:
        return f"`{loc}` must be a single string."
    if kind == _LIST_TYPE:
        return f"`{loc}` must be a list."
    return f"`{loc}` does not match the tool schema."


def validation_correction(schema: type[BaseModel], exc: ValidationError, *, name: str) -> str:
    """The English re-ask text for a call that failed validation: one sentence per distinct
    ``loc`` in error order, built from the schema and the error's ``loc`` and ``type`` only."""
    sentences: list[str] = []
    seen: set[str] = set()
    for loc, kind, raw_loc in _distinct(exc):
        if loc not in seen:
            seen.add(loc)
            sentences.append(_sentence(schema, loc, kind, raw_loc))
    body = " ".join(sentences[:ERRORS_MAX])
    return (f"Your previous answer through the `{name}` tool was not valid. {body} "
            f"Call the `{name}` tool once more with your complete corrected answer.")


def memo_correction(gaps: Sequence[str], *, name: str) -> str:
    """The re-ask text for a memo that skips required objections: the sources only, no decision
    named and nothing said about keeping or changing one."""
    named = ", ".join(f"`{gap}`" for gap in gaps)
    return (f"Your memo does not answer these required objections: {named}. Add one objection "
            f"for each, then call the `{name}` tool once more with your complete answer.")
