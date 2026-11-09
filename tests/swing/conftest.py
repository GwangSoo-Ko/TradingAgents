"""Fixtures shared by every test under ``tests/swing``.

Since P1 the runner calls ``configure_yfinance_cache`` (``yfinance.set_tz_cache_location``)
in-process, which moves yfinance's tz, cookie and ISIN sqlite caches for the whole
interpreter. Each test gets the location back so a later test (swing or long-term) never
writes into an earlier test's deleted ``tmp_path``.

From P4A every test that uses ``tmp_path`` is also checked by the long-term rating reader: no
swing report file it wrote may read as a five-tier rating (rulings R-21, R-80).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yfinance
import yfinance.cache

from tradingagents.agents.rating import parse_rating
from tradingagents.swing.reporting import TIER_WORDS_LINE


@pytest.fixture(autouse=True)
def _restore_yfinance_cache_location():
    previous = yfinance.cache._TzDBManager.get_location()
    yield
    yfinance.set_tz_cache_location(previous)


def swing_report_files(root: Path) -> list[Path]:
    """Every swing report ``*.md`` under ``root`` (ruling R-80): a file whose path below ``root``
    has a ``swing`` part and either a ``reports`` part (``<swing_root>/reports/...``,
    ``<swing_root>/backtest/<id>/reports/...``) or a ``backtest`` part and the name
    ``summary.md``."""
    found = []
    for path in root.rglob("*.md"):
        parts = path.relative_to(root).parts
        if "swing" in parts and ("reports" in parts
                                 or ("backtest" in parts and path.name == "summary.md")):
            found.append(path)
    return sorted(found)


def rated_report_files(root: Path) -> dict[str, str]:
    """``{relative posix path: what the long-term reader reads}`` for every swing report file
    under ``root`` that reads other than ``REVIEW`` (``parse_rating``, all three passes) or does
    not end with ``"\\n" + TIER_WORDS_LINE + "\\n"`` holding that line once (then the value is
    ``"<rating> (tier line)"``); ``{}`` when every file is clean."""
    out = {}
    for path in swing_report_files(root):
        text = path.read_text(encoding="utf-8")
        rating = parse_rating(text)
        ending = text.endswith(f"\n{TIER_WORDS_LINE}\n") and text.count(TIER_WORDS_LINE) == 1
        if rating != "REVIEW" or not ending:
            out[path.relative_to(root).as_posix()] = rating if ending else f"{rating} (tier line)"
    return out


@pytest.fixture(autouse=True)
def _no_swing_report_reads_as_a_rating(request):
    """Rulings R-21, R-80: after every test that used ``tmp_path``, no swing report file in it
    reads as a long-term rating and each ends with the tier-words line.

    ``tests/conftest.py``'s autouse ``_own_cli_prefs`` requests ``tmp_path`` before this
    fixture, so ``tmp_path`` is torn down after this check runs."""
    yield
    if "tmp_path" not in request.fixturenames:
        return
    assert rated_report_files(request.getfixturevalue("tmp_path")) == {}
