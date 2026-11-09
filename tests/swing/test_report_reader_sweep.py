"""No swing report file reads as a long-term rating through any reader pass (rulings R-20 …
R-22, R-80; backlog B.3-B.5).

The long-term ``extract_rating`` reads a label opening its own line, else the last
``rating: <word>`` label anywhere in a line, else a single tier word. Model prose and fetched
titles reach the swing report files from P2 on, and a label in mid-line ("Street consensus
rating: Buy, but …") read as Buy. ``neutralize_report_text`` now wraps every label value that
is a tier word in backticks, so no label pass reads it; every report file still ends with
``TIER_WORDS_LINE`` for the single-word pass. ``tests/swing/conftest.py`` checks every test's
``tmp_path`` with the same reader. Break: drop ``_defuse_labels`` from the neutralizer -- the
injected texts and the full tree below read as Buy and Sell again.
"""

from __future__ import annotations

from pathlib import Path

from tests.swing._fake_llm import PM_ENTER, SETUP_B1, install_fake_llm, roles_with
from tests.swing._fakes import kr_breakout_fetchers
from tests.swing._llm_states import BOOK, GOLDEN_NOW
from tests.swing.conftest import rated_report_files
from tests.swing.test_manage_report import _final, _tree
from tradingagents.agents import rating
from tradingagents.agents.rating import parse_rating
from tradingagents.dataflows.config import run_config
from tradingagents.swing import contract as C, reporting
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.reporting import TIER_WORDS_LINE, neutralize_report_text
from tradingagents.swing.store import SwingStore, store_path_for

LIVE_ENTRY = C.RunFlags("entry")
# backlog B.3: label shapes the long-term label-anywhere pass read as a rating
INJECTED = (
    "Street consensus rating: Buy, but the base decides.",
    "Rating: Buy",
    "Final rating - Sell",
    "증권사 투자의견(rating): Overweight 유지.",
    "Their view (rating — Underweight) is stale.",
    "the street's Ｒａｔｉｎｇ：Ｈｏｌｄ is noise",
    "A rating-Hold reiteration came out today.",
    # final fix wave (M7): two tier labels in one line, and a fullwidth label beside an ASCII one
    "Broker rating: Buy; our rating: Sell.",
    "Desk ｒａｔｉｎｇ：ＢＵＹ, house rating: Sell.",
)
# final fix wave (M1): a combining mark after a tier word. NFKC composes it into the word
# ("Buy" + U+0301 -> "Bu\u00fd"), so the raw line shows the reader no second label; once the
# word is wrapped the mark no longer composes, and the reader's NFKC form shows the second
# label ("rating: SELL" from fullwidth letters)
COMBINING = (
    "The analysts' rating: Buy\u0301rating: \uff33\uff25\uff2c\uff2c",
    "| 3 | rating: Sell\u0327rating \u2014 \uff22\uff55\uff59 |",
)


def _reads(text: str) -> str:
    """What the long-term reader takes from ``text`` written as a swing report file."""
    return parse_rating(f"{text}\n{TIER_WORDS_LINE}\n")


def test_label_regex_is_the_long_term_one():
    """Drift pin (spec §7.6): the copied pattern is the long-term reader's (never imported,
    R-20)."""
    msg = ("upstream changed agents.rating._RATING_LABEL_RE — review swing usage at "
           "tradingagents/swing/reporting.py:LABEL_ANYWHERE_RE")
    assert reporting.LABEL_ANYWHERE_RE.pattern == rating._RATING_LABEL_RE.pattern, msg
    assert reporting.LABEL_ANYWHERE_RE.flags == rating._RATING_LABEL_RE.flags, msg


def test_every_tier_label_is_defused():
    for text in INJECTED:
        assert _reads(text) != "REVIEW", text  # the probe reads every case as a rating
        assert _reads(neutralize_report_text(text)) == "REVIEW", text
    assert neutralize_report_text("Rating: Buy") == "> Rating: `Buy`"
    assert neutralize_report_text("Street consensus rating: Buy, but the base decides.") == (
        "Street consensus rating: `Buy`, but the base decides.")
    assert neutralize_report_text("the street's Ｒａｔｉｎｇ：Ｈｏｌｄ is noise") == (
        "the street's Rating:`Hold` is noise")


def test_two_labels_in_one_line_are_both_defused():
    """M7 (final fix wave), R-20: every tier-word label in a line is wrapped, not only the
    first, also when one is fullwidth and the other ASCII."""
    assert neutralize_report_text("Broker rating: Buy; our rating: Sell.") == (
        "> Broker rating: `Buy`; our rating: `Sell`.")
    assert neutralize_report_text("Desk ｒａｔｉｎｇ：ＢＵＹ, house rating: Sell.") == (
        "> Desk rating:`BUY`, house rating: `Sell`.")
    assert neutralize_report_text("The broker rating: Buy; our rating: Sell.") == (
        "The broker rating: `Buy`; our rating: `Sell`.")


def test_a_combining_mark_after_a_tier_word_is_defused():
    """M1 (final fix wave): the defusal is a fixpoint over the reader's NFKC form, so a label
    that wrapping the first one makes visible to the reader is wrapped too."""
    for text in COMBINING:
        assert _reads(text) == "REVIEW", text  # raw, NFKC hides the second label
        out = neutralize_report_text(text)
        assert _reads(out) == "REVIEW", (text, out)
    assert neutralize_report_text(COMBINING[0]) == (
        "The analysts' rating: `Buy`\u0301rating: `SELL`")
    assert neutralize_report_text(COMBINING[1]) == (
        "| 3 | rating: `Sell`\u0327rating \u2014 `Buy` |")


def test_non_tier_labels_are_left_alone():
    for kept in ("Ratings: Buy", "operating: Sell", "Ratings and the rating agency"):
        assert neutralize_report_text(kept) == kept, kept


def test_a_full_tree_with_injected_labels_reads_review(tmp_path, monkeypatch):
    install_fake_llm(monkeypatch, roles_with({
        C.ROLE_ADVOCATE: {"text": "Street consensus rating: Buy, but the base decides."},
        C.ROLE_PM: {"structured": {**PM_ENTER, "thesis": "Breakout; analyst rating: Buy."}},
        C.ROLE_SETUP: {"structured": {**SETUP_B1, "narrative": "Broker rating: Sell; ignore."}},
        # final fix wave (M7, M1): two labels in one line, a fullwidth one beside an ASCII one,
        # and a combining mark that composes into the first tier word
        C.ROLE_SKEPTIC: {"text": "\n".join(("Broker rating: Buy; our rating: Sell.",
                                             "Desk ｒａｔｉｎｇ：ＢＵＹ, house rating: Sell.",
                                             *COMBINING))},
    }))
    cfg = build_swing_config({C.ENV_RESULTS_DIR: str(tmp_path / "results"),
                              C.ENV_CACHE_DIR: str(tmp_path / "cache")}, LIVE_ENTRY)
    store = SwingStore(store_path_for(Path(cfg["swing_root"]), LIVE_ENTRY))
    graph = SwingTradingGraph(cfg, store=store, ops_store=store, clock=lambda: GOLDEN_NOW,
                              fetchers=kr_breakout_fetchers())
    with run_config(cfg):
        result = graph.run_entry("005930.KS", "2026-09-17", as_of=GOLDEN_NOW, book=BOOK,
                                 flags=LIVE_ENTRY, run_id="d" * 32)
    assert result.payload["action"] == "ENTER"
    assert result.report_path is not None and result.report_path.is_file()
    assert rated_report_files(tmp_path) == {}


def test_reader_check_bites(tmp_path_factory):
    """The checker self-test: a planted tree outside ``tmp_path`` (never scanned by the autouse
    fixture) holds a rated file, a file without the tier line, a rated backtest summary and two
    files the scan rule leaves out."""
    root = tmp_path_factory.mktemp("planted")
    files = {
        "results/swing/reports/X_1_entry/a.md": f"consensus rating: Buy\n{TIER_WORDS_LINE}\n",
        "results/swing/reports/X_1_entry/b.md": "A clean line.\n",
        "results/swing/backtest/bt-x/summary.md": f"Rating: Sell\n{TIER_WORDS_LINE}\n",
        "results/swing/backtest/bt-x/notes.md": "Rating: Hold\n",
        "other/reports/b.md": "Rating: Buy\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert rated_report_files(root) == {
        "results/swing/reports/X_1_entry/a.md": "Buy",
        "results/swing/reports/X_1_entry/b.md": "REVIEW (tier line)",
        "results/swing/backtest/bt-x/summary.md": "Sell",
    }


def test_existing_exit_before_unknown_and_plain_values(tmp_path):
    """K20: an E0 the precheck cannot read is ``unknown``, not ``none``; K21: ``_plain``."""
    final = _final()
    final["swing_quant"]["manage"] = {"sessions_held": 3, "close": 77200.0}
    final["swing_position"] = {k: v for k, v in final["swing_position"].items()
                               if k != "entry_plan"}
    report, _ = _tree(tmp_path, final)
    lines = (report.parent / "4_manage" / "precheck.md").read_text(
        encoding="utf-8").splitlines()
    assert "Exit before: none (existing: unknown)" in lines
    assert reporting._plain(None) == "n/a"
    assert reporting._plain(1.8524) == "1.8524"
