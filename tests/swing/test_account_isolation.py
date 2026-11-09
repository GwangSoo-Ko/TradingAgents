"""Account isolation (spec §2.6, I7): under ``tradingagents/swing/agents`` only the PM module
reads the swing book, nothing reads the swing position (P4), and the sleeve block is built in
the PM module alone. Comments and docstrings may name the keys; code may not."""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / "tradingagents" / "swing" / "agents"
# f-string text is FSTRING_MIDDLE from Python 3.12 on (a STRING token before)
SCANNED_TOKENS = tuple(
    kind for kind in (tokenize.NAME, tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", None))
    if kind is not None
)


def _docstring_lines(tree: ast.Module) -> set[int]:
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                lines.update(range(first.lineno, first.end_lineno + 1))
    return lines


def token_hits(path: Path, token: str) -> list[int]:
    """Lines whose NAME or STRING tokens contain ``token``; comments and docstrings are skipped."""
    source = path.read_text(encoding="utf-8")
    docstrings = _docstring_lines(ast.parse(source))
    return [
        tok.start[0]
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type in SCANNED_TOKENS and token in tok.string and tok.start[0] not in docstrings
    ]


def _agent_files() -> list[Path]:
    return sorted(p for p in AGENTS_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def test_scanner_ignores_comments_and_docstrings(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""Module doc naming swing_book."""\n\n\n'
        "def sleeve(state):\n"
        '    """The swing_book sleeve."""\n'
        "    # swing_book is read by the PM only\n"
        "    return state\n",
        encoding="utf-8",
    )
    assert token_hits(sample, "swing_book") == []
    sample.write_text(
        'def sleeve(state):\n    """Doc."""\n    return state["swing_book"]\n', encoding="utf-8"
    )
    assert token_hits(sample, "swing_book") == [3]
    sample.write_text('def label(x):\n    return f"swing_book {x}"\n', encoding="utf-8")
    assert token_hits(sample, "swing_book") == [2]


def test_swing_book_only_in_the_pm_module():
    files = _agent_files()
    assert {"portfolio_manager.py", "prompts.py", "trader.py"} <= {p.name for p in files}
    readers = {p.relative_to(AGENTS_DIR).as_posix() for p in files if token_hits(p, "swing_book")}
    assert readers == {"portfolio_manager.py"}
    assert [p.name for p in files if token_hits(p, "swing_position")] == []


def test_sleeve_block_builder_lives_in_the_pm_module():
    definers = [
        p.relative_to(AGENTS_DIR).as_posix()
        for p in _agent_files()
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == "build_swing_sleeve_block"
    ]
    assert definers == ["portfolio_manager.py"]


# --- dynamic part (P2-21; spec §2.6, §7.1 I7, §7.2(3) "프롬프트 sentinel") ---------------------
# A standard KR entry runs through runner.main with the in-process scripted model; the tests read
# every prompt the fake recorded. The helpers import inside their bodies so this block leaves the
# module imports of the static part above unchanged.

SENTINEL = {"held_qty": 987654, "avg_price": 13579.25, "cash": 24680135, "total_nav": 97531864,
            "founding_thesis": {"rating": "SENTINEL_RATING"}}
SENTINEL_NEEDLES = ("987654", "13579", "24680135", "97531864", "SENTINEL_RATING")
SLEEVE_NEEDLES = ("**SWING SLEEVE**", "120 bps of sleeve")


def _run_standard_kr_entry(tmp_path, capfd, monkeypatch, **extra_env):
    """One standard ``entry 005930.KS 20260917`` (LIVE off, every role scripted to ENTER, the
    offline fixtures) through ``runner.main``; returns the fake's ``LLMBook``."""
    from tests.swing._book_samples import book_json
    from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
    from tests.swing._fakes import offline_fetchers
    from tests.swing._runner_helpers import fixed_clock, run, swing_environ
    from tradingagents.swing.quant import builder

    monkeypatch.setattr(builder, "default_fetchers", lambda: offline_fetchers())
    llm_book = install_fake_llm(monkeypatch, ENTER_ROLES)
    rc, lines, err = run(capfd, ["entry", "005930.KS", "20260917"],
                         swing_environ(tmp_path, book=book_json(), **extra_env), fixed_clock())
    assert rc == 0, err
    assert lines[0] == "SWING_DECISION: NO_TRADE"  # the ENTRY_DISABLED shadow of an approved ENTER
    assert set(llm_book.roles_called()) == set(ENTER_ROLES)  # every role ran, the PM included
    return llm_book


def _prompt_text(call) -> str:
    return "\n".join(str(content) for _kind, content in call["messages"])


def test_long_term_account_sentinel_never_reaches_a_prompt(tmp_path, capfd, monkeypatch):
    """I7: the long-term account snapshot, set in the process environment and in the caller
    snapshot, reaches no prompt of the run (the reused sentiment node's included). Breaks if a
    swing prompt builder reads TRADINGAGENTS_POSITION_CONTEXT or the long-term position block."""
    import json

    raw = json.dumps(SENTINEL)
    monkeypatch.setenv("TRADINGAGENTS_POSITION_CONTEXT", raw)
    llm_book = _run_standard_kr_entry(tmp_path, capfd, monkeypatch,
                                      TRADINGAGENTS_POSITION_CONTEXT=raw)
    assert llm_book.calls
    leaks = sorted({(call["role"], needle) for call in llm_book.calls
                    for needle in SENTINEL_NEEDLES if needle in _prompt_text(call)})
    assert leaks == []


def test_sleeve_block_only_in_the_pm_prompt(tmp_path, capfd, monkeypatch):
    """§2.6: the swing sleeve block is built for the Portfolio Manager only. Breaks if another
    role's prompt carries it, or if the PM's prompt loses it."""
    from tradingagents.swing import contract as C

    llm_book = _run_standard_kr_entry(tmp_path, capfd, monkeypatch)
    holders = sorted({call["role"] for call in llm_book.calls
                      for needle in SLEEVE_NEEDLES if needle in _prompt_text(call)})
    assert holders == [C.ROLE_PM]
    pm_calls = [call for call in llm_book.calls if call["role"] == C.ROLE_PM]
    assert pm_calls
    assert all(needle in _prompt_text(call) for call in pm_calls for needle in SLEEVE_NEEDLES)
