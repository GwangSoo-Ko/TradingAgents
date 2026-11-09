"""가치 레인 역할별 토큰·캐시 기록(``llm_usage.json``)을 고정한다.

``LlmUsageRecorder`` 는 그래프 실행 설정으로만 들어가는 콜백이다: 호출마다 LangGraph 노드
이름(``metadata["langgraph_node"]``)으로 요청 수와 토큰을 더한다. 사용량이 없는 응답이나 노드
정보가 없는 호출에서도 예외를 내지 않고, ``main.py`` 는 쓰기에 실패해도 stdout 계약을 지킨다.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

import main as m
from tradingagents import llm_usage
from tradingagents.llm_usage import (
    UNATTRIBUTED,
    USAGE_FILENAME,
    USAGE_SCHEMA,
    LlmUsageRecorder,
    write_usage,
)

SCALARS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
           "cache_creation_input_tokens")


def _start(r: LlmUsageRecorder, *, run_id: Any, node: str | None, model: str | None = None) -> None:
    metadata: dict[str, Any] = {}
    if node is not None:
        metadata["langgraph_node"] = node
    if model is not None:
        metadata["ls_model_name"] = model
    r.on_chat_model_start({}, [[]], run_id=run_id, metadata=metadata or None)


def _end(r: LlmUsageRecorder, *, run_id: Any, usage: Any = None) -> None:
    message = AIMessage(content="x")
    # 검증 없이 넣는다: 실제 응답은 pydantic 이 받지 않는 칸(total_tokens 없음, 잘못된 값)도 실을 수 있다.
    message.__dict__["usage_metadata"] = usage
    r.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=run_id)


# ============================================================================ 기록기


@pytest.mark.unit
def test_tokens_and_cache_are_summed_per_graph_node():
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Market Analyst", model="claude-sonnet-5-5")
    _end(r, run_id=1, usage={"input_tokens": 1200, "output_tokens": 300,
                             "input_token_details": {"cache_read": 1000, "cache_creation": 0}})
    _start(r, run_id=2, node="Market Analyst", model="claude-sonnet-5-5")
    _end(r, run_id=2, usage={"input_tokens": 50, "output_tokens": 7})
    s = r.snapshot()
    assert s["roles"]["Market Analyst"] == {
        "model": "claude-sonnet-5-5", "requests": 2,
        "input_tokens": 1250, "output_tokens": 307,
        "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}
    assert s["total"]["requests"] == 2 and s["schema"] == "llm_usage/1"
    assert s["total"] == {"requests": 2, "input_tokens": 1250, "output_tokens": 307,
                          "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}


@pytest.mark.unit
def test_cache_creation_and_each_role_are_kept_apart():
    r = LlmUsageRecorder()
    _start(r, run_id="a", node="Portfolio Manager", model="claude-opus-5-5")
    _end(r, run_id="a", usage={"input_tokens": 900, "output_tokens": 40,
                               "input_token_details": {"cache_read": 0, "cache_creation": 800}})
    _start(r, run_id="b", node="Trader", model="claude-sonnet-5-5")
    _end(r, run_id="b", usage={"input_tokens": 10, "output_tokens": 5})
    s = r.snapshot()
    assert set(s["roles"]) == {"Portfolio Manager", "Trader"}
    assert s["roles"]["Portfolio Manager"]["model"] == "claude-opus-5-5"
    assert s["roles"]["Portfolio Manager"]["cache_creation_input_tokens"] == 800
    assert s["roles"]["Trader"]["cache_creation_input_tokens"] == 0
    assert s["total"]["input_tokens"] == 910 and s["total"]["cache_creation_input_tokens"] == 800


@pytest.mark.unit
def test_the_model_is_the_first_one_seen_for_the_role():
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Trader", model=None)
    _start(r, run_id=2, node="Trader", model="claude-sonnet-5-5")
    _start(r, run_id=3, node="Trader", model="other-model")
    assert r.snapshot()["roles"]["Trader"]["model"] == "claude-sonnet-5-5"
    _start(r, run_id=4, node="Researcher", model=None)
    assert r.snapshot()["roles"]["Researcher"]["model"] is None


@pytest.mark.unit
def test_reply_without_usage_counts_the_request_only():
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Trader")
    _end(r, run_id=1, usage=None)                                  # usage_metadata 없음
    _start(r, run_id=2, node="Trader")
    r.on_llm_end(LLMResult(generations=[]), run_id=2)              # generations 빔
    _start(r, run_id=3, node="Trader")
    r.on_llm_end(LLMResult(generations=[[]]), run_id=3)            # 빈 generation 목록
    row = r.snapshot()["roles"]["Trader"]
    assert row["requests"] == 3
    assert all(row[k] == 0 for k in SCALARS)


@pytest.mark.unit
def test_call_outside_a_graph_node_is_unattributed():
    r = LlmUsageRecorder()
    r.on_chat_model_start({}, [[]], run_id=1)                      # metadata 없음
    _end(r, run_id=1, usage={"input_tokens": 4, "output_tokens": 2})
    _start(r, run_id=2, node=None)                                 # metadata 는 있으나 노드 없음
    r.on_chat_model_start({}, [[]], run_id=3, metadata={"langgraph_node": 7})   # 문자열이 아님
    s = r.snapshot()
    assert list(s["roles"]) == [UNATTRIBUTED] and UNATTRIBUTED == "(unattributed)"
    assert s["roles"][UNATTRIBUTED]["requests"] == 3
    assert s["roles"][UNATTRIBUTED]["input_tokens"] == 4


@pytest.mark.unit
def test_bad_token_values_count_as_zero():
    r = LlmUsageRecorder()
    for i, bad in enumerate([True, -5, "12", 1.5]):
        _start(r, run_id=i, node="Trader")
        _end(r, run_id=i, usage={"input_tokens": bad, "output_tokens": bad,
                                 "input_token_details": {"cache_read": bad, "cache_creation": bad}})
    row = r.snapshot()["roles"]["Trader"]
    assert row["requests"] == 4
    assert all(row[k] == 0 for k in SCALARS)


@pytest.mark.unit
def test_only_the_first_generation_is_counted_and_details_may_be_malformed():
    r = LlmUsageRecorder()
    first = ChatGeneration(message=AIMessage(content="a", usage_metadata={
        "input_tokens": 10, "output_tokens": 1, "total_tokens": 11}))
    second = ChatGeneration(message=AIMessage(content="b", usage_metadata={
        "input_tokens": 99, "output_tokens": 99, "total_tokens": 198}))
    _start(r, run_id=1, node="Trader")
    r.on_llm_end(LLMResult(generations=[[first, second]]), run_id=1)
    msg = types.SimpleNamespace(usage_metadata={"input_tokens": 3, "output_tokens": 2,
                                                "input_token_details": "not a mapping"})
    _start(r, run_id=2, node="Trader")
    r.on_llm_end(LLMResult.model_construct(generations=[[types.SimpleNamespace(message=msg)]]),
                 run_id=2)
    row = r.snapshot()["roles"]["Trader"]
    assert (row["input_tokens"], row["output_tokens"]) == (13, 3)
    assert row["cache_read_input_tokens"] == 0


@pytest.mark.unit
def test_an_error_or_an_unknown_run_changes_no_request_count():
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Trader")
    r.on_llm_error(RuntimeError("boom"), run_id=1)
    _end(r, run_id=99, usage={"input_tokens": 5, "output_tokens": 5})   # 시작을 못 본 run
    s = r.snapshot()
    assert s["roles"]["Trader"]["requests"] == 1
    assert s["total"]["requests"] == 1
    assert r.raise_error is False


# ============================================================================ 파일


@pytest.mark.unit
def test_write_usage_is_atomic_utf8_and_sorted(tmp_path):
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Market Analyst", model="claude-sonnet-5-5")
    _end(r, run_id=1, usage={"input_tokens": 8, "output_tokens": 2})
    report_dir = tmp_path / "reports" / "삼성전자_run"
    report_dir.mkdir(parents=True)
    out = write_usage(r, report_dir, ticker="삼성전자 005930.KS", trade_date="2026-08-19")
    assert out == report_dir / USAGE_FILENAME == report_dir / "llm_usage.json"
    assert [p.name for p in report_dir.iterdir()] == ["llm_usage.json"]   # 임시 파일 없음
    text = out.read_text(encoding="utf-8")
    assert "삼성전자 005930.KS" in text                                  # ensure_ascii=False
    data = json.loads(text)
    assert data["schema"] == USAGE_SCHEMA
    assert data["ticker"] == "삼성전자 005930.KS" and data["trade_date"] == "2026-08-19"
    assert data["roles"]["Market Analyst"]["input_tokens"] == 8
    assert text == json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)


@pytest.mark.unit
def test_write_usage_replaces_an_existing_file_and_leaves_no_temp_on_failure(tmp_path, monkeypatch):
    r = LlmUsageRecorder()
    write_usage(r, tmp_path, ticker="AAA", trade_date="2026-08-19")
    _start(r, run_id=1, node="Trader")
    write_usage(r, tmp_path, ticker="AAA", trade_date="2026-08-19")
    assert json.loads((tmp_path / USAGE_FILENAME).read_text(encoding="utf-8"))[
        "total"]["requests"] == 1

    def boom(src, dst):
        raise PermissionError("denied")

    monkeypatch.setattr(llm_usage.os, "replace", boom)
    with pytest.raises(PermissionError):
        write_usage(r, tmp_path, ticker="AAA", trade_date="2026-08-19")
    assert [p.name for p in tmp_path.iterdir()] == [USAGE_FILENAME]


# ============================================================================ 그래프 배선


@pytest.mark.unit
def test_run_callbacks_see_the_langgraph_node_of_each_call():
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    class State(TypedDict, total=False):
        out: str

    def reply(tokens_in: int):
        message = AIMessage(content="ok", usage_metadata={
            "input_tokens": tokens_in, "output_tokens": 1, "total_tokens": tokens_in + 1})
        return GenericFakeChatModel(messages=iter([message]))

    market, trader = reply(100), reply(7)

    def market_node(state: State) -> State:
        return {"out": market.invoke("hi").content}

    def trader_node(state: State) -> State:
        return {"out": trader.invoke("hi").content}

    graph = StateGraph(State)
    graph.add_node("Market Analyst", market_node)
    graph.add_node("Trader", trader_node)
    graph.add_edge(START, "Market Analyst")
    graph.add_edge("Market Analyst", "Trader")
    graph.add_edge("Trader", END)

    r = LlmUsageRecorder()
    graph.compile().invoke({}, {"callbacks": [r]})
    s = r.snapshot()
    assert set(s["roles"]) == {"Market Analyst", "Trader"}
    assert s["roles"]["Market Analyst"]["requests"] == 1
    assert s["roles"]["Trader"]["requests"] == 1
    assert s["roles"]["Market Analyst"]["input_tokens"] == 100
    assert s["roles"]["Trader"]["input_tokens"] == 7


@pytest.mark.unit
def test_trading_graph_passes_run_callbacks_only_in_the_run_config(tmp_path, monkeypatch):
    from tests.test_graph_end_to_end import ScriptedModel, _Client
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph import trading_graph

    r = LlmUsageRecorder()
    built: list[dict] = []

    def fake_create_llm_client(**kwargs):
        built.append(kwargs)
        return _Client(ScriptedModel())

    monkeypatch.setattr(trading_graph, "create_llm_client", fake_create_llm_client)
    cfg = {**DEFAULT_CONFIG, "results_dir": str(tmp_path / "results"),
           "data_cache_dir": str(tmp_path / "cache"),
           "memory_log_path": str(tmp_path / "log.md")}
    graph = trading_graph.TradingAgentsGraph(config=cfg, run_callbacks=[r])
    assert built, "the graph built no client"
    assert all("callbacks" not in kw for kw in built)
    assert not any(r in (kw.get("callbacks") or []) for kw in built)
    assert graph.callbacks == [] and graph.run_callbacks == [r]

    seen: list[Any] = []
    real = graph.propagator.get_graph_args

    def spy(callbacks=None):
        seen.append(callbacks)
        return real(callbacks=callbacks)

    monkeypatch.setattr(graph.propagator, "get_graph_args", spy)
    monkeypatch.setattr(graph, "create_run_state", lambda *a, **k: {})
    monkeypatch.setattr(graph, "checkpoint_input", lambda state: state)

    class StopGraph(Exception):
        pass

    def stop(*a, **k):
        raise StopGraph

    monkeypatch.setattr(graph.graph, "invoke", stop, raising=False)
    monkeypatch.setattr(graph.graph, "stream", stop, raising=False)
    with pytest.raises(StopGraph):
        graph._run_graph("NVDA", "2026-01-09")
    assert seen == [[r]]
    assert real(callbacks=[r])["config"]["callbacks"] == [r]


@pytest.mark.unit
def test_a_graph_without_run_callbacks_adds_no_callbacks_to_the_run_config(tmp_path, monkeypatch):
    from tests.test_graph_end_to_end import ScriptedModel, _Client
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph import trading_graph

    monkeypatch.setattr(trading_graph, "create_llm_client",
                        lambda **kw: _Client(ScriptedModel()))
    cfg = {**DEFAULT_CONFIG, "results_dir": str(tmp_path / "results"),
           "data_cache_dir": str(tmp_path / "cache"),
           "memory_log_path": str(tmp_path / "log.md")}
    graph = trading_graph.TradingAgentsGraph(config=cfg)
    seen: list[Any] = []
    real = graph.propagator.get_graph_args
    monkeypatch.setattr(graph.propagator, "get_graph_args",
                        lambda callbacks=None: seen.append(callbacks) or real(callbacks=callbacks))
    monkeypatch.setattr(graph, "create_run_state", lambda *a, **k: {})
    monkeypatch.setattr(graph, "checkpoint_input", lambda state: state)

    class StopGraph(Exception):
        pass

    def stop(*a, **k):
        raise StopGraph

    monkeypatch.setattr(graph.graph, "invoke", stop, raising=False)
    monkeypatch.setattr(graph.graph, "stream", stop, raising=False)
    with pytest.raises(StopGraph):
        graph._run_graph("NVDA", "2026-01-09")
    assert seen == [None]


# ============================================================================ main.py


class _FakeGraph:
    """main.py 의 TradingAgentsGraph 자리: 받은 run_callbacks 의 기록기에 호출 하나를 남긴다."""

    last_kwargs: dict = {}

    def __init__(self, *a, **k):
        type(self).last_kwargs = k
        self.recorders = k.get("run_callbacks") or []

    def propagate(self, ticker, date):
        for rec in self.recorders:
            _start(rec, run_id=1, node="Portfolio Manager", model="claude-opus-5-5")
            _end(rec, run_id=1, usage={"input_tokens": 30, "output_tokens": 4,
                                       "input_token_details": {"cache_read": 20}})
        return {
            "market_report": "MKT",
            "final_trade_decision": "**Rating**: Buy",
            "risk_debate_state": {"judge_decision": "**Rating**: Buy"},
        }, "Buy"


def _patch_main(monkeypatch, tmp_path):
    import tradingagents.agents.context as context

    real_build_config = m.build_config
    monkeypatch.setattr(m, "TradingAgentsGraph", _FakeGraph)
    monkeypatch.setattr(m, "build_config", lambda: {
        **real_build_config(), "results_dir": str(tmp_path / "results")})
    monkeypatch.setattr(context, "resolve_instrument_identity",
                        lambda ticker: {"company_name": "Micron Technology, Inc."})


@pytest.mark.unit
def test_main_writes_llm_usage_beside_the_report(monkeypatch, tmp_path, capsys):
    _patch_main(monkeypatch, tmp_path)
    m.main(["MU", "2026-01-15"])

    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines[-1].startswith("Report saved: ")
    report = Path(lines[-1][len("Report saved: "):])
    usage = json.loads((report.parent / "llm_usage.json").read_text(encoding="utf-8"))
    assert usage["schema"] == "llm_usage/1"
    assert usage["ticker"] == "MU" and usage["trade_date"] == "2026-01-15"
    assert usage["roles"]["Portfolio Manager"] == {
        "model": "claude-opus-5-5", "requests": 1, "input_tokens": 30, "output_tokens": 4,
        "cache_read_input_tokens": 20, "cache_creation_input_tokens": 0}
    assert usage["total"]["requests"] == 1
    assert out.err == ""
    (recorder,) = _FakeGraph.last_kwargs["run_callbacks"]
    assert isinstance(recorder, LlmUsageRecorder)
    assert "callbacks" not in _FakeGraph.last_kwargs


@pytest.mark.unit
def test_usage_write_failure_keeps_the_stdout_contract(monkeypatch, tmp_path, capsys):
    _patch_main(monkeypatch, tmp_path)

    def denied(*a, **k):
        raise PermissionError("denied: /secret/path")

    monkeypatch.setattr(m, "write_usage", denied)
    m.main(["MU", "2026-01-15"])             # 예외 없이 끝난다 (rc 0)

    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines[-2] == "Buy"
    assert lines[-1].startswith("Report saved: ")
    assert out.out.count("Report saved:") == 1
    assert [ln for ln in out.err.splitlines() if "llm_usage" in ln] == ["llm_usage: PermissionError"]
    assert "/secret/path" not in out.err and "denied" not in out.err
    report = Path(lines[-1][len("Report saved: "):])
    assert report.is_file() and not (report.parent / "llm_usage.json").exists()


# ============================================================================ 정산 반성


def _graph_with_one_pending(tmp_path, monkeypatch, llm, run_callbacks):
    from tradingagents.decision_log import TradingMemoryLog
    from tradingagents.graph import settlement
    from tradingagents.graph.reflection import Reflector
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    graph = object.__new__(TradingAgentsGraph)
    graph.config = {"memory_log_path": str(tmp_path / "m.md")}
    graph.memory_log = TradingMemoryLog(graph.config)
    graph.memory_log.store_decision("NVDA", "2026-01-05", "Rating: Buy\n\nx")
    monkeypatch.setattr(settlement, "resolve_benchmark", lambda t, c: "SPY")
    monkeypatch.setattr(
        settlement, "fetch_returns",
        lambda t, d, holding_days=5, benchmark=None: (0.01, 0.005, holding_days, "2026-01-12"))
    graph.reflector = Reflector(llm)
    graph.run_callbacks = run_callbacks
    return graph


@pytest.mark.unit
def test_settlement_reflection_is_recorded_as_unattributed(tmp_path, monkeypatch):
    llm = GenericFakeChatModel(messages=iter([AIMessage(
        content="lesson", usage_metadata={"input_tokens": 11, "output_tokens": 3, "total_tokens": 14})]))
    recorder = LlmUsageRecorder()
    graph = _graph_with_one_pending(tmp_path, monkeypatch, llm, [recorder])

    graph.settle_pending("NVDA")

    snap = recorder.snapshot()
    assert list(snap["roles"]) == [UNATTRIBUTED]
    assert snap["roles"][UNATTRIBUTED]["requests"] == 1
    assert snap["total"]["input_tokens"] == 11 and snap["total"]["output_tokens"] == 3
    assert graph.memory_log.load_entries()[0]["pending"] is False


@pytest.mark.unit
def test_settlement_reflection_call_shape_is_unchanged_without_run_callbacks(tmp_path, monkeypatch):
    class _Llm:
        configs: list = []

        def invoke(self, *args, **kwargs):
            _Llm.configs.append((args, kwargs))
            return AIMessage(content="lesson")

    graph = _graph_with_one_pending(tmp_path, monkeypatch, _Llm(), [])

    graph.settle_pending("NVDA")

    assert len(_Llm.configs) == 1
    args, kwargs = _Llm.configs[0]
    assert len(args) == 1 and kwargs == {}          # config 인자 없음: 오늘과 같은 꼴


@pytest.mark.unit
def test_settlement_passes_no_callbacks_keyword_to_a_reflector_when_none_configured(tmp_path, monkeypatch):
    seen: list[dict] = []

    class _Reflector:
        def reflect_on_final_decision(self, **kw):
            seen.append(kw)
            return "lesson"

    graph = _graph_with_one_pending(tmp_path, monkeypatch, None, [])
    graph.reflector = _Reflector()
    graph.settle_pending("NVDA")
    assert seen and "callbacks" not in seen[0]


@pytest.mark.unit
def test_usage_file_mode_is_world_readable_like_the_other_report_files(tmp_path):
    r = LlmUsageRecorder()
    _start(r, run_id=1, node="Trader")
    out = write_usage(r, tmp_path, ticker="NVDA", trade_date="2026-01-05")
    assert out.stat().st_mode & 0o777 == 0o644


@pytest.mark.unit
def test_graph_settle_call_shape_has_no_callbacks_keyword_without_run_callbacks(tmp_path, monkeypatch):
    from tradingagents.graph import settlement

    graph = _graph_with_one_pending(tmp_path, monkeypatch, None, [])
    seen: list[tuple] = []
    monkeypatch.setattr(settlement, "settle_pending", lambda *a, **kw: seen.append((a, kw)))
    graph.settle_pending("NVDA")
    assert len(seen) == 1 and seen[0][1] == {} and len(seen[0][0]) == 4
    recorder = LlmUsageRecorder()
    graph.run_callbacks = [recorder]
    graph.settle_pending("NVDA")
    assert seen[1][1] == {"callbacks": [recorder]}
