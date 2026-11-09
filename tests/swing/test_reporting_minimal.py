"""Swing minimal report: content, path grammar, no overwrite, no Rating: label (§6.1, §5.6 step 8)."""

from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from tradingagents.swing import contract as C, reporting, schemas

GOLDEN_NOW = datetime(2026, 9, 17, 23, 0, tzinfo=ZoneInfo("Asia/Seoul"))
RUN_ID = "7f0c2a9e4b1d4c3a8e5f6a7b8c9d0e1f"
DAY = date(2026, 9, 17)
REPORT_PATH_RE = re.compile(r"^/.+/reports/(?P<t>[A-Za-z0-9._^=+-]+)_(?P<stamp>\d{8}_\d{6})_"
                            r"(?P<mode>entry|manage)/complete_report\.md$")
RATING_LABEL_RE = re.compile(r"(?im)^[\s*_#]*(?:\w+\s+)?rating\b")


def _review_payload() -> dict:
    env = schemas.entry_envelope(run_id=RUN_ID, ticker="005930.KS", trade_date=DAY,
                                 signal_date=DAY, generated_at=GOLDEN_NOW,
                                 long_term_holding=False,
                                 sources=dict.fromkeys(C.SOURCE_KEYS, C.SRC_NOT_USED))
    return schemas.build_entry_plan(env, action=C.ACTION_REVIEW, decided_by=C.STAGE_RUNNER,
                                    reason_codes=[C.PIPELINE_NOT_READY],
                                    warnings=[]).model_dump(mode="json")


def _write(tmp_path, payload=None, now=GOLDEN_NOW, **kw):
    return reporting.write_minimal_report(swing_root=tmp_path / "swing", ticker="005930.KS",
                                          company=kw.pop("company", None), mode=C.MODE_ENTRY,
                                          signal_date="2026-09-17",
                                          payload=payload or _review_payload(), now=now, **kw)


def test_minimal_report_content(tmp_path):
    payload = _review_payload()
    text = _write(tmp_path, payload).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "# Swing Trading Report: 005930.KS — entry 2026-09-17"
    assert "**Swing Decision**: REVIEW (decided by RUNNER; degraded: yes)" in lines
    assert f"**Plan ID**: {payload['plan_id']}" in lines
    rows = [line for line in lines if line.startswith("| PIPELINE_NOT_READY |")]
    assert len(rows) == 1 and "not implemented yet" in rows[0]
    assert "**Warnings**" in lines and "(none)" in lines
    assert text.endswith("\n")


def test_note_line_is_optional(tmp_path):
    with_note = _write(tmp_path, note="original plan sw1-0123456789abcdef")
    assert "**Note**: original plan sw1-0123456789abcdef" in with_note.read_text(encoding="utf-8")
    assert "**Note**" not in _write(tmp_path).read_text(encoding="utf-8")


def test_report_path_matches_contract_regex(tmp_path):
    path = _write(tmp_path)
    m = REPORT_PATH_RE.match(str(path))
    assert m, path
    assert (m["t"], m["stamp"], m["mode"]) == ("005930.KS", "20260917_230000", "entry")
    assert path.parent.parent == tmp_path / "swing" / "reports"


def test_stamp_is_kst_whatever_the_clock_zone(tmp_path):
    same_instant = GOLDEN_NOW.astimezone(ZoneInfo("America/New_York"))
    assert "_20260917_230000_entry" in str(_write(tmp_path, now=same_instant))


def test_report_dir_never_overwrites(tmp_path):
    first = _write(tmp_path)
    first_text = first.read_text(encoding="utf-8")
    second = _write(tmp_path, note="second run")
    assert first.parent.name == "005930.KS_20260917_230000_entry"
    assert second.parent.name == "005930.KS_20260917_230001_entry"
    assert first.read_text(encoding="utf-8") == first_text


def test_no_rating_label(tmp_path):
    assert RATING_LABEL_RE.search(_write(tmp_path).read_text(encoding="utf-8")) is None
    assert RATING_LABEL_RE.search("**Rating**: Buy") is not None      # the checker bites


def test_report_label_uses_company():
    assert reporting.report_label("005930.KS", "삼성전자") == "삼성전자 (005930.KS)"
    assert reporting.report_label("005930.KS", None) == "005930.KS"


def test_unsafe_ticker_and_mode_are_refused(tmp_path):
    with pytest.raises(ValueError):
        reporting.report_dir_for(tmp_path, "../x", C.MODE_ENTRY, GOLDEN_NOW)
    with pytest.raises(ValueError):
        reporting.report_dir_for(tmp_path, "005930.KS", C.MODE_SETTLE, GOLDEN_NOW)
    assert not (tmp_path / "reports").exists()
