"""The spec's prompt blocks (§4.4), read from the design document.

P2-08 … P2-12 pin every swing prompt template to its block here, so a template can change only
together with the spec. Only the placeholder spellings differ: the spec writes
``{brief_slice: header, …}`` or ``{report_or_absent(…)}`` where a template has one format name.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

SPEC_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs" / "superpowers" / "specs" / "2026-10-06-swing-pipeline-design.md"
)
FENCE = "`" * 3  # a code fence line (spelled so this file holds no fence itself)
TAIL_PLACEHOLDERS = {"{NO_EXTERNAL_TOOLS}": "{no_external_tools}", "{ID_RULE}": "{id_rule}"}


def spec_block(heading: str, index: int = 0) -> str:
    """The ``index``-th fenced block after the line ``heading``, fence lines excluded."""
    lines = SPEC_PATH.read_text(encoding="utf-8").splitlines()
    start = lines.index(heading)
    fences = [i for i in range(start + 1, len(lines)) if lines[i].startswith(FENCE)]
    first, last = fences[2 * index], fences[2 * index + 1]
    return "\n".join(lines[first + 1:last])


def spec_template(heading: str, replacements: Mapping[str, str], index: int = 0) -> str:
    """``spec_block`` with each spelled-out placeholder renamed to the template's format name.

    Every key of ``replacements`` must occur in the block (a renamed spec placeholder fails
    here); the shared tail placeholders are renamed wherever they occur.
    """
    text = spec_block(heading, index)
    for old, new in replacements.items():
        assert old in text, f"{heading}: {old!r} is not in the spec block"
        text = text.replace(old, new)
    for old, new in TAIL_PLACEHOLDERS.items():
        text = text.replace(old, new)
    return text
