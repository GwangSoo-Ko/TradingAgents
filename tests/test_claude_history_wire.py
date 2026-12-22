"""main.py 의 그래프 한 판이 Anthropic API 에 보내는 요청 전부를 잡아 본다 (오프라인).

``main.build_config()`` 그대로, fork 의 그래프·노드·``NormalizedChatAnthropic`` 과 설치된
``langchain_anthropic`` + ``anthropic`` SDK 를 거친다. 바꾸는 것은 HTTP 전송층과 데이터
조회(벤더·종목 조회)뿐이다. 전송층은 모든 응답 앞에 서명이 붙은 thinking 블록을 싣고,
분석가에게는 tool 호출을 두 번 이어 준 뒤 글로 답하고, Research Manager 에게는 첫 번에
글로만 답해 다시 묻게 한다.

Claude Opus 5.6 / Sonnet 5.6 이 400 으로 답하는 것: sampling 인자, adaptive 가 아닌
thinking, 강제 ``tool_choice``, 그리고 thinking 블록을 돌려보내면서 그 앞의 ``system``·
``tools``·메시지를 바꾼 요청. fork 는 응답 content 를 글로 눌러 담아(``normalize_content``)
thinking 블록을 **하나도** 돌려보내지 않는다 — 전부 빼는 것은 API 가 받는 모양이고, 일부만
돌려보내기 시작하면 이 시험이 알린다.
"""

from __future__ import annotations

import json

import pytest

MODELS = {"claude-sonnet-5-6": "high", "claude-opus-5-6": "xhigh"}
SCHEMA_ARGS = {
    "SentimentReport": {"overall_band": "Neutral", "overall_score": 5.0,
                        "confidence": "low", "narrative": "n"},
    "ResearchPlan": {"recommendation": "Hold", "rationale": "r", "strategic_actions": "a"},
    "TraderProposal": {"action": "Hold", "reasoning": "r"},
    "PortfolioDecision": {"rating": "Hold", "executive_summary": "s", "investment_thesis": "t"},
}
TOOL_ROUNDS = 2  # 분석가 한 명이 tool 을 부르는 횟수


def _sample(schema: dict):
    kind = schema.get("type")
    return 3 if kind == "integer" else "2026-01-15" if kind == "string" else "MU"


class Transport:
    """보낸 본문을 ``bodies`` 에, 돌려준 content 를 ``replies`` 에 같은 자리로 남긴다."""

    def __init__(self, http):
        self.http = http
        self.bodies: list[dict] = []
        self.replies: list[list[dict]] = []

    def __call__(self, request):
        body = json.loads(request.read().decode("utf-8"))
        n = len(self.bodies)
        self.bodies.append(body)
        content = [{"type": "thinking", "thinking": "", "signature": f"sig-{n}"}]
        tools = body.get("tools") or []
        schema = tools[0]["name"] if len(tools) == 1 and tools[0]["name"] in SCHEMA_ARGS else None
        rounds = sum(1 for m in body["messages"] for b in _blocks(m) if b["type"] == "tool_result")
        stop = "end_turn"
        if schema == "ResearchPlan" and len(body["messages"]) == 1:
            content.append({"type": "text", "text": "Hold, because..."})  # 다시 묻게 한다
        elif schema:
            content.append({"type": "tool_use", "id": f"toolu_{n}", "name": schema,
                            "input": SCHEMA_ARGS[schema]})
            stop = "tool_use"
        elif tools and rounds < TOOL_ROUNDS:
            tool = tools[0]
            args = {name: _sample(tool["input_schema"]["properties"][name])
                    for name in tool["input_schema"].get("required", [])}
            content += [{"type": "text", "text": f"Looking up ({rounds})."},
                        {"type": "tool_use", "id": f"toolu_{n}", "name": tool["name"],
                         "input": args}]
            stop = "tool_use"
        else:
            content.append({"type": "text", "text": "**Rating**: Hold"})
        self.replies.append(content)
        return self.http.Response(200, request=request, json={
            "id": f"msg_{n}", "type": "message", "role": "assistant", "model": body["model"],
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})


def _blocks(message: dict) -> list[dict]:
    content = message["content"]
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


def _wire_bytes(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # 키 순서까지 그대로 견준다


@pytest.fixture
def run(monkeypatch, tmp_path):
    """한 판을 돌리고 전송층을 돌려준다."""
    import anthropic

    import main
    from tradingagents.agents import tools
    from tradingagents.agents.analysts import sentiment_analyst
    from tradingagents.graph import trading_graph as tg

    http = pytest.importorskip("httpx2" if anthropic.__version__.startswith("1.") else "httpx")
    transport = Transport(http)
    monkeypatch.setattr(http.HTTPTransport, "handle_request",
                        lambda self, request: transport(request))
    monkeypatch.setattr(tools, "route_to_vendor", lambda *a, **k: "stub data")
    monkeypatch.setattr(tools, "build_verified_market_snapshot", lambda *a, **k: "stub snapshot")
    monkeypatch.setattr(sentiment_analyst, "fetch_stocktwits_messages", lambda *a, **k: "stub")
    monkeypatch.setattr(sentiment_analyst, "fetch_reddit_posts", lambda *a, **k: "stub")
    monkeypatch.setattr(sentiment_analyst, "_resolve_company_name", lambda ticker: None)
    monkeypatch.setattr(tg, "resolve_instrument_identity", lambda ticker: {})
    config = {**main.build_config(), "results_dir": str(tmp_path / "results"),
              "data_cache_dir": str(tmp_path / "cache"),
              "memory_log_path": str(tmp_path / "memory.md")}
    state, rating = tg.TradingAgentsGraph(config=config).propagate("MU", "2026-01-15")
    assert rating == "Hold", state["final_trade_decision"]
    return transport


def _conversations(bodies: list[dict]) -> list[list[int]]:
    """한 대화로 이어진 요청 번호들: 같은 tools 를 묶은 요청이 두 번 이상인 것."""
    groups: dict[str, list[int]] = {}
    for n, body in enumerate(bodies):
        if body.get("tools"):
            groups.setdefault(_wire_bytes([t["name"] for t in body["tools"]]), []).append(n)
    return [numbers for numbers in groups.values() if len(numbers) > 1]


@pytest.mark.unit
def test_no_request_carries_what_claude_5_6_rejects(run):
    assert run.bodies
    for body in run.bodies:
        assert not {"temperature", "top_p", "top_k"} & set(body), sorted(body)
        assert body["thinking"] == {"type": "adaptive"}
        assert body.get("tool_choice") in (None, {"type": "auto"}), body.get("tool_choice")
        assert body["max_tokens"] == 32000  # 모르는 모델의 langchain 기본값 4096 이 아니다
        assert body["output_config"] == {"effort": MODELS[body["model"]]}
        assert body["messages"][-1]["role"] == "user"  # prefill 없음
    assert {body["model"] for body in run.bodies} == set(MODELS)


@pytest.mark.unit
def test_no_thinking_block_is_ever_sent_back(run):
    """앞 역할(Sonnet)의 것도, 같은 대화의 앞 턴 것도 어느 요청에도 실리지 않는다."""
    for body in run.bodies:
        kinds = {b["type"] for m in body["messages"] for b in _blocks(m)}
        assert not kinds & {"thinking", "redacted_thinking"}, kinds
    assert "sig-" not in _wire_bytes(run.bodies)


@pytest.mark.unit
def test_a_continued_conversation_only_appends(run):
    conversations = _conversations(run.bodies)
    # 분석가 셋(시장·뉴스·재무)의 tool 루프와 Research Manager 의 다시 묻기
    assert sorted(len(c) for c in conversations) == [2, 3, 3, 3], conversations
    for numbers in conversations:
        for before, after in zip(numbers, numbers[1:]):
            first, second = run.bodies[before], run.bodies[after]
            assert _wire_bytes(first["system"] if "system" in first else None) == _wire_bytes(
                second["system"] if "system" in second else None)
            assert _wire_bytes(first["tools"]) == _wire_bytes(second["tools"])
            kept = len(first["messages"])
            assert _wire_bytes(second["messages"][:kept]) == _wire_bytes(first["messages"])
            # 이어 붙인 assistant 턴은 받은 응답에서 thinking 만 뺀 것이다
            echoed = second["messages"][kept]
            assert echoed["role"] == "assistant"
            received = [b for b in run.replies[before] if b["type"] != "thinking"]
            assert [(b["type"], b.get("text"), b.get("id"), b.get("name"), b.get("input"))
                    for b in _blocks(echoed)] == [
                (b["type"], b.get("text"), b.get("id"), b.get("name"), b.get("input"))
                for b in received]
            assert [m["role"] for m in second["messages"][kept + 1:]] == ["user"]
