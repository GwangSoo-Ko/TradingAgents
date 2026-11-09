"""P4A promotion bookkeeping (§5.10, §7.2(4), §10 "문서 작업"): the swing code version moved,
the numeric rules did not, and the operator-facing docs describe the P4A behaviour (the operator
backtest, the F1 band check and its band-only MANAGE night, the source rule and the report
labels, the P4A operator gate) next to the P3 executable ENTRY and MANAGE, the P2 LLM ENTRY and
the P1 quant-only and settle behaviour they still document."""

from __future__ import annotations

from pathlib import Path

from tradingagents.swing import contract as C
from tradingagents.swing.rules import rules_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
P1_SECTION_1C_NEEDLES = ("QUANT_ONLY", "SWING_SETTLE_JSON", "nonrealtime.jsonl", "--quant-only",
                         "still_pending", "voided", "ALREADY_DECIDED")
P2_SECTION_1C_NEEDLES = ("ENTRY_DISABLED", "pm_decision", "LLM_BUDGET_EXCEEDED", "SWING_STATS",
                         "by_role", "NO_TOOL_CALL", "TOO_LATE", "SETTLE_EXPIRY_GRACE_WEEKDAYS")
P3_SECTION_1C_NEEDLES = ("ENTRY_PLAN_NOT_FOUND", "ENTRY_PLAN_NOT_EXECUTABLE",
                         "Swing Manage Pre-Check", "Swing Manage Validator", "EVENT_UNAVOIDABLE",
                         "shadow_action", "4_manage/precheck.md", "decides once per night",
                         '(a caught exception, from P2; see "LLM ENTRY', "a recorded halt value",
                         "When the session before `exit_before` has already closed at receipt",
                         "retry a failed manage call with the same `DATE`", "6 for `manage`")
P4A_SECTION_1C_NEEDLES = ("**Status — provider switch (`code_version` `swing-0.5.7`)", "SWING_BACKTEST_JSON", "backtest_id",
                          "CONTAMINATED_PRE_CUTOFF", "CELL_TIMEOUT", "KRX daily band",
                          "non-price forced", "separate OpenDART key")
P1_README_NEEDLES = ("## P1 probe checklist", "tradeStopType", "localTradedAt", "iconInfos",
                     "REF_PRICE", "tests/swing/test_limits_published.py", "pblntf_ty=I")
P2_README_NEEDLES = ("## P2 scenarios", "## P2 live smoke", "swing_llm", "fixed_clock")
P3_README_NEEDLES = ("## P3 scenarios", "## P3 operator gate", "claim_kr_enter",
                     "shape_mismatches", "manage_spec", "sub_ledger_enforced", "kill switch",
                     "LATER_PHASES = ()")
P4A_README_NEEDLES = ("## P4A scenarios", "## P4A operator gate", "slow_cell_s")


def _text(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n{heading}")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def test_code_version_bumped_for_anthropic_direct():
    assert C.CODE_VERSION == "swing-0.5.7"
    assert rules_hash() == "0dca08ac3a8a"


def test_docs_describe_p4b2():
    claude = _text("CLAUDE.md")
    for needle in ('`CODE_VERSION = "swing-0.5.7"`', "Since `swing-0.5.3` (P4B-2",
                   "Since `swing-0.5.4` (P4B-3", "Setup `no_setup`, Trader `NO_TRADE` and "
                   "Risk Critic `reject` are advisory", "`pm_memo`", "`recommendations`",
                   "`swing_prior_plans`", "<swing_cache>/kr_bars/"):
        assert needle in claude, needle
    assert "waits on the published KRX pairs" not in claude
    section = _section(_text("docs/INTEGRATION.md"), "## 1c.")
    for needle in ("`code_version` `swing-0.5.4`", "Verification and report changes (P4B-2",
                   "On the LLM path every `NO_TRADE` a model decides is `decided_by` `PM`",
                   "`REVIEW` `[PM_MISS]`", "Naver-corrected closes"):
        assert needle in section, needle
    assert "`NO_TRADE` `[CRITIC_REJECT]`" not in section
    footprint = _section(_text("docs/INTEGRATION.md"), "## 4.")
    for needle in ("front-api/stock/domestic/price/list", "api.stock.naver.com",
                   "front-api/chart/domesticPriceByTime/marketInfo", "<swing_cache>/kr_bars/"):
        assert needle in footprint, needle
    changelog = _text("CHANGELOG.md")
    assert "**Swing Anthropic API direct (`swing-0.5.7`).**" in changelog
    assert "**Swing KR bar verification (`swing-0.5.3`, P4B-2).**" in changelog
    assert "**Swing CIO (`swing-0.5.2`, P4B-1).**" in changelog
    assert "**Swing structured-answer misses (`swing-0.5.4`, P4B-3).**" in changelog
    readme = _text("tests/swing_contract/README.md")
    probes = _section(readme, "## P1 probe checklist")
    assert "KR cross-check pass rate = " in probes and "integration.totalInfos" not in probes
    measurement = _section(readme, "## P4B-1 operator measurement")
    for needle in ("`SWING_STATS.wall_s`", "`CELL_TIMEOUT`", "`SWING_TIMEOUT`",
                   "CIO rejection rate", "0% or 100%", "PM-miss rate"):
        assert needle in measurement, needle
    p4b3 = _section(readme, "## P4B-3 operator measurement")
    for needle in ("| # | Measurement | Target | Result (dates, operator) |", "smoke",
                   "Critic before/after", "22/22"):
        assert needle in p4b3, needle
    assert "outside `run_config`" in readme
    spec = _text("docs/superpowers/specs/2026-10-06-swing-pipeline-design.md")
    assert "### 12.7 " in spec and "### 12.8 " in spec and "### 12.9 " in spec
    assert "scratchpad/p4b1run/diag_critic.py" in spec
    assert "test_miss_detail.py" in spec
    assert "- 상태: 승인 (2026-10-20" in _text(
        "docs/superpowers/specs/2026-10-20-kr-bar-verification-design.md")
    assert "- 상태: 승인 (2026-10-16)" in _text(
        "docs/superpowers/specs/2026-10-16-swing-cio-information-design.md")


def test_docs_describe_p4b3_structured_answers():
    claude = _squash_ws(_text("CLAUDE.md"))
    for needle in ("`auto_tool_structured_output`", "`SingleCallTools`",
                   '`{"type": "auto", "disable_parallel_tool_use": true}`',
                   "`[swing error] <role>: <miss_code> <summary>`", "at most 2 requests per node",
                   "`llm.reasks`", "`--trace 2`"):
        assert needle in claude, needle
    integration = _section(_text("docs/INTEGRATION.md"), "## 1c.")
    assert ("### Structured answers: one call, one re-ask (P4B-3, `code_version` `swing-0.5.4`)"
            in integration)
    squashed = _squash_ws(integration)
    for needle in ('{"role", "miss_code"[, "detail"]}', "`reasks`",
                   "`[swing error] <role>: <miss_code> <summary>`"):
        assert needle in squashed, needle
    spec = _text("docs/superpowers/specs/2026-10-06-swing-pipeline-design.md")
    assert "### 12.9 구조화 응답 miss 진단·예방 개정 (P4B-3)" in _squash_ws(spec) or (
        "### 12.9 구조화 응답 miss 진단·예방 개정 (P4B-3)" in spec)
    assert "reask=<kind>" in spec



def test_docs_describe_p4b4_trader_inputs():
    claude = _squash_ws(_text("CLAUDE.md"))
    for needle in ("Since `swing-0.5.5` (P4B-4, spec §12.10) the Swing Trader also reads",
                   "`trader.TRADER_SECTIONS`", "which the Trader (since `swing-0.5.5`), the Risk "
                   "Critic and the CIO prompts repeat"):
        assert needle in claude, needle
    integration = _squash_ws(_section(_text("docs/INTEGRATION.md"), "## 1c."))
    assert ("`swing-0.5.5` (P4B-4, spec §12.10) changes the Trader's prompt, and with it the "
            "Trader line of") in integration
    assert "**Swing Trader inputs (`swing-0.5.5`, P4B-4).**" in _text("CHANGELOG.md")
    spec = _text("docs/superpowers/specs/2026-10-06-swing-pipeline-design.md")
    assert "### 12.10 Trader 정보 개정 (P4B-4)" in spec
    p4b4 = _section(_text("tests/swing_contract/README.md"), "## P4B-4 operator measurement")
    for needle in ("| # | Measurement | Target | Result (dates, operator) |",
                   "Trader before/after", "structural"):
        assert needle in p4b4, needle


def test_docs_describe_p4b5_brief_wording():
    claude = _squash_ws(_text("CLAUDE.md"))
    for needle in ("Since `swing-0.5.6` (P4B-5, spec §12.11) the brief states in code",
                   "`brief.volume_trend_text`", "`brief.scanner_guarantees_term`",
                   "`brief.scanner_headroom`", "`values the scanner and the score read:`"):
        assert needle in claude, needle
    integration = _squash_ws(_section(_text("docs/INTEGRATION.md"), "## 1c."))
    assert "`swing-0.5.6` (P4B-5, spec §12.11) changes the brief's wording" in integration
    assert "**Swing brief wording (`swing-0.5.6`, P4B-5).**" in _text("CHANGELOG.md")
    spec = _text("docs/superpowers/specs/2026-10-06-swing-pipeline-design.md")
    assert "### 12.11 brief 표기 개정 (P4B-5)" in spec
    p4b5 = _section(_text("tests/swing_contract/README.md"), "## P4B-5 operator measurement")
    for needle in ("| # | Measurement | Target | Result (dates, operator) |",
                   "whole ENTRY workflow", "side-blind"):
        assert needle in p4b5, needle

def test_integration_doc_mentions_llm_entry():
    section = _section(_text("docs/INTEGRATION.md"), "## 1c.")
    for needle in (*P4A_SECTION_1C_NEEDLES, *P3_SECTION_1C_NEEDLES, *P2_SECTION_1C_NEEDLES,
                   *P1_SECTION_1C_NEEDLES):
        assert needle in section, needle
    assert "Status — P1" not in section  # the P1 status note is replaced, not kept beside P4A
    assert "Status — P2" not in section  # the P2 status note is replaced, not kept beside P4A
    assert "Status — P3" not in section  # the P3 status note is replaced, not kept beside P4A
    assert "Status — P4B-1" not in section  # the P4B-1 status note is replaced by P4B-3
    assert "Status — P4B-2" not in section  # the P4B-2 status note is replaced by P4B-3
    assert "Status — P4B-5" not in section  # the P4B-5 status note is replaced by the provider switch
    # the P0 manage sentence of the status note is gone
    assert "still answers `REVIEW` `[PIPELINE_NOT_READY]`" not in section
    assert "still prints `REVIEW`" not in section  # the stale P1 sentence is gone
    assert "P0 skeleton" not in _text("docs/INTEGRATION.md")  # §1c and §4 describe P3 manage


def test_integration_doc_dependencies_and_network():
    layout = _section(_text("docs/INTEGRATION.md"), "## 2.")
    for needle in ("agents.analysts.sentiment_analyst", "graph.trading_graph"):
        assert needle in layout, needle
    footprint = _section(_text("docs/INTEGRATION.md"), "## 4.")
    for needle in ("m.stock.naver.com", "opendart.fss.or.kr", "api.typesafe.ai"):
        assert needle in footprint, needle


def test_integration_doc_lists_the_swing_cache_tree():
    section = _section(_text("docs/INTEGRATION.md"), "## 4.")
    for needle in ("**Swing cache tree (P1).**", "<swing_cache>/bars/<SAFE_TICKER>-raw.csv",
                   "-raw.meta.json", "<swing_cache>/dart_corpcode.zip", "<swing_cache>/yfinance/",
                   "**Swing backtest tree (P4A).**", "<swing_root>/backtest/<backtest_id>/"):
        assert needle in section, needle


def test_claude_md_describes_p4a():
    text = _text("CLAUDE.md")
    for needle in ("swing-0.5.2", "swing_main.py backtest", "QUANT_ONLY[, ENTRY_DISABLED",
                   "--quant-only", "swing_main.py settle", "nonrealtime.jsonl",
                   "smoke_swing_anthropic.py", "Swing Manage Pre-Check", "ENTRY_PLAN_NOT_FOUND",
                   "OneAnswerModel", "Swing Manage Validator"):
        assert needle in text, needle
    assert "**Status (P3, " not in text  # the P3 status bullet is replaced, not kept beside P4A
    assert "**Status (P2, " not in text  # the P2 status bullet is replaced, not kept beside P4A
    assert "is still the P0 skeleton" not in text  # manage runs the P3 workflow
    assert "QUANT_ONLY, ENTRY_DISABLED[" not in text  # F8: ENTRY_DISABLED is optional (LIVE on)


def test_changelog_has_the_p4a_entry():
    unreleased = _section(_text("CHANGELOG.md"), "## [Unreleased]")
    for needle in ("Swing pipeline P4A (backtest, P3 backlog)", "(P3 backlog F1)",
                   "(P3 backlog P3-06)", "(P3 backlog M15)", "(P3 backlog label-anywhere)",
                   "Swing pipeline P3 (KR executable ENTRY, deterministic MANAGE)",
                   "(P2 backlog N-3)", "(P2 backlog C-2)", "Swing pipeline P2 (LLM ENTRY, shadow)",
                   "(P1 backlog F6)", "(P1 backlog F7)", "(P1 backlog N1)"):
        assert needle in unreleased, needle


def test_contract_readme_has_the_p4a_sections():
    text = _text("tests/swing_contract/README.md")
    for needle in (*P4A_README_NEEDLES, *P3_README_NEEDLES, *P2_README_NEEDLES, *P1_README_NEEDLES):
        assert needle in text, needle
    assert 'LATER_PHASES = ("P3",)' not in text  # the registry parks no P3 warning any more


def _bullet(section: str, opening: str) -> str:
    start = section.index(opening)
    end = section.find("\n- ", start + 1)
    return section[start:] if end == -1 else section[start:end]


def test_integration_doc_states_us_too_late_by_season():
    """Final review F3: the US TOO_LATE note holds only under New York daylight time."""
    section = _section(_text("docs/INTEGRATION.md"), "## 1c.")
    assert "**US at the 23:00 KST cadence** carries `TOO_LATE`" not in section
    bullet = _squash_ws(_bullet(section, "- **US runs and `TOO_LATE`.**"))
    for needle in ("daylight time", "22:30 KST", "23:30 KST", "23:15 KST", "07:00 KST",
                   "`[ENTRY_DISABLED, MARKET_SHADOW_ONLY, TOO_LATE]`",
                   "`[ENTRY_DISABLED, MARKET_SHADOW_ONLY]`"):
        assert needle in bullet, needle


def test_integration_doc_lists_every_forced_reduction():
    """Final review M16: the P2 tier sentence names every TIER_REDUCED_* reason of §3.12."""
    section = _section(_text("docs/INTEGRATION.md"), "## 1c.")
    bullet = _bullet(section, "- **Evidence misses degrade, they do not stop the run.**")
    codes = [code for code in C.WARNING_CODES if code.startswith("TIER_REDUCED_")]
    assert len(codes) == 9
    for code in codes:
        assert f"`{code}`" in bullet, code


def test_integration_doc_describes_the_error_line_and_the_race_loser():
    """Final review F2/F4 and M7: the ``[swing error]`` stderr diagnostic and the race loser's
    SWING_STATS and report directory are documented next to SWING_STATS."""
    section = _squash_ws(_section(_text("docs/INTEGRATION.md"), "## 1c."))
    for needle in ("`[swing error] <role or node>: <code> <ExceptionType>`", "`--trace 1`",
                   "200 characters", "lost the append race", "orphan"):
        assert needle in section, needle
    claude = _squash_ws(_text("CLAUDE.md"))
    assert "`[swing error] <role or node>: <code> <ExceptionType>`" in claude


def test_docs_describe_anthropic_direct_llm_usage_and_gate_decisions():
    """swing-0.5.7: the docs name the direct Anthropic block and its smoke, describe the
    long-term ``llm_usage.json``, and record the user's two decisions on the P3 operator gate."""
    claude = _squash_ws(_text("CLAUDE.md"))
    for needle in ("ANTHROPIC_API_KEY=... python scripts/smoke_anthropic_thinking.py",
                   "ANTHROPIC_API_KEY=... python scripts/smoke_swing_anthropic.py",
                   "Since `swing-0.5.7` swing's Claude calls go to the Anthropic API direct",
                   "`llm_usage.json`", "`llm_usage/1`", "`llm_usage: <ExceptionType>`"):
        assert needle in claude, needle
    assert "smoke_swing_vertex" not in claude
    assert "GOOGLE_CLOUD_PROJECT=<your-gcp-project> python scripts/smoke_vertex" not in claude
    assert "`vertex_anthropic`, Sonnet 5.5" not in claude
    integration = _text("docs/INTEGRATION.md")
    section = _squash_ws(_section(integration, "## 1c."))
    assert "`swing-0.5.7` moves swing's Claude calls to the Anthropic API direct" in section
    assert "ANTHROPIC_API_KEY" in section and "Vertex Claude" not in section
    long_term = _squash_ws(_section(integration, "## 1b."))
    for needle in ("`llm_usage.json`", "llm_usage/1", "cache-read and cache-creation tokens are "
                   "included", "`llm_usage: <ExceptionType>`", '"(unattributed)"'):
        assert needle in long_term, needle
    assert "run_callbacks" in integration and "smoke_swing_vertex" not in integration
    changelog = _text("CHANGELOG.md")
    unreleased = _section(changelog, "## [Unreleased]")
    held = unreleased[unreleased.index("\n### Changed — 업그레이드 때 조치 필요"):]
    held = held[: held.find("\n### ", 1)]  # the 조치 필요 section only, not the later "### Changed"
    assert "**Swing Anthropic API direct (`swing-0.5.7`).**" in held
    assert "llm_usage.json" in changelog
    readme = _text("tests/swing_contract/README.md")
    gate = _squash_ws(_section(readme, "## P3 operator gate"))
    for needle in ("**D1/C3**", "(user decision, 2026-10-27)", "**C1**", "`kt00018`",
                   "(user decisions D2 and D5, 2026-10-27)"):
        assert needle in gate, needle
    smoke = _section(readme, "## P2 live smoke")
    assert "python scripts/smoke_swing_anthropic.py --dry-run" in smoke
    assert "ANTHROPIC_API_KEY=... python scripts/smoke_swing_anthropic.py" in smoke
    assert "smoke_swing_vertex" not in smoke


def _squash_ws(text: str) -> str:
    return " ".join(text.split())
