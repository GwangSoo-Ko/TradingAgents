"""ENTRY's Naver status must be the signal session's quote (spec §3.1; controller ruling C-9).

At ``2343ba3`` the Pre-Gate accepted any realtime quote that carried ``localTradedAt``: the
expected session follows the quote, so a quote days older than the bars still met a session
inside them and its halt status counted as verified. A quote older than the signal session is
now ``KR_STATUS_UNVERIFIED`` (a blocking Pre-Gate code), before any model call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.swing._fake_llm import ENTER_ROLES, install_fake_llm
from tests.swing._fakes import KR_TICKER, kr_basic_payload, kr_breakout_fetchers
from tests.swing._llm_states import BOOK, GOLDEN_NOW, KR_STALE_QUOTE_NO_TRADE_PLAN_ID
from tradingagents.dataflows.swing_naver import parse_basic
from tradingagents.swing import contract as C
from tradingagents.swing.config import build_swing_config
from tradingagents.swing.graph import SwingTradingGraph
from tradingagents.swing.quant import gates
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.rules import RULES
from tradingagents.swing.store import SwingStore, operational_store_path

RUN_ID = "c9" * 16
OWN_NIGHT = "2026-09-17T20:00:00+09:00"
OLDER = ("2026-09-16T20:00:00+09:00", "2026-09-11T15:30:00+09:00")


def _quote_at(stamp: str):
    payload = kr_basic_payload()
    payload["localTradedAt"] = stamp
    return lambda ticker, as_of: parse_basic("005930", payload)


def _snapshot(stamp: str, *, realtime: bool = True, executable: bool = False):
    return build_quant(KR_TICKER, as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=BOOK.book,
                       position=None, track_record="", executable=executable, realtime=realtime,
                       fetchers=kr_breakout_fetchers(kr_quote=_quote_at(stamp)))


@pytest.mark.parametrize("flags", [
    C.RunFlags(C.LIVE_ENTRY),
    C.RunFlags(C.LIVE_OFF),
    C.RunFlags(C.LIVE_OFF, quant_only=True),
    C.RunFlags(C.LIVE_ENTRY, dev=True),
], ids=["live-entry", "live-off", "live-off-quant-only", "live-entry-dev"])
@pytest.mark.parametrize("stamp", OLDER)
def test_an_older_quote_is_status_unverified(stamp, flags):
    """C-9 holds on every realtime KR ENTRY night, executable or not (final review M6): the
    LIVE=off and quant-only nights are the shadow-gate baseline of LIVE=entry. Break: apply the
    rule only when ``C.is_executable`` -- a LIVE=off shadow ENTERs on a quote LIVE=entry refuses."""
    executable = C.is_executable(flags, C.MARKET_KR, RULES.live_markets)
    q = _snapshot(stamp, executable=executable)
    assert (q.signal_date, q.data.stale) == ("2026-09-17", False)
    result = gates.pregate(q, BOOK.book, flags)
    assert C.KR_STATUS_UNVERIFIED in result.codes and result.degraded is True


def test_the_nights_own_quote_still_verifies():
    q = _snapshot(OWN_NIGHT)
    assert C.KR_STATUS_UNVERIFIED not in gates.pregate(q, BOOK.book, C.RunFlags(C.LIVE_ENTRY)).codes


def test_a_historical_run_never_reads_the_quote_date():
    q = _snapshot(OLDER[1], realtime=False)
    assert q.kr.local_traded_at is None and q.kr.status_verified is True
    flags = C.RunFlags(C.LIVE_OFF, quant_only=True, historical=True)
    assert C.KR_STATUS_UNVERIFIED not in gates.pregate(q, BOOK.book, flags).codes


def _env(root: Path) -> dict[str, str]:
    return {C.ENV_RESULTS_DIR: str(root / "results"), C.ENV_CACHE_DIR: str(root / "cache")}


def test_an_older_quote_blocks_a_live_entry_before_any_model_call(tmp_path, monkeypatch):
    book = install_fake_llm(monkeypatch, ENTER_ROLES)
    flags = C.RunFlags(C.LIVE_ENTRY)
    store = SwingStore(operational_store_path(tmp_path / "results" / "swing"))
    graph = SwingTradingGraph(build_swing_config(_env(tmp_path), flags), store=store,
                              ops_store=store, clock=lambda: GOLDEN_NOW,
                              fetchers=kr_breakout_fetchers(kr_quote=_quote_at(OLDER[0])))
    result = graph.run_entry(KR_TICKER, "2026-09-17", as_of=GOLDEN_NOW, book=BOOK, flags=flags,
                             run_id=RUN_ID)
    p = result.payload
    assert (p["action"], p["decided_by"], p["reason_codes"]) == (
        "NO_TRADE", "PRE_GATE", ["KR_STATUS_UNVERIFIED"])
    assert p["degraded"] is True and p["shadow"] is None
    assert p["plan_id"] == KR_STALE_QUOTE_NO_TRADE_PLAN_ID
    assert book.calls == []
    assert [r["claims_key"] for r in store.iter_records()] == [False]
