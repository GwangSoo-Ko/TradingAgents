"""No swing report file reads as a five-tier rating (spec §5.6 step 8; final review F6).

Without a ``Rating:`` label the long-term ``extract_rating`` falls back to a single tier word: a
text that names exactly one of Buy, Overweight, Hold, Underweight and Sell reads as that rating.
A manage EXIT's Action line ("sell 100% of the remaining position"), a data REVIEW's ("sell
none") and model prose naming one tier word did. Every file a swing report writes ends with
``reporting.TIER_WORDS_LINE``, which names all five with no label, so ``parse_rating`` reads
``REVIEW`` from each of them. Break: drop the line from any writer -- the EXIT and REVIEW
manage files and the advocate file below read as Sell or Buy again.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.swing._fake_llm import roles_with
from tests.swing._fakes import dart_list_payload
from tests.swing._llm_states import GOLDEN_NOW, OFF_FLAGS
from tests.swing._manage_samples import (
    N3,
    N5,
    STALE_NIGHT,
    kr_manage_fetchers,
    manage_initial_state,
    night_as_of,
)
from tests.swing.test_entry_graph import LIVE_ENTRY, OFF, _run
from tradingagents.agents.rating import (
    _RATING_LABEL_RE,
    _RATING_LINE_RE,
    RATINGS_5_TIER,
    parse_rating,
)
from tradingagents.dataflows.swing_dart import DartList, parse_list
from tradingagents.swing import contract as C, reporting, schemas
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.reporting import (
    TIER_WORDS_LINE,
    write_minimal_report,
    write_swing_report_tree,
)
from tradingagents.swing.setup import build_manage_workflow

ONE_TIER_WORD_ADVOCATE = "The base is tight and volume confirms it; I would Buy the trigger."


def _cfg(root: Path) -> dict:
    return build_swing_config({C.ENV_RESULTS_DIR: str(root / "r"),
                               C.ENV_CACHE_DIR: str(root / "c")}, OFF_FLAGS)


def _files(report: Path) -> dict[str, str]:
    return {p.relative_to(report.parent).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(report.parent.rglob("*.md"))}


def _manage_tree(root: Path, night: str = N3, *, flags: C.RunFlags = OFF_FLAGS, fetchers=None,
                 **position_overrides) -> dict[str, str]:
    app = build_manage_workflow(fetchers=fetchers or kr_manage_fetchers(),
                                clock=lambda: night_as_of(night)).compile()
    final = app.invoke(manage_initial_state(night, flags=flags, **position_overrides))
    report = write_swing_report_tree(final, swing_root=root / "swing", ticker="005930.KS",
                                     company="삼성전자", mode=C.MODE_MANAGE,
                                     signal_date=final["swing_plan"]["signal_date"],
                                     now=night_as_of(night), cfg=_cfg(root))
    return _files(report)


def _entry_tree(root: Path, final: dict) -> dict[str, str]:
    report = write_swing_report_tree(final, swing_root=root / "swing", ticker="005930.KS",
                                     company="삼성전자", mode=C.MODE_ENTRY,
                                     signal_date=final["swing_plan"]["signal_date"],
                                     now=GOLDEN_NOW, cfg=_cfg(root))
    return _files(report)


def _landmine(t, a) -> DartList:
    return DartList(status="OK", filings=tuple(parse_list(dart_list_payload(
        [("20260921", "유상증자결정", "")]))), detail="", pages_fetched=1)


def _assert_no_rating(files: dict[str, str]) -> None:
    assert files and "complete_report.md" in files
    for rel, text in files.items():
        assert parse_rating(text) == "REVIEW", rel
        assert text.endswith(f"\n{TIER_WORDS_LINE}\n") and text.count(TIER_WORDS_LINE) == 1, rel


def test_the_tier_words_line_names_every_tier_and_no_label():
    assert [w for w in RATINGS_5_TIER if f"{w}," in TIER_WORDS_LINE or f"{w})" in TIER_WORDS_LINE
            ] == list(RATINGS_5_TIER)
    assert _RATING_LINE_RE.match(TIER_WORDS_LINE) is None
    assert _RATING_LABEL_RE.search(TIER_WORDS_LINE) is None
    assert "rating" not in TIER_WORDS_LINE.lower()
    assert reporting.neutralize_report_text(TIER_WORDS_LINE) == TIER_WORDS_LINE
    assert parse_rating(TIER_WORDS_LINE) == "REVIEW"


@pytest.mark.parametrize("case", ["hold", "stop_exit", "landmine_exit", "time_stop_exit",
                                  "mismatch_review", "stale_review", "dev_hold", "dev_exit"])
def test_no_manage_report_file_reads_as_a_rating(tmp_path, case):
    """A manage HOLD, every forced-EXIT kind, a data REVIEW and a --dev REVIEW."""
    dev = C.RunFlags(C.LIVE_OFF, dev=True)
    stale = kr_manage_fetchers(basic={"localTradedAt": "2026-09-28T20:00:00+09:00"})
    files = {
        "hold": lambda: _manage_tree(tmp_path),
        "stop_exit": lambda: _manage_tree(tmp_path, current_stop=77200),
        "landmine_exit": lambda: _manage_tree(
            tmp_path, fetchers=kr_manage_fetchers(dart_disclosures=_landmine)),
        "time_stop_exit": lambda: _manage_tree(tmp_path, N5),
        "mismatch_review": lambda: _manage_tree(tmp_path, sessions_held=4),
        "stale_review": lambda: _manage_tree(tmp_path, STALE_NIGHT, fetchers=stale,
                                             current_stop=80600),
        "dev_hold": lambda: _manage_tree(tmp_path, flags=dev),
        "dev_exit": lambda: _manage_tree(tmp_path, flags=dev, current_stop=77200),
    }[case]()
    assert sorted(files) == ["4_manage/precheck.md", "5_decision/manage.md", "complete_report.md"]
    _assert_no_rating(files)


@pytest.mark.parametrize("case", ["executable_enter", "live_off_shadow", "one_tier_word_prose"])
def test_no_entry_report_file_reads_as_a_rating(tmp_path, monkeypatch, case):
    """A P2 executable ENTER, a LIVE=off shadow, and an ENTER whose advocate prose names one
    tier word ("Buy")."""
    roles = (roles_with({C.ROLE_ADVOCATE: {"text": ONE_TIER_WORD_ADVOCATE}})
             if case == "one_tier_word_prose" else roles_with({}))
    final, _ = _run(monkeypatch, roles, flags=OFF if case == "live_off_shadow" else LIVE_ENTRY)
    assert final["swing_plan"]["action"] == ("NO_TRADE" if case == "live_off_shadow" else "ENTER")
    files = _entry_tree(tmp_path, final)
    if case == "one_tier_word_prose":
        assert ONE_TIER_WORD_ADVOCATE in files["3_debate/advocate.md"]
    _assert_no_rating(files)


@pytest.mark.parametrize("mode", [C.MODE_ENTRY, C.MODE_MANAGE])
def test_the_minimal_report_carries_the_line_too(tmp_path, mode):
    env = schemas.entry_envelope(run_id="7f0c2a9e" * 4, ticker="005930.KS",
                                 trade_date=GOLDEN_NOW.date(), signal_date=GOLDEN_NOW.date(),
                                 generated_at=GOLDEN_NOW, long_term_holding=False,
                                 sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED))
    payload = schemas.build_entry_plan(env, action=C.ACTION_NO_TRADE, decided_by=C.STAGE_RUNNER,
                                       reason_codes=[C.ALREADY_DECIDED],
                                       warnings=[]).model_dump(mode="json")
    report = write_minimal_report(swing_root=tmp_path / "swing", ticker="005930.KS",
                                  company=None, mode=mode, signal_date="2026-09-17",
                                  payload=payload, now=GOLDEN_NOW, note="original plan_id: x")
    _assert_no_rating(_files(report))
