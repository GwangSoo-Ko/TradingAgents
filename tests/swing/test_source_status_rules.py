"""P3-06: every KR list-source status but OK is unverified (spec §3.10, §3.14, §5.5; ruling
R-19, minors K12-K14).

The Pre-Gate refuses an ENTRY (``NOTICES_UNVERIFIED`` / ``DISCLOSURES_UNVERIFIED``) and MANAGE
warns (a degraded HOLD) whenever the KOSCOM notice or the DART source status is anything but
OK: OUT_OF_SCOPE, NOT_PIT, DISABLED and NOT_USED as well as UNAVAILABLE and PARTIAL. A source
left NOT_USED by a build that already failed keeps today's single QUANT_ERROR. ``_worst`` breaks
a severity tie toward the non-OK status, so an OK side never hides the other one.
"""

from __future__ import annotations

import dataclasses

import pytest

from tests.swing._fakes import kr_breakout_fetchers
from tests.swing._llm_states import GOLDEN_NOW, KR_MANAGE_QUOTE_DOWN_HOLD_PLAN_ID, OFF_FLAGS
from tests.swing._manage_runs import ops_store, run_kr_manage, seed_kr_entry
from tests.swing._manage_samples import N3, kr_manage_fetchers, kr_position_state, manage_snapshot
from tradingagents.swing import contract as C
from tradingagents.swing.quant import builder, gates
from tradingagents.swing.quant.builder import build_quant
from tradingagents.swing.quant.types import QuantSnapshot

LIST_SOURCES = (("kr_notices", C.NOTICES_UNVERIFIED), ("dart", C.DISCLOSURES_UNVERIFIED))


@pytest.fixture(scope="module")
def entry_snapshot() -> QuantSnapshot:
    """The realtime 2026-09-17 ENTRY snapshot of the breakout fakes (every KR source OK)."""
    return build_quant("005930.KS", as_of=GOLDEN_NOW, mode=C.MODE_ENTRY, book=None,
                       position=None, track_record="", executable=False,
                       fetchers=kr_breakout_fetchers(), realtime=True)


@pytest.fixture(scope="module")
def n3_snapshot() -> QuantSnapshot:
    """The N3 MANAGE snapshot of the position opened from the KR ENTER (a quiet HOLD night)."""
    return manage_snapshot(N3)


def _with_status(q: QuantSnapshot, key: str, status: str) -> QuantSnapshot:
    return dataclasses.replace(q, sources={**q.sources, key: status})


@pytest.mark.parametrize("status", C.SOURCE_STATUSES)
@pytest.mark.parametrize(("key", "code"), LIST_SOURCES)
def test_entry_pregate_refuses_every_status_but_ok(entry_snapshot, key, code, status):
    q = _with_status(entry_snapshot, key, status)
    assert gates.pregate(q, None, OFF_FLAGS).codes == ((code,) if status != C.SRC_OK else ())


@pytest.mark.parametrize("status", C.SOURCE_STATUSES)
@pytest.mark.parametrize(("key", "code"), LIST_SOURCES)
def test_manage_warns_on_every_status_but_ok(n3_snapshot, key, code, status):
    pre = gates.manage_precheck(_with_status(n3_snapshot, key, status), kr_position_state(N3))
    assert pre.verified is True
    assert pre.codes == ()
    assert pre.warnings == ((code,) if status != C.SRC_OK else ())


def test_a_failed_build_keeps_its_single_quant_error(entry_snapshot):
    q = dataclasses.replace(
        entry_snapshot, quant_error="ValueError: x",
        sources={**entry_snapshot.sources, "kr_notices": C.SRC_NOT_USED, "dart": C.SRC_NOT_USED})
    assert gates.pregate(q, None, OFF_FLAGS).codes == ("QUANT_ERROR",)


@pytest.mark.parametrize(("a", "b", "expected"), [
    (C.SRC_OK, C.SRC_DISABLED, C.SRC_DISABLED),
    (C.SRC_OK, C.SRC_OUT_OF_SCOPE, C.SRC_OUT_OF_SCOPE),
    (C.SRC_OK, C.SRC_NOT_USED, C.SRC_NOT_USED),
    (C.SRC_DISABLED, C.SRC_OK, C.SRC_DISABLED),
    (C.SRC_PARTIAL, C.SRC_OK, C.SRC_PARTIAL),
    (C.SRC_NOT_PIT, C.SRC_PARTIAL, C.SRC_PARTIAL),
    (C.SRC_UNAVAILABLE, C.SRC_PARTIAL, C.SRC_UNAVAILABLE),
    (C.SRC_OK, C.SRC_OK, C.SRC_OK),
])
def test_worst_breaks_ties_toward_the_non_ok_status(a, b, expected):
    assert builder._worst(a, b) == expected


def test_a_raising_kr_quote_in_manage_is_a_degraded_hold(tmp_path, monkeypatch):
    def kr_quote(ticker, as_of):
        raise RuntimeError("naver down")

    fetchers = kr_manage_fetchers(kr_quote=kr_quote)
    q = manage_snapshot(N3, fetchers=fetchers)
    assert q.sources["kr_quote"] == C.SRC_UNAVAILABLE
    state = gates.manage_precheck(q, kr_position_state(N3)).to_state()
    assert (state["verified"], state["codes"], state["warnings"]) == (
        True, [], ["KR_STATUS_UNVERIFIED"])
    seed_kr_entry(monkeypatch, tmp_path)
    p = run_kr_manage(tmp_path, N3, fetchers=fetchers).payload
    assert (p["action"], p["reason_codes"], p["warnings"], p["degraded"]) == (
        "HOLD", ["NO_CHANGE"], ["KR_STATUS_UNVERIFIED"], True)
    assert p["plan_id"] == KR_MANAGE_QUOTE_DOWN_HOLD_PLAN_ID
    manage = [r for r in ops_store(tmp_path).iter_records()
              if r.get("type") == "plan" and r["key"]["mode"] == C.MODE_MANAGE]
    assert [r["claims_key"] for r in manage] == [False]


def test_manage_reads_the_naver_basic_once(monkeypatch, n3_snapshot):
    real = gates._kr_basic
    calls = []

    def counting(q):
        calls.append(q.ticker)
        return real(q)

    monkeypatch.setattr(gates, "_kr_basic", counting)
    gates.manage_precheck(n3_snapshot, kr_position_state(N3))
    assert len(calls) == 1
