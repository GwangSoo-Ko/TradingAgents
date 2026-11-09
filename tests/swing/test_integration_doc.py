"""docs/INTEGRATION.md §1c, CLAUDE.md and CHANGELOG.md carry the frozen swing contract (spec §10).

alpha-pulse builds its parser and its book builder from §1c, so §1c must name every prefix,
rc 3 code and env name the code defines, and its canonical_json, market rule and example book
must behave exactly like the code.
"""

from __future__ import annotations

import inspect
import json
import re
import textwrap
from pathlib import Path

from tradingagents.swing import book, contract as C

REPO_ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = REPO_ROOT / "docs" / "INTEGRATION.md"
CANONICAL_CALL = ('json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, '
                  'allow_nan=False)')
SHA = "1e45d64f10a582249a15f78a1cef18ddd32d934f0f1ea6856e1709d56f2a5d90"


def _doc() -> str:
    return INTEGRATION.read_text(encoding="utf-8")


def _section_1c() -> str:
    text = _doc()
    start = text.index("\n## 1c.")
    return text[start:text.index("\n## 2.", start)]


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _code_blocks(text: str, lang: str) -> list[str]:
    return [textwrap.dedent(b) for b in re.findall(rf"```{lang}\n(.*?)```", text, flags=re.S)]


def test_integration_doc_has_section_1c():
    text = _doc()
    b, c, two = text.index("\n## 1b."), text.index("\n## 1c."), text.index("\n## 2.")
    assert b < c < two
    assert "§1b describes the long-term pipeline only; the swing pipeline is §1c" in text[b:c]
    assert "## 1c. Running `swing_main.py` and consuming its output" in text


def test_section_1c_carries_the_contract():
    s = _section_1c()
    for prefix in (*C.STDOUT_PREFIXES, *C.STDERR_PREFIXES):
        assert prefix.strip() in s, prefix
    for code in C.RC3_CODES:
        assert f"`{code}`" in s, code
    for name in C.SWING_ENV_NAMES:
        assert f"`{name}`" in s, name
    for rc in ("| 0 |", "| 1 |", "| 2 |", "| 3 |"):
        assert rc in s, rc
    assert C.KR_TICKER_RE.pattern.replace("|", "\\|") in s
    assert C.US_TICKER_RE.pattern in s
    assert CANONICAL_CALL in s
    assert re.findall(r"^### (A\d+)\. ", s, flags=re.M) == [f"A{i}" for i in range(1, 19)]


def test_documented_canonical_json_is_the_code():
    assert _squash(CANONICAL_CALL) in _squash(inspect.getsource(C.canonical_json))
    blocks = [b for b in _code_blocks(_section_1c(), "python") if "def canonical_json" in b]
    assert blocks
    for block in blocks:
        namespace = {"json": json}
        exec(block, namespace)
        for sample in ({"b": 1, "a": [1.0, "é", None]}, [True, 0.1, "\u2028"], {"x": {"z": 2}}):
            assert namespace["canonical_json"](sample) == C.canonical_json(sample)


def test_documented_example_book_parses_and_hashes():
    s = _section_1c()
    (example,) = [b for b in _code_blocks(s, "json") if '"positions"' in b]
    parsed = book.parse_book(example, required=True, now=None)
    assert parsed.position_shas == {"swp-0001": SHA}
    assert SHA in s


def test_documented_line_regexes_accept_a_skeleton_line():
    s = _section_1c()
    report_re = next(line.strip() for line in s.splitlines()
                     if line.strip().startswith("^SWING_REPORT_SAVED: "))
    sample = ("SWING_REPORT_SAVED: /srv/swing/reports/005930.KS_20260917_230000_entry/"
              "complete_report.md")
    assert re.match(report_re, sample)


def test_claude_md_mentions_swing_entry_point():
    text = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "python swing_main.py entry" in text
    assert "tradingagents/swing/" in text
    assert "pytest tests/swing tests/swing_contract" in text
    assert "### Swing pipeline (`swing_main.py`, `tradingagents/swing/`)" in text


def test_changelog_has_the_p0_entry():
    text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index("## [Unreleased]")
    unreleased = text[start:text.index("\n## [", start + 1)]
    assert "Swing pipeline P0 (contract freeze)" in unreleased
