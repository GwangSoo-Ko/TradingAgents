"""P2 harness sanity (spec §9 swing_contract "구성" and "시계", §12.4): library mode, the LLM
factory fake, the fixed clock with ``LIVE=entry`` and the routes for the reused sentiment
node's sources. Standard entry is still the P0 skeleton when this lands (P2-18 flips it), so the
subprocess runs here are ``--quant-only``. Every docstring names the harness change it catches
(mutation rule, README)."""

from __future__ import annotations

import json
import urllib.request

from tests.alphapulse_contract import _runtime as rt
from tests.swing._fake_llm import ENTER_ROLES, SETUP_NONE_ROLES
from tests.swing_contract import _fake_swing_data
from tests.swing_contract.harness_swing import FIXED_NOW, FIXTURES, SwingProc, run_swing
from tests.swing_contract.test_swing_contract_p0 import NEUTRALIZED_HOSTILE
from tradingagents.dataflows.vendors.reddit import fetch_reddit_posts
from tradingagents.dataflows.vendors.stocktwits import fetch_stocktwits_messages

DART_KEY = "test-key-123"
KR_QUANT_ONLY = ["entry", "005930.KS", "20260917", "--quant-only"]
SWING_DATA = {"dart_b_status": "013"}
NAVER_DISCUSSION = ("https://m.stock.naver.com/front-api/discussion/list?discussionType="
                    "domesticStock&itemCode=005930&pageSize=20")
REDDIT_ONE = "https://www.reddit.com/r/stocks/search.rss?q=x"
REDDIT_COMBINED = "https://www.reddit.com/r/wallstreetbets+stocks+investing/search.rss?q=x"
STOCKTWITS_ACME = "https://api.stocktwits.com/api/2/streams/symbol/ACME.json"
STOCKTWITS_MSFT = "https://api.stocktwits.com/api/2/streams/symbol/MSFT.json"


def _no_trade(proc: SwingProc) -> dict:
    assert proc.rc == 0, proc.stderr[-4000:]
    assert len(proc.lines) == 3 and proc.lines[0] == "SWING_DECISION: NO_TRADE", proc.lines
    return proc.payload


def _written(proc: SwingProc) -> list[str]:
    """Every path under the run directory but the .env, the run id's 8-hex prefix masked (the
    state log's file name carries it)."""
    run8 = proc.payload["run_id"][:8]
    return sorted(p.relative_to(proc.run_dir).as_posix().replace(run8, "<run_id>")
                  for p in proc.run_dir.rglob("*") if p.name != ".env")


def _isolated_routes(monkeypatch) -> None:
    """Fresh routing state and capture lists for an in-process route test."""
    monkeypatch.setattr(_fake_swing_data, "_STATE", {})
    monkeypatch.setitem(rt.CAPTURES, "network", {"blocked": [], "unrouted": []})
    monkeypatch.setitem(rt.CAPTURES, "data_calls", [])
    _fake_swing_data.configure({"swing_data": SWING_DATA}, FIXTURES)


def test_swing_llm_spec_installs_the_factory_fake(tmp_path):
    """Break: drop `_install_swing_llm` from library mode, or install the factory fake before
    `tradingagents.swing.runner` is imported -- `factory_patched_in` loses
    `tradingagents.graph.trading_graph`, so a standard run would build the real Vertex client."""
    proc = run_swing(tmp_path, KR_QUANT_ONLY, extra={"DART_API_KEY": DART_KEY},
                     swing_spec={"swing_data": SWING_DATA, "swing_llm": {"roles": ENTER_ROLES}})
    payload = _no_trade(proc)
    assert payload["reason_codes"] == ["QUANT_ONLY", "ENTRY_DISABLED"]
    assert proc.captures["bootstrap_mode"] == "library"
    assert "tradingagents.graph.trading_graph" in proc.captures["factory_patched_in"]
    assert proc.captures["llm_calls"] == [] and proc.captures["llm_constructions"] == []
    assert proc.captures["network"] == {"blocked": [], "unrouted": []}
    assert proc.captures["exit"] == {"kind": "SystemExit", "code": 0}


def test_library_mode_keeps_a_hostile_dotenv_out(tmp_path):
    """Break: import `tradingagents` (or anything that imports it, such as the LLM fake) before
    `_neutralize_long_term_settings()` in `_run_library_mode` -- the type-invalid `.env` values
    raise inside default_config (rc 3 IMPORT_FAILED), or a hostile value takes effect and the
    run writes a plan or files the clean run does not."""
    spec = {"swing_data": SWING_DATA, "swing_llm": {"roles": SETUP_NONE_ROLES}}
    runs = []
    for name, hostile in (("clean", False), ("hostile", True)):
        run_dir = tmp_path / name
        dotenv = None
        if hostile:
            dotenv = "".join(f"{key}={value}\n" for key, value in NEUTRALIZED_HOSTILE.items())
            dotenv = dotenv.replace("<run>", str(run_dir))
        proc = run_swing(tmp_path, KR_QUANT_ONLY, run_dir=run_dir, dotenv=dotenv,
                         swing_spec=spec, extra={"DART_API_KEY": DART_KEY})
        payload = _no_trade(proc)
        assert proc.captures["bootstrap_mode"] == "library"
        assert proc.captures["llm_constructions"] == []
        runs.append(({k: v for k, v in payload.items() if k != "run_id"}, _written(proc)))
    assert runs[0] == runs[1]
    assert (tmp_path / "hostile" / "cwd" / ".env").is_file()
    assert not (tmp_path / "hostile" / "lt_memory").exists()


def test_fixed_clock_runs_live_entry_without_the_env_clock(tmp_path):
    """Break: let library mode ignore `fixed_clock` or keep the env test clock with
    LIVE=entry -- the run is rc 3 TEST_CLOCK_FORBIDDEN, or the wall clock makes the example
    book stale (rc 3); installing the LLM fake without a `swing_llm` key is a KeyError (rc 1)."""
    proc = run_swing(tmp_path, KR_QUANT_ONLY, now=None, live="entry",
                     extra={"DART_API_KEY": DART_KEY},
                     swing_spec={"swing_data": SWING_DATA, "fixed_clock": FIXED_NOW})
    payload = _no_trade(proc)
    assert proc.captures["bootstrap_mode"] == "library"
    assert payload["reason_codes"] == ["QUANT_ONLY"]
    assert payload["generated_at"] == "2026-09-17T23:00:00+09:00"
    assert "TEST_CLOCK_FORBIDDEN" not in proc.stderr and "KeyError" not in proc.stderr
    assert "factory_patched_in" not in proc.captures


def test_runpy_mode_is_kept_without_the_p2_keys(tmp_path):
    """Break: send every spec through library mode -- the P0/P1 scenarios would stop running
    the real `swing_main.py` as `__main__` (its `_main`, snapshot and import guard)."""
    proc = run_swing(tmp_path, KR_QUANT_ONLY, extra={"DART_API_KEY": DART_KEY},
                     swing_spec={"swing_data": SWING_DATA})
    _no_trade(proc)
    assert proc.captures["bootstrap_mode"] == "runpy"
    assert "factory_patched_in" not in proc.captures


def test_routes_answer_the_sentiment_sources(monkeypatch):
    """Break: route the Reddit search for single subreddits only (the reused node asks for the
    combined `wallstreetbets+stocks+investing` feed), or drop the Naver discussion or the
    StockTwits route -- a standard run's sentiment sources become unrouted 404s."""
    _isolated_routes(monkeypatch)
    status, body, content_type, rule = _fake_swing_data.route(NAVER_DISCUSSION)
    assert (status, content_type, rule) == (200, "application/json", "naver discussion")
    assert body == (FIXTURES / "naver" / "discussion_005930.json").read_bytes()
    assert json.loads(body)["result"]["posts"][0]["title"] == "신규 라인 기대"
    feed = (FIXTURES / "social" / "reddit_search.rss").read_bytes()
    for url in (REDDIT_ONE, REDDIT_COMBINED):
        assert _fake_swing_data.route_urllib(url) == (200, feed, "application/atom+xml",
                                                      "reddit search")
    status, body, content_type, rule = _fake_swing_data.route_urllib(STOCKTWITS_ACME)
    assert (status, json.loads(body), content_type, rule) == (
        200, {"messages": []}, "application/json", "stocktwits ACME")
    assert rt.CAPTURES["network"]["unrouted"] == []
    assert _fake_swing_data.route_urllib(STOCKTWITS_MSFT)[0] == 404
    assert [u["url"] for u in rt.CAPTURES["network"]["unrouted"]] == [STOCKTWITS_MSFT]


def test_reused_sentiment_fetchers_read_the_routed_fixtures(monkeypatch):
    """Break: return a bare body (or a requests.Response) from the `OpenerDirector.open` patch
    instead of an `addinfourl` -- the real Reddit and StockTwits vendors cannot read it and
    answer with their fetch-failed placeholders."""
    _isolated_routes(monkeypatch)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", _fake_swing_data._open)
    reddit = fetch_reddit_posts("005930.KS", start_date="2026-09-10", end_date="2026-09-17")
    stocktwits = fetch_stocktwits_messages("ACME", limit=30, start_date="2026-09-10",
                                           end_date="2026-09-17")
    assert not reddit.startswith("<Reddit unavailable: fetch failed"), reddit
    assert not stocktwits.startswith("<stocktwits unavailable:"), stocktwits
    rules = [(c["lib"], c["rule"], c["status"]) for c in rt.CAPTURES["data_calls"]]
    assert rules == [("urllib", "reddit search", 200), ("urllib", "stocktwits ACME", 200)]
    assert rt.CAPTURES["network"]["unrouted"] == []
    assert fetch_stocktwits_messages("MSFT", limit=30).startswith("<stocktwits unavailable:")
