"""Write the frozen swing scenario fixtures served by ``tests/swing_contract/_fake_swing_data.py``.

``python -m tests.swing_contract.fixtures.gen_swing_fixtures --write`` regenerates
``bars/``, ``naver/``, ``dart/``, ``yahoo/`` and ``social/`` (P2: the Reddit and StockTwits
answers of the reused sentiment node) under this directory from
``tests/swing/_synthetic.py`` and the ``tests/swing/_fakes.py`` payload builders; review the
diff before committing. ``test_fixtures_are_regenerable`` fails when the committed files drift
from this generator. Prices are written with ``repr`` so every float reads back bit-identical
(``read_csv(float_precision="round_trip")``) and the subprocess sees exactly the in-process
frames.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

from tests.swing import _fakes
from tests.swing._synthetic import (
    kr_breakout_frame,
    kr_index_frame,
    us_breakout_frame,
    us_index_frame,
)

FIXTURES_DIR = Path(__file__).resolve().parent
PRICE_COLUMNS = ("Open", "High", "Low", "Close", "Adj Close")
CORPCODE_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    "<result><list><corp_code>00999901</corp_code><corp_name>삼성전자</corp_name>"
    "<stock_code>005930</stock_code><modify_date>20260101</modify_date></list></result>\n"
)
KR_NOTICE = ("2026-08-01T17:00:00", "삼성전자(주) 주주총회소집결의")
KR_NEWS = ("202609171530", "삼성전자, 신규 라인 가동")
# P3 manage scenarios: DART B filings that arrive after the 2026-09-17 entry run
KR_LANDMINE = ("20260921", "유상증자결정", "")
KR_CORP_ACTION = ("20260921", "주식분할결정", "")
INSTRUMENTS = {"ACME": {"currency": "USD", "longName": "Acme Corp", "quoteType": "EQUITY"}}
ACME_EARNINGS = {"dates": ["2026-10-29T16:30:00-04:00", "2026-07-29T16:30:00-04:00"],
                 "symbol": "ACME"}
KR_DISCUSSION = {"result": {"posts": [{
    "title": "신규 라인 기대", "contentSwReplaced": "기대감이 크다",
    "writtenAt": "2026-09-17T18:00:00", "recommendCount": 3, "notRecommendCount": 1,
    "replyDepth": 0, "isCleanbotPassed": True,
}]}}
REDDIT_EMPTY_FEED = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<feed xmlns="http://www.w3.org/2005/Atom"></feed>\n')
STOCKTWITS_EMPTY = {"messages": []}


def bars_csv(frame: pd.DataFrame) -> str:
    lines = ["Date," + ",".join(PRICE_COLUMNS) + ",Volume"]
    for ts, row in frame.iterrows():
        prices = ",".join(repr(float(row[col])) for col in PRICE_COLUMNS)
        lines.append(f"{pd.Timestamp(ts).date().isoformat()},{prices},{int(row['Volume'])}")
    return "\n".join(lines) + "\n"


def json_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def fixture_files() -> dict[str, str]:
    """Relative path → exact file text, for every swing scenario fixture."""
    return {
        "bars/005930.KS.csv": bars_csv(kr_breakout_frame(with_future=True)),
        "bars/_KS11.csv": bars_csv(kr_index_frame(with_future=True)),
        "bars/ACME.csv": bars_csv(us_breakout_frame(partial_today=True)),
        "bars/SPY.csv": bars_csv(us_index_frame(partial_today=True)),
        "naver/basic_005930.json": json_text(_fakes.kr_basic_payload()),
        "naver/disclosure_005930.json": json_text(_fakes.kr_disclosure_payload([KR_NOTICE])),
        "naver/news_005930.json": json_text(_fakes.kr_news_payload([KR_NEWS])),
        "naver/discussion_005930.json": json_text(KR_DISCUSSION),
        "dart/corpcode.xml": CORPCODE_XML,
        "dart/list_B_013.json": json_text(_fakes.dart_list_payload([], status="013")),
        "dart/list_I_005930.json": json_text(_fakes.dart_list_payload(_fakes.KR_I_FILINGS)),
        "dart/list_020.json": json_text(_fakes.dart_list_payload([], status="020")),
        "dart/list_B_landmine_005930.json": json_text(_fakes.dart_list_payload([KR_LANDMINE])),
        "dart/list_B_corp_action_005930.json": json_text(
            _fakes.dart_list_payload([KR_CORP_ACTION])),
        "yahoo/instruments.json": json_text(INSTRUMENTS),
        "yahoo/earnings_ACME.json": json_text(ACME_EARNINGS),
        "social/reddit_search.rss": REDDIT_EMPTY_FEED,
        "social/stocktwits_ACME.json": json_text(STOCKTWITS_EMPTY),
    }


def write_fixtures(target: Path = FIXTURES_DIR) -> list[Path]:
    written = []
    for rel, text in fixture_files().items():
        path = Path(target) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate the swing P1 scenario fixtures.")
    parser.add_argument("--write", action="store_true",
                        help="write into tests/swing_contract/fixtures")
    if not parser.parse_args(argv).write:
        parser.print_help(sys.stderr)
        return 2
    for path in write_fixtures():
        sys.stderr.write(f"wrote {path.relative_to(FIXTURES_DIR)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
