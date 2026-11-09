"""The MANAGE report tree (spec §6.1; rulings R-36, R-38, R-39)."""

from __future__ import annotations

from tests.swing._fakes import dart_list_payload
from tests.swing._llm_states import OFF_FLAGS
from tests.swing._manage_samples import (
    ADVANCE_FILINGS,
    N3,
    kr_manage_fetchers,
    manage_initial_state,
    night_as_of,
)
from tests.swing.test_reporting import NO_RATING_RE
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.reporting import TIER_WORDS_LINE, write_swing_report_tree
from tradingagents.swing.setup import build_manage_workflow

N3_PRECHECK_MD = (
    "## Manage Pre-Check\n\n"
    "Verified: yes; forced: none\n\n"
    "**Reason Codes**\n\n(none)\n\n"
    "**Warnings**\n\n(none)\n\n"
    "Exit before: none (existing: none)\n"
    "Sessions held: 3 of 5 (book: 3)\n"
    "Close: 77,200; stop: 70,800; target: 80,300; invalidation: 71,700\n"
    "R: open 1.8524, MFE 1.9764, MAE -0.1732, to target 1.2815\n"
    "Other forced conditions: none\n"
    "Next blocking event in the holding window (ends 2026-09-30): none\n"
    f"\n{TIER_WORDS_LINE}\n"
)


def _list(filings) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(list(filings)))),
                    detail="", pages_fetched=1)


def _final(night: str = N3, *, fetchers=None, **position_overrides) -> dict:
    app = build_manage_workflow(fetchers=fetchers or kr_manage_fetchers(),
                                clock=lambda: night_as_of(night)).compile()
    return app.invoke(manage_initial_state(night, flags=OFF_FLAGS, **position_overrides))


def _tree(tmp_path, final: dict, company: str | None = "삼성전자"):
    cfg = build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "r"),
                              C.ENV_CACHE_DIR: str(tmp_path / "c")}, OFF_FLAGS)
    report = write_swing_report_tree(final, swing_root=tmp_path / "swing", ticker="005930.KS",
                                     company=company, mode=C.MODE_MANAGE,
                                     signal_date=final["swing_plan"]["signal_date"],
                                     now=night_as_of(N3), cfg=cfg)
    files = sorted(p.relative_to(report.parent).as_posix() for p in report.parent.rglob("*")
                   if p.is_file())
    return report, files


def test_the_manage_tree_has_the_precheck_and_the_decision(tmp_path):
    final = _final()
    report, files = _tree(tmp_path, final)
    assert files == ["4_manage/precheck.md", "5_decision/manage.md", "complete_report.md"]
    assert report.parent.name == "005930.KS_20260922_230000_manage"
    precheck = (report.parent / "4_manage" / "precheck.md").read_text(encoding="utf-8")
    assert precheck == N3_PRECHECK_MD
    decision = (report.parent / "5_decision" / "manage.md").read_text(encoding="utf-8")
    assert decision == f"## Decision\n\n{final['swing_final_md']}\n\n{TIER_WORDS_LINE}\n"
    text = report.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "# Swing Trading Report: 삼성전자 (005930.KS) — manage 2026-09-22"
    assert text.index("## Manage Pre-Check") < text.index("## Decision")
    for path in report.parent.rglob("*.md"):
        assert not NO_RATING_RE.search(path.read_text(encoding="utf-8")), path


def test_the_precheck_names_the_advanced_exit_before(tmp_path):
    final = _final(fetchers=kr_manage_fetchers(dart_filings=lambda t, a: _list(ADVANCE_FILINGS)))
    report, _ = _tree(tmp_path, final)
    lines = (report.parent / "4_manage" / "precheck.md").read_text(encoding="utf-8").splitlines()
    assert "Exit before: 2026-09-29 (existing: none)" in lines
    assert ("Next blocking event in the holding window (ends 2026-09-30): 2026-09-29 "
            "(EARNINGS_WINDOW_EST)") in lines


def test_the_precheck_lists_every_forced_condition(tmp_path):
    landmine = kr_manage_fetchers(
        dart_disclosures=lambda t, a: _list([("20260921", "유상증자결정", "")]))
    final = _final(fetchers=landmine, current_stop=77200, exit_before="2026-09-28")
    report, _ = _tree(tmp_path, final)
    lines = (report.parent / "4_manage" / "precheck.md").read_text(encoding="utf-8").splitlines()
    assert "Verified: yes; forced: STOP_BREACHED" in lines
    assert "Other forced conditions: LANDMINE" in lines
    assert "Exit before: 2026-09-28 (existing: 2026-09-28)" in lines


def test_a_review_precheck_shows_its_codes(tmp_path):
    final = _final(sessions_held=4)
    report, _ = _tree(tmp_path, final)
    text = (report.parent / "4_manage" / "precheck.md").read_text(encoding="utf-8")
    assert text.startswith("## Manage Pre-Check\n\nVerified: no; forced: none\n")
    assert "| SESSIONS_MISMATCH |" in text and "Sessions held: 3 of 5 (book: 4)" in text


def test_a_manage_report_without_a_company_is_the_ticker(tmp_path):
    final = _final()
    report, _ = _tree(tmp_path, final, company=None)
    assert report.read_text(encoding="utf-8").splitlines()[0] == (
        "# Swing Trading Report: 005930.KS — manage 2026-09-22")


def test_a_partial_precheck_state_still_renders(tmp_path):
    """spec §6.1: the report reads with ``.get`` -- a final state missing facts and plan
    fields renders ``n/a`` instead of raising in the report writer (rc 1)."""
    final = _final()
    final["swing_quant"]["manage"] = {"sessions_held": 3, "close": 77200.0}
    final["swing_position"] = {k: v for k, v in final["swing_position"].items()
                               if k != "entry_plan"}
    report, _ = _tree(tmp_path, final)
    text = (report.parent / "4_manage" / "precheck.md").read_text(encoding="utf-8")
    assert text.endswith(
        "Exit before: none (existing: unknown)\n"
        "Sessions held: 3 of n/a (book: 3)\n"
        "Close: n/a; stop: n/a; target: n/a; invalidation: none\n"
        "R: open n/a, MFE n/a, MAE n/a, to target n/a\n"
        "Other forced conditions: none\n"
        "Next blocking event in the holding window (ends n/a): none\n"
        f"\n{TIER_WORDS_LINE}\n")
