"""Swing P2 subprocess contract: LLM ENTRY (KR ENTER with LIVE=entry, the LIVE=off shadow, US
MARKET_SHADOW_ONLY), PM miss REVIEW, Critic reject, replay without the model, the run alarm
inside a model call, SWING_STATS.llm and long-term reader isolation.

Every scenario runs the real runner in a subprocess through ``harness_swing.run_swing`` in the
bootstrap's library mode (``swing_llm`` in the spec: snapshot, neutralize, import, the
alpha-pulse harness's factory fake, ``runner.main``), with the swing fake data layer and the
routes of the reused sentiment node's sources, so the quant layer, the reused long-term
sentiment node, every swing agent, the validator, the store and the report writer run for
real. Expected values are literals or the golden constants of ``tests/swing/_llm_states.py``
(ruling R-58). Each docstring names the production change the test catches (mutation rule).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from tests.alphapulse_contract import contract_reader
from tests.swing._fake_llm import ENTER_ROLES, roles_with
from tests.swing._llm_states import (
    GOLDEN_SHADOW,
    KR_CRITIC_REJECT_SHADOW_PLAN_ID,
    KR_ENTER_PLAN_ID,
    KR_PM_MISS_PLAN_ID,
    KR_SHADOW_PLAN_ID,
    MARKET_REF,
    US_SHADOW_PLAN_ID,
)
from tests.swing_contract.harness_swing import (
    DECISION_LINE_RE,
    EXAMPLE_BOOK,
    FIXED_NOW,
    PLAN_LINE_RE,
    REPORT_LINE_RE,
    SwingProc,
    run_swing,
)
from tradingagents.swing import contract as C

DART_KEY = "test-key-123"
KR_ENTRY = ["entry", "005930.KS", "20260917"]
US_ENTRY = ["entry", "ACME", "20260917"]
B1 = {key: value for key, value in GOLDEN_SHADOW.items() if key != "pm_decision"}
EIGHT_ROLES = sorted(ENTER_ROLES)
EXECUTION_FIELDS = ("entry", "stop", "target", "exit_rules", "sizing")
QUICK_BLOCK = ("anthropic", "claude-sonnet-5-5",
               {"effort": "high", "max_tokens": 32000, "thinking": "adaptive"})
DEEP_BLOCK = ("anthropic", "claude-opus-5-5",
              {"effort": "xhigh", "max_tokens": 32000, "thinking": "adaptive"})
CRITIC_REJECT = {"verdict": "reject", "concern_codes": ["gap_risk"],
                 "critique": "A gap over the open would skip the stop."}
PM_FAILS = {C.ROLE_PM: {"structured": "fail"}}


def _run(tmp_path, name: str, argv: list[str], *, roles: dict = ENTER_ROLES,
         delay_s: dict | None = None, live: str = "", fixed: bool = False,
         patches: dict | None = None, book: str | None = EXAMPLE_BOOK,
         timeout: float = 300) -> SwingProc:
    """One library-mode run in ``tmp_path/name`` (reused by later calls with the same name)."""
    swing_llm: dict = {"roles": roles}
    if delay_s is not None:
        swing_llm["delay_s"] = delay_s
    spec: dict = {"swing_data": {"dart_b_status": "013"}, "swing_llm": swing_llm}
    if fixed:
        spec["fixed_clock"] = FIXED_NOW
    return run_swing(tmp_path, argv, run_dir=tmp_path / name, now=None if fixed else FIXED_NOW,
                     live=live, book=book, extra={"DART_API_KEY": DART_KEY}, patches=patches,
                     swing_spec=spec, timeout=timeout)


def _entry(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 3, proc.lines
    assert DECISION_LINE_RE.match(proc.lines[0])
    assert PLAN_LINE_RE.match(proc.lines[1])
    assert REPORT_LINE_RE.match(proc.lines[2])
    assert proc.captures["bootstrap_mode"] == "library"
    assert proc.captures["network"]["blocked"] == []
    assert proc.captures["network"]["unrouted"] == []
    return proc.payload


def _store_lines(path) -> list[str]:
    """The store's lines split on ``"\\n"`` only, as ``SwingStore`` reads them: a PM thesis may
    hold U+2028 or NEL, which ``str.splitlines`` would split inside a record."""
    return [row for row in path.read_text(encoding="utf-8").split("\n") if row.strip()]


def _records(proc: SwingProc) -> list[dict]:
    path = proc.run_dir / "results" / "swing" / "store" / "swing_store.jsonl"
    return [json.loads(row) for row in _store_lines(path)]


def _stats(proc: SwingProc) -> dict:
    [line] = [row for row in proc.stderr.splitlines() if row.startswith(C.STATS_PREFIX)]
    return json.loads(line[len(C.STATS_PREFIX):])


def _constructions(proc: SwingProc) -> list[tuple]:
    return [(c["provider"], c["model"], c["kwargs"]) for c in proc.captures["llm_constructions"]]


def _source_rules(proc: SwingProc, lib: str) -> set[str]:
    return {c["rule"] for c in proc.captures["data_calls"] if c.get("lib") == lib}


def _assert_home_and_roots_untouched(proc: SwingProc) -> None:
    """I4/I8 on the LLM path: nothing under HOME, nothing next to the swing trees."""
    home = proc.run_dir / "home"
    assert sorted(home.rglob("*")) == []
    for root in ("cache", "results"):
        assert [p.name for p in (proc.run_dir / root).iterdir()] == ["swing"], root


def test_kr_enter_live_entry_contract(tmp_path):
    """Break: drop the LIVE=entry branch of the validator's execution gate, or force the tool
    call (`tool_choice` "any"/"tool", which the harness answers with the API's 400) in a swing
    structured call -- the run prints NO_TRADE or REVIEW instead of the golden ENTER."""
    proc = _run(tmp_path, "kr-enter", KR_ENTRY, live="entry", fixed=True)
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: ENTER"
    assert payload["plan_id"] == KR_ENTER_PLAN_ID
    assert (payload["action"], payload["decided_by"], payload["reason_codes"],
            payload["warnings"], payload["degraded"]) == ("ENTER", "PM", [], [], False)
    assert {key: payload[key] for key in B1} == B1 and payload["shadow"] is None
    assert payload["setup_score"] == 80
    assert payload["market_ref"] == MARKET_REF
    assert payload["sources"] == dict.fromkeys(C.SOURCE_KEYS, C.SRC_OK)
    assert payload["generated_at"] == "2026-09-17T23:00:00+09:00"
    calls = proc.captures["llm_calls"]
    assert sorted(c["role"] for c in calls) == EIGHT_ROLES
    assert not any("raised" in (c.get("reply") or {}) for c in calls)
    assert sorted(_constructions(proc), key=lambda c: c[1]) == [DEEP_BLOCK, QUICK_BLOCK]
    assert "naver discussion" in _source_rules(proc, "http")
    assert _source_rules(proc, "urllib") == {"reddit search"}  # StockTwits skips KR tickers
    [record] = _records(proc)
    assert record["claims_key"] is True and record["eval_source"] == "ENTER"
    assert record["bracket_for_eval"] == B1
    _assert_home_and_roots_untouched(proc)


def test_kr_live_off_shadow_equals_the_enter_fields(tmp_path):
    """Break: copy another bracket (or the reduced tier) into the LIVE=off shadow, or let
    LIVE=off print the executable ENTER -- the shadow stops matching the golden ENTER fields."""
    proc = _run(tmp_path, "kr-off", KR_ENTRY)
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert (payload["reason_codes"], payload["decided_by"], payload["degraded"]) == (
        ["ENTRY_DISABLED"], "VALIDATOR", False)
    assert payload["plan_id"] == KR_SHADOW_PLAN_ID
    assert payload["shadow"]["pm_decision"] == "ENTER"
    assert {key: value for key, value in payload["shadow"].items() if key != "pm_decision"} == B1
    assert all(payload[field] is None for field in EXECUTION_FIELDS)
    assert (payload["bracket_id"], payload["setup"], payload["setup_score"], payload["rr_net"]) == (
        "B1", "BREAKOUT", 80, 2.92)
    [record] = _records(proc)
    assert record["claims_key"] is True and record["eval_source"] == "SHADOW"


def test_us_live_entry_is_market_shadow_only_contract(tmp_path):
    """Break: add US to the executable markets, or drop TOO_LATE from the execution gates at
    the 23:00 KST cadence -- a US standard run prints ENTER or other codes."""
    proc = _run(tmp_path, "us", US_ENTRY, live="entry", fixed=True)
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert payload["reason_codes"] == ["MARKET_SHADOW_ONLY", "TOO_LATE"]
    assert payload["decided_by"] == "VALIDATOR" and payload["plan_id"] == US_SHADOW_PLAN_ID
    shadow = payload["shadow"]
    assert shadow["pm_decision"] == "ENTER" and shadow["bracket_id"] == "B1"
    assert (shadow["entry"]["trigger_price"], shadow["entry"]["limit_price"]) == (121.11, 121.77)
    assert (shadow["stop"]["price"], shadow["target"]["price"]) == (119.57, 129.14)
    assert shadow["sizing"]["risk_per_share"] == 2.33
    assert payload["signal_date"] == "2026-09-16"
    assert _source_rules(proc, "urllib") == {"reddit search", "stocktwits ACME"}
    _assert_home_and_roots_untouched(proc)


def test_pm_miss_is_review_json_contract(tmp_path):
    """Break: retry the PM in free text, or claim the key on a PM miss -- the run prints a
    plan the model never validated, or the next run replays a REVIEW."""
    proc = _run(tmp_path, "pm-miss", KR_ENTRY, roles=roles_with(PM_FAILS))
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: REVIEW"
    assert (payload["reason_codes"], payload["decided_by"], payload["degraded"]) == (
        ["PM_MISS"], "PM", True)
    assert payload["plan_id"] == KR_PM_MISS_PLAN_ID
    assert all(payload[field] is None for field in (*EXECUTION_FIELDS, "shadow", "bracket_id"))
    [record] = _records(proc)
    assert record["claims_key"] is False
    llm = _stats(proc)["llm"]
    assert llm["misses"] == [{"role": "swing_portfolio_manager", "miss_code": "NO_TOOL_CALL",
                              "detail": {"schema_calls": 0, "stop_reason": None,
                                         "output_tokens": None, "reask": {"kind": "no_call"}}}]
    pm_calls = [c for c in proc.captures["llm_calls"] if c["role"] == C.ROLE_PM]
    assert [c["kind"] for c in pm_calls] == ["structured", "structured"]


def test_critic_reject_contract(tmp_path):
    """Break: end the run at a Critic reject, or let a reject leave the tier standard -- the PM
    is not called after a rejection, or the shadow plan and its record keep the standard tier."""
    proc = _run(tmp_path, "reject", KR_ENTRY,
                roles=roles_with({C.ROLE_CRITIC: {"structured": CRITIC_REJECT}}))
    payload = _entry(proc)
    assert proc.lines[0] == "SWING_DECISION: NO_TRADE"
    assert (payload["reason_codes"], payload["decided_by"], payload["degraded"]) == (
        ["ENTRY_DISABLED"], "VALIDATOR", False)
    assert payload["warnings"] == ["TIER_REDUCED_CRITIC"]
    assert payload["shadow"]["pm_decision"] == "ENTER"
    assert payload["plan_id"] == KR_CRITIC_REJECT_SHADOW_PLAN_ID
    roles = [c["role"] for c in proc.captures["llm_calls"]]
    assert sorted(roles) == sorted(EIGHT_ROLES)
    [record] = _records(proc)
    assert record["claims_key"] is True and record["eval_source"] == "SHADOW"
    assert record["bracket_for_eval"] == {
        k: v for k, v in payload["shadow"].items() if k != "pm_decision"}
    assert record["bracket_for_eval"]["sizing"]["tier"] == "reduced"


def test_replay_same_plan_id_without_llm_contract(tmp_path):
    """Break: build the workflow (or any LLM client) before the replay check in
    SwingTradingGraph.run_entry -- the second run of the night constructs clients or calls the
    model before answering with the stored plan."""
    first = _run(tmp_path, "replay", KR_ENTRY)
    _entry(first)
    assert not any(row.startswith(C.REPLAY_PREFIX) for row in first.stderr.splitlines())
    assert len(first.captures["llm_calls"]) == 8
    second = _run(tmp_path, "replay", KR_ENTRY)
    _entry(second)
    assert second.stdout == first.stdout  # same plan_id, run_id and report path, byte for byte
    assert any(row.startswith(C.REPLAY_PREFIX) for row in second.stderr.splitlines())
    assert second.captures["llm_calls"] == [] and second.captures["llm_constructions"] == []
    stats = _stats(second)
    assert stats["replayed"] is True and stats["llm"] == {"requests": 0, "misses": []}
    assert len(list((second.run_dir / "results" / "swing" / "reports").iterdir())) == 1


def test_timeout_inside_an_llm_call_contract(tmp_path):
    """Break: stop arming the run alarm (or catch its exit) around the LLM workflow -- a model
    call that hangs keeps the run alive past RULES.run_timeout_s, prints contract lines or exits
    with another rc; the trace lines prove the alarm fired inside the PM's model call."""
    run_dir = tmp_path / "timeout"
    store_file = run_dir / "results" / "swing" / "store" / "swing_store.jsonl"
    store_file.parent.mkdir(parents=True)
    store_file.write_text('{"type":"plan","v":1}\n', encoding="utf-8")
    proc = _run(tmp_path, "timeout", [*KR_ENTRY, "--trace", "1"], delay_s={C.ROLE_PM: 60},
                patches={"timeout_s": 10, "slow_execute_s": 0}, timeout=120)
    assert proc.rc == 1, proc.stderr[-4000:]
    assert proc.stdout == ""
    assert C.TIMEOUT_MARKER in proc.stderr
    trace = [row for row in proc.stderr.splitlines() if row.startswith("[swing ")]
    assert any(f"] {C.N_CRITIC} " in row for row in trace), proc.stderr[-4000:]
    assert not any(f"] {C.N_PM} " in row for row in trace), proc.stderr[-4000:]
    lines = _store_lines(store_file)
    assert len(lines) == 2
    record = json.loads(lines[1])
    assert record["type"] == "timeout" and record["mode"] == "entry"
    assert record["ticker"] == "005930.KS" and record["at"] == "2026-09-17T23:00:00+09:00"


def test_stats_line_reports_requests_by_role(tmp_path):
    """Break: drop the counter from the invoke config (or count only the swing-built calls) --
    SWING_STATS.llm reports 0 requests or misses the reused sentiment node's request."""
    proc = _run(tmp_path, "stats", KR_ENTRY)
    _entry(proc)
    llm = _stats(proc)["llm"]
    assert (llm["requests"], llm["misses"], llm["cap"]) == (8, [], 16)
    assert llm["by_role"] == dict.fromkeys(EIGHT_ROLES, 1)
    assert (llm["input_tokens"], llm["output_tokens"]) == (0, 0)  # harness replies: no usage


def test_long_term_reader_isolation_p2(tmp_path):
    """Break: print a bare ENTER/REVIEW word, a `Report saved:` line or a `TRADE_PLAN_JSON:`
    line from the LLM path -- main.py's consumer would read a long-term decision."""
    for name, kwargs in (("enter", {"live": "entry", "fixed": True}),
                         ("review", {"roles": roles_with(PM_FAILS)})):
        proc = _run(tmp_path, name, KR_ENTRY, **kwargs)
        _entry(proc)
        assert contract_reader.read_stdout(proc.stdout) == (None, None), name
        assert contract_reader.read_trade_plan(proc.stdout) is None, name


def test_store_helpers_keep_a_record_with_unicode_line_separators(tmp_path):
    """Final review M17: the store is written with ``ensure_ascii=False`` and split on
    ``"\\n"`` only because model text may hold U+2028/U+2029/NEL; the scenario helpers read it
    the same way. Break: read with ``str.splitlines()`` -- JSONDecodeError inside the helper."""
    record = {"type": "plan", "v": 1, "pm_thesis": "a\u2028b\u0085c\u2029d\x1ce"}
    store = tmp_path / "results" / "swing" / "store" / "swing_store.jsonl"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    assert _records(SimpleNamespace(run_dir=tmp_path)) == [record]
    assert _store_lines(store) == [json.dumps(record, ensure_ascii=False)]
