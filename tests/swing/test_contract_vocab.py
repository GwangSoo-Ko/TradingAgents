"""The frozen swing vocabulary (spec §5.1, §5.5, §5.7) and the two vocabulary AST rules."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tradingagents.swing import contract as C
from tradingagents.swing.reason_text import REASON_TEXT, reason_table_markdown, reason_text

REPO_ROOT = Path(__file__).resolve().parents[2]
SWING_DIR = REPO_ROOT / "tradingagents" / "swing"


# --- vocabulary AST rules (§5.1 "어휘 재정의 금지 규칙") -------------------------------------


def _rel(path: Path) -> str:
    return path.relative_to(SWING_DIR).as_posix()


def _rule_scope() -> list[Path]:
    """Every swing source except contract.py (the owner) and agents/prompts.py (templates)."""
    return [
        p for p in sorted(SWING_DIR.rglob("*.py"))
        if _rel(p) not in {"contract.py", "agents/prompts.py"}
    ]


def _module_level_statements(body: list[ast.stmt]):
    """Statements at module level, including those nested in module-level if/try/with blocks."""
    for node in body:
        yield node
        if isinstance(node, (ast.If, ast.With)):
            yield from _module_level_statements(node.body)
            yield from _module_level_statements(getattr(node, "orelse", []))
        elif isinstance(node, ast.Try):
            for block in (node.body, node.orelse, node.finalbody):
                yield from _module_level_statements(block)
            for handler in node.handlers:
                yield from _module_level_statements(handler.body)


def vocab_rule_1_offenses(source: str, rel: str, vocabulary: frozenset[str]) -> list[str]:
    """Module-level ``NAME = "<contract value>"`` outside contract.py (output.py GUARD_* exempt)."""
    offenses = []
    for node in _module_level_statements(ast.parse(source).body):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
            continue
        if value.value not in vocabulary:
            continue
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if rel == "output.py" and names and all(n.startswith("GUARD_") for n in names):
            continue
        offenses.append(f"{rel}:{node.lineno}: {names} = {value.value!r}")
    return offenses


def _is_literal(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Literal") or (
        isinstance(node, ast.Attribute) and node.attr == "Literal"
    )


def vocab_rule_2_offenses(source: str, rel: str) -> list[str]:
    """Any ``Literal[...]`` that spells a str constant instead of a contract tuple."""
    offenses = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and _is_literal(node.value):
            for sub in ast.walk(node.slice):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    offenses.append(f"{rel}:{node.lineno}: Literal[{sub.value!r}]")
    return offenses


def test_vocab_rule_1_no_module_level_vocab_strings():
    vocabulary = C.all_vocabulary()
    offenses = []
    for path in _rule_scope():
        offenses += vocab_rule_1_offenses(path.read_text(encoding="utf-8"), _rel(path), vocabulary)
    assert offenses == []
    # checker self-test: the same checker reports a planted redefinition
    assert vocab_rule_1_offenses('X = "NO_TRADE"\n', "x.py", vocabulary) == [
        "x.py:1: ['X'] = 'NO_TRADE'"
    ]
    assert vocab_rule_1_offenses('X: str = "SWING_DECISION: "\n', "x.py", vocabulary) != []
    assert vocab_rule_1_offenses('if True:\n    X = "swing"\n', "x.py", vocabulary) != []
    assert vocab_rule_1_offenses('GUARD_X = "REVIEW"\n', "output.py", vocabulary) == []
    assert vocab_rule_1_offenses('X = "no vocabulary here"\n', "x.py", vocabulary) == []
    assert vocab_rule_1_offenses('def f():\n    x = "NO_TRADE"\n', "x.py", vocabulary) == []


def test_vocab_rule_2_literals_use_contract_tuples():
    offenses = []
    for path in _rule_scope():
        offenses += vocab_rule_2_offenses(path.read_text(encoding="utf-8"), _rel(path))
    assert offenses == []
    # checker self-test
    assert vocab_rule_2_offenses('x: Literal["acceptable"]\n', "x.py") != []
    assert vocab_rule_2_offenses('x: typing.Literal["a", 1]\n', "x.py") != []
    assert vocab_rule_2_offenses("x: Literal[1]\n", "x.py") == []
    assert vocab_rule_2_offenses("x: Literal[C.CRITIC_VERDICTS]\n", "x.py") == []


def test_all_vocabulary_covers_every_contract_string():
    vocabulary = C.all_vocabulary()
    strings = {
        name: value for name, value in vars(C).items()
        if name.isupper() and isinstance(value, str)
    }
    assert {name for name, value in strings.items() if value not in vocabulary} == {"CODE_VERSION"}
    assert {"swing", "NO_TRADE", "SWING_DECISION: ", "SWING_TIMEOUT", "sw1-", "Swing Quant",
            "TRADINGAGENTS_SWING_BOOK", "swing_trader", "OPEN"} <= vocabulary


# --- reason and warning codes ------------------------------------------------------------------


def test_reason_and_warning_tuples_have_no_duplicates():
    assert len(C.REASON_CODES) == len(set(C.REASON_CODES)) == 94
    assert len(C.WARNING_CODES) == len(set(C.WARNING_CODES)) == 29
    assert set(C.REASON_CODES) & set(C.WARNING_CODES) == {
        C.DISCLOSURES_UNVERIFIED, C.KR_STATUS_UNVERIFIED, C.NOTICES_UNVERIFIED,
    }
    assert len(C.PREGATE_CODES) == 29
    assert len(C.RG_CODES) == 13
    assert C.REASON_CODES[: len(C.PREGATE_CODES)] == C.PREGATE_CODES


def test_reason_meta_covers_every_code():
    assert set(C.REASON_META) == set(C.REASON_CODES)
    for code, (stages, degraded) in C.REASON_META.items():
        assert isinstance(stages, frozenset) and stages, code
        assert stages <= set(C.STAGES), code
        assert isinstance(degraded, bool), code


@pytest.mark.parametrize(
    ("code", "stages", "degraded"),
    [
        (C.DATA_STALE, {C.STAGE_PRE_GATE, C.STAGE_MANAGE_RULES}, True),
        (C.DATA_INSUFFICIENT, {C.STAGE_PRE_GATE}, False),
        (C.DISCLOSURES_UNVERIFIED, {C.STAGE_PRE_GATE}, True),
        (C.SUB_LEDGER_REQUIRED, {C.STAGE_PRE_GATE}, False),
        (C.RG_RR, {C.STAGE_RISK_GATE, C.STAGE_VALIDATOR}, True),
        (C.QUANT_ONLY, {C.STAGE_QUANT_ONLY}, False),
        (C.ENTRY_DISABLED, {C.STAGE_VALIDATOR, C.STAGE_QUANT_ONLY}, False),
        (C.DEV_MODE, {C.STAGE_VALIDATOR, C.STAGE_QUANT_ONLY}, False),
        (C.PIPELINE_NOT_READY, {C.STAGE_RUNNER}, True),
        (C.ALREADY_DECIDED, {C.STAGE_RUNNER}, False),
        (C.LLM_BUDGET_EXCEEDED, {C.STAGE_RUNNER}, True),
        (C.NO_CHANGE, {C.STAGE_MANAGE_RULES}, False),
        (C.STOP_BREACHED, {C.STAGE_MANAGE_RULES}, False),
        (C.SESSIONS_MISMATCH, {C.STAGE_MANAGE_RULES}, True),
        (C.TRADER_OTHER, {C.STAGE_TRADER}, False),
        (C.TRADER_INCOMPLETE, {C.STAGE_TRADER}, True),
        (C.PM_MISS, {C.STAGE_PM}, True),
        (C.VALIDATION_FAILED, {C.STAGE_VALIDATOR}, True),
        (C.DISCRETIONARY_DISABLED, {C.STAGE_REVIEWER}, False),
        (C.REVIEWER_MISS, {C.STAGE_REVIEWER}, True),
    ],
)
def test_reason_meta_matches_spec_table(code, stages, degraded):
    assert C.REASON_META[code] == (frozenset(stages), degraded)


def test_pass_and_review_codes_derive_from_reason_lists():
    assert tuple(f"TRADER_{r.upper()}" for r in C.PASS_REASONS) == C.TRADER_PASS_CODES
    assert tuple(f"PM_{r.upper()}" for r in C.PASS_REASONS) == C.PM_PASS_CODES
    assert tuple(f"REVIEW_{r.upper()}" for r in C.MANAGE_REASONS) == C.REVIEW_REASON_CODES
    for derived in (C.TRADER_PASS_CODES, C.PM_PASS_CODES, C.REVIEW_REASON_CODES,
                    C.FORCED_CODES, C.EXECUTION_GATE_CODES, C.RG_CODES):
        assert set(derived) <= set(C.REASON_CODES)
    assert C.EXECUTION_GATE_CODES == (
        "QUANT_ONLY", "ENTRY_DISABLED", "MARKET_SHADOW_ONLY", "HISTORICAL", "DEV_MODE", "TOO_LATE",
    )
    # final review M10: the forced-rule order is the spec's (§3.14) and names forced_by
    assert C.FORCED_CODES == (
        "STOP_BREACHED", "INVALIDATION_CLOSE", "ALERT_OR_HALT", "LANDMINE", "CORP_ACTION",
        "TIME_STOP",
    )


def test_kr_status_unverified_text_names_every_trigger():
    """Final review M7: KR_STATUS_UNVERIFIED also covers a quote that was fetched but is older
    than the signal session, or (in manage) whose status field is missing or unrecognised, so
    the English line must not say only that the source is unavailable."""
    assert reason_text(C.KR_STATUS_UNVERIFIED, "en") == (
        "The KR quote status cannot be verified for the signal session (source unavailable, no "
        "localTradedAt, a quote older than the signal session, or in manage a missing or "
        "unrecognised status value).")
    assert reason_text(C.KR_STATUS_UNVERIFIED, "ko") == "KR 종목 상태 소스를 확인할 수 없다."


def test_every_code_has_ko_and_en_text():
    every = set(C.REASON_CODES) | set(C.WARNING_CODES)
    assert set(REASON_TEXT) == {"en", "ko"}
    for lang in ("en", "ko"):
        assert set(REASON_TEXT[lang]) == every
        assert all(isinstance(t, str) and t.strip() for t in REASON_TEXT[lang].values())
    assert reason_text("RG_RR", "en") == "Net reward-to-risk is below 2.0."
    assert reason_text("PM_REGIME", "en") == "PM: the market regime is unfavourable."
    assert reason_text("TRADER_OTHER", "ko") == "트레이더: 기타 또는 미기재 사유."
    assert reason_text("REVIEW_PROTECT_GAIN", "en") == "Reviewer: protect gain."
    with pytest.raises(KeyError):
        reason_text("NOPE", "en")
    with pytest.raises(KeyError):
        reason_text("RG_RR", "fr")


def test_reason_table_markdown():
    assert reason_table_markdown([]) == "(none)"
    assert reason_table_markdown(["PIPELINE_NOT_READY"]) == (
        "| code | 설명 | description |\n"
        "|---|---|---|\n"
        "| PIPELINE_NOT_READY | 이 단계는 아직 구현되지 않았다. 실행할 것이 없다. "
        "| This pipeline stage is not implemented yet; nothing is executable. |"
    )
    two = reason_table_markdown([C.QUANT_ONLY, C.ENTRY_DISABLED]).splitlines()
    assert [row.split(" | ")[0] for row in two[2:]] == ["| QUANT_ONLY", "| ENTRY_DISABLED"]


@pytest.mark.parametrize(
    ("mode", "action", "codes", "warnings", "expected"),
    [
        ("entry", "NO_TRADE", [C.DATA_STALE], [], True),
        ("entry", "NO_TRADE", [C.NO_SETUP], [], False),
        ("entry", "ENTER", [], [C.CATALYST_ANALYST_MISS], True),
        ("entry", "NO_TRADE", [C.ENTRY_DISABLED], [C.SENTIMENT_ANALYST_MISS], True),
        ("entry", "NO_TRADE", [C.QUANT_ONLY, C.ENTRY_DISABLED], [], False),
        ("entry", "ENTER", [], [C.EARNINGS_DATE_UNKNOWN, C.CAPABILITY_NOT_DECLARED,
                                C.TIER_REDUCED_REGIME, C.SENTIMENT_NOT_PIT], False),
        ("manage", "HOLD", [C.NO_CHANGE], [C.NOTICES_UNVERIFIED], True),
        ("manage", "REVIEW", [C.DEV_MODE], [C.NOTICES_UNVERIFIED], False),
        ("manage", "EXIT", [C.STOP_BREACHED], [C.KR_STATUS_UNVERIFIED], False),
        ("manage", "HOLD", [C.NO_CHANGE], [C.CATALYST_ANALYST_MISS], False),
        ("manage", "REVIEW", [C.PIPELINE_NOT_READY], [], True),
    ],
)
def test_plan_degraded_table(mode, action, codes, warnings, expected):
    assert C.plan_degraded(mode, action, codes, warnings) is expected


def test_plan_degraded_rejects_unknown_reason_code():
    with pytest.raises(KeyError):
        C.plan_degraded("entry", "NO_TRADE", ["NOPE"], [])
    # an unknown code after a degraded one still raises (no short-circuit)
    with pytest.raises(KeyError):
        C.plan_degraded("entry", "NO_TRADE", [C.DATA_STALE, "NOPE"], [])
    with pytest.raises(ValueError):
        C.plan_degraded("settle", "NO_TRADE", [C.NO_SETUP], [])


def test_ordered_warnings():
    assert C.ordered_warnings([C.STATIC_VI_NEAR, C.EARNINGS_DATE_UNKNOWN, C.STATIC_VI_NEAR]) == [
        C.EARNINGS_DATE_UNKNOWN, C.STATIC_VI_NEAR,
    ]
    assert C.ordered_warnings([]) == []
    with pytest.raises(ValueError):
        C.ordered_warnings([C.NO_SETUP])


# --- market rule, predicates, json, ids ---------------------------------------------------------


@pytest.mark.parametrize(
    ("ticker", "market"),
    [("005930.KS", "KR"), ("247540.KQ", "KR"), ("AAPL", "US"), ("BRK.B", "US"), ("BRK-B", "US"),
     ("A", "US")],
)
def test_market_of_samples(ticker, market):
    assert C.market_of(ticker) == market
    assert C.currency_of(market) == {"KR": "KRW", "US": "USD"}[market]


@pytest.mark.parametrize(
    "ticker",
    ["005930", "7203.T", "0015G0.KS", "005930.ks", "brk.b", "ABCDEF", "SPY.PA", "", "AAPL\n",
     "005930.KS\n", None],
)
def test_market_of_rejects_unsupported(ticker):
    with pytest.raises(ValueError):
        C.market_of(ticker)


def test_realtime_and_executable_predicates():
    assert C.is_realtime(C.RunFlags("off")) is True
    assert C.is_realtime(C.RunFlags("off", historical=True)) is False
    assert C.is_executable(C.RunFlags("entry"), "KR", ("KR",)) is True
    assert C.is_executable(C.RunFlags("full"), "KR", ("KR",)) is True
    assert C.is_executable(C.RunFlags("off"), "KR", ("KR",)) is False
    for flag in ("quant_only", "historical", "dev"):
        assert C.is_executable(C.RunFlags("full", **{flag: True}), "KR", ("KR",)) is False
    assert C.is_executable(C.RunFlags("full"), "US", ("KR",)) is False


def test_canonical_json_is_the_documented_dump():
    assert C.canonical_json({"b": 1, "a": [1.0, "é"]}) == '{"a":[1.0,"\\u00e9"],"b":1}'
    with pytest.raises(ValueError):
        C.canonical_json({"x": float("nan")})


@pytest.mark.parametrize(
    ("regex", "value", "ok"),
    [
        (C.SETUP_ID_RE, "S1", True), (C.SETUP_ID_RE, "S2", True), (C.SETUP_ID_RE, "S3", True),
        (C.SETUP_ID_RE, "S0", False), (C.SETUP_ID_RE, "S4", False),
        *[(C.BRACKET_ID_RE, f"B{i}", True) for i in range(1, 7)],
        (C.BRACKET_ID_RE, "B0", False), (C.BRACKET_ID_RE, "B7", False),
        (C.BRACKET_ID_RE, "b1", False),
        *[(C.OPTION_ID_RE, o, True) for o in ("HOLD", "TS1", "TS4", "P50", "EXIT")],
        (C.OPTION_ID_RE, "TS5", False), (C.OPTION_ID_RE, "P25", False),
        (C.PLAN_ID_RE, "sw1-0123456789abcdef", True), (C.PLAN_ID_RE, "sw1-0123", False),
        (C.PLAN_ID_RE, "sw1-0123456789ABCDEF", False),
        (C.POSITION_ID_RE, "swp-0001", True), (C.POSITION_ID_RE, "a" * 64, True),
        (C.POSITION_ID_RE, "a" * 65, False), (C.POSITION_ID_RE, "a b", False),
        (C.RUN_ID_RE, "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f", True),
        (C.RUN_ID_RE, "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1", False),
        (C.SHA256_RE, "0" * 64, True), (C.SHA256_RE, "0" * 63, False),
    ],
)
def test_id_grammar(regex, value, ok):
    assert (regex.fullmatch(value) is not None) is ok


def test_state_keys_and_brief_sections_are_the_spec_lists():
    assert C.SWING_STATE_KEYS == (
        "messages", "company_of_interest", "trade_date", "asset_type", "instrument_context",
        "sentiment_report", "swing_mode", "swing_run_id", "swing_as_of", "swing_flags",
        "swing_book", "swing_position", "swing_manage_since", "swing_track_record",
        "swing_prior_plans", "swing_quant", "swing_brief", "swing_news", "swing_pregate",
        "swing_setup_report", "swing_setup_obj",
        "swing_catalyst_report", "swing_catalyst_obj", "swing_debate", "swing_trader_report",
        "swing_trader_obj", "swing_gate", "swing_critic_report", "swing_critic_obj",
        "swing_pm_report", "swing_pm_obj", "swing_quant_pick", "swing_manage_precheck",
        "swing_manage_catalyst_report", "swing_review_report", "swing_review_obj",
        "swing_llm_log", "swing_outcome", "swing_plan", "swing_final_md", "swing_eval",
    )
    assert len(C.SWING_STATE_KEYS) == 41
    assert C.BRIEF_SECTIONS == (
        "header", "data_status", "regime", "trend_rs", "setups", "brackets", "events",
        "kr_flow", "kr_status", "disclosures", "manage", "track_record",
    )


def test_node_names_and_roles():
    from tests.alphapulse_contract._runtime import NODE_ROLES
    from tradingagents.graph.trading_graph import ROLE_KEYS

    assert len(set(C.NODE_NAMES)) == len(C.NODE_NAMES) == 18
    assert all(name.startswith("Swing ") for name in C.NODE_NAMES)
    assert not set(C.NODE_NAMES) & set(NODE_ROLES)
    assert len(C.SWING_ROLE_KEYS) == 11
    assert C.SWING_DEEP_ROLES <= C.SWING_ROLE_KEYS
    assert not C.SWING_ROLE_KEYS & ROLE_KEYS
    assert set(C.SWING_NODE_ROLES.values()) == C.SWING_ROLE_KEYS - {C.ROLE_REFLECTOR}
    assert set(C.SWING_NODE_ROLES) <= set(C.NODE_NAMES)


def test_rc_table():
    assert (C.RC_OK, C.RC_FAILURE, C.RC_USAGE, C.RC_INPUT) == (0, 1, 2, 3)
    assert C.RC3_CODES == (
        "DATE_INVALID", "DATE_OUT_OF_REALTIME_RANGE", "TICKER_INVALID", "ASSET_UNSUPPORTED",
        "BOOK_MISSING", "BOOK_INVALID", "BOOK_STALE", "POSITION_NOT_FOUND",
        "ENTRY_PLAN_NOT_FOUND", "ENTRY_PLAN_NOT_EXECUTABLE", "CONFIG_INVALID",
        "LIVE_LEVEL_INVALID", "SWING_ROOT_UNSET", "CACHE_ROOT_UNSET", "PATH_COLLISION",
        "TEST_CLOCK_FORBIDDEN", "IMPORT_FAILED", "PLATFORM_UNSUPPORTED",
    )
    assert C.STDOUT_PREFIXES == (
        "SWING_DECISION: ", "SWING_PLAN_JSON: ", "SWING_MANAGE_JSON: ", "SWING_REPORT_SAVED: ",
        "SWING_SETTLE_JSON: ", "SWING_BACKTEST_JSON: ",
    )
    assert C.STDERR_PREFIXES == (
        "SWING_INPUT_ERROR: ", "SWING_STATS: ", "SWING_REPLAY: ", "SWING_TIMEOUT",
    )


def test_run_flags_round_trip():
    for flags in (C.RunFlags("off"), C.RunFlags("entry", quant_only=True, trace=2),
                  C.RunFlags("full", historical=True, dev=True, trace=1)):
        assert C.RunFlags.from_state(flags.to_state()) == flags
    assert C.RunFlags("off").to_state() == {
        "live_level": "off", "quant_only": False, "historical": False, "dev": False, "trace": 0,
    }
    assert C.variant_of(C.RunFlags("off")) == "standard"
    assert C.variant_of(C.RunFlags("off", quant_only=True)) == "quant_only"
    with pytest.raises(ValueError):
        C.RunFlags("on")
    with pytest.raises(ValueError):
        C.RunFlags("off", trace=3)


def test_contract_imports_only_the_standard_library():
    tree = ast.parse((SWING_DIR / "contract.py").read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    assert roots <= {"__future__", "json", "re", "collections", "dataclasses", "typing"}


def test_critic_concern_codes_are_an_ordered_subset():
    assert C.CRITIC_CONCERN_CODES == ("gap_risk", "event_risk", "limit_or_vi", "data_gap", "other")
    assert [c for c in C.CONCERN_CODES if c in C.CRITIC_CONCERN_CODES] == list(
        C.CRITIC_CONCERN_CODES)
    assert len(C.CONCERN_CODES) == 11


def test_cio_memo_vocabulary():
    assert C.REDUCED_FOR_CODES == (
        "gap_risk", "event_proximity", "data_gap", "regime", "flow", "setup_quality")
    assert C.OBJECTION_SOURCES == (
        "advocate", "skeptic", "setup", "catalyst", "sentiment", "trader", "critic")
