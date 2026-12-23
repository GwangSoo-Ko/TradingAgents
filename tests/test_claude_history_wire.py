"""main.py 의 그래프 한 판이 Anthropic API 에 보내는 요청 전부를 잡아 본다 (오프라인).

``main.build_config()`` 그대로, fork 의 그래프·노드·``NormalizedChatAnthropic`` 과 설치된
``langchain_anthropic`` + ``anthropic`` SDK 를 거친다. 바꾸는 것은 HTTP 전송층과 데이터
조회(벤더·종목 조회)뿐이다. 분석가에게는 tool 호출을 세 번 이어 준 뒤 글로 답한다:
생각 블록이 여럿(빈 것·진행 글이 든 것·``redacted_thinking``)이고 도구를 둘 부른 턴,
글 없이 도구만 부른 턴(공백뿐인 글 블록 하나), 생각 블록이 없는 턴. 구조화 호출과
토론자의 응답에도 생각 블록을 싣고, Research Manager 에게는 첫 번에 글로만 답해 다시
묻게 한다.

Claude Opus 5.6 / Sonnet 5.6 의 규칙: sampling 인자 없음, thinking 은 adaptive, 강제
``tool_choice`` 없음, 그리고 도구 루프 안에서는 받은 생각 블록을 **전부, 받은 순서 그대로**
돌려보내되 그 앞의 ``system``·``tools``·메시지를 바꾸지 않는다(일부만 빼거나 순서를 바꾸면
400). 다른 역할의 요청에는 실리지 않는다.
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
TOOL_ROUNDS = 3  # 분석가 한 명이 tool 을 부르는 턴 수
ANALYSTS = 3  # 시장·뉴스·재무
BLOCK_TYPES = ("thinking", "redacted_thinking")


def _sample(schema: dict):
    kind = schema.get("type")
    return 3 if kind == "integer" else "2026-01-15" if kind == "string" else "MU"


class Transport:
    """보낸 본문을 ``bodies`` 에, 돌려준 content 를 ``replies`` 에 같은 자리로 남긴다."""

    def __init__(self, http):
        self.http = http
        self.raw: list[bytes] = []
        self.bodies: list[dict] = []
        self.replies: list[list[dict] | None] = []
        self.fail: dict[int, int] = {}  # 요청 번호 -> 한 번 돌려줄 HTTP 상태
        self.endless = False  # True 면 분석가가 끝없이 tool 을 부른다

    def __call__(self, request):
        raw = request.read()
        body = json.loads(raw.decode("utf-8"))
        n = len(self.bodies)
        self.raw.append(raw)
        self.bodies.append(body)
        if n in self.fail:
            self.replies.append(None)
            status = self.fail.pop(n)
            return self.http.Response(status, request=request, headers={"retry-after-ms": "1"},
                                      json={"type": "error", "error": {
                                          "type": "invalid_request_error", "message": "boom"}})
        content, stop = self._reply(body, n)
        self.replies.append(content)
        return self.http.Response(200, request=request, json={
            "id": f"msg_{n}", "type": "message", "role": "assistant", "model": body["model"],
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    def _reply(self, body: dict, n: int) -> tuple[list[dict], str]:
        def thinking(k, text=""):
            return {"type": "thinking", "thinking": text, "signature": f"sig-{n}-{k}"}

        def text(value):
            return {"type": "text", "text": value}

        tools = body.get("tools") or []
        schema = tools[0]["name"] if len(tools) == 1 and tools[0]["name"] in SCHEMA_ARGS else None
        if schema == "ResearchPlan" and len(body["messages"]) == 1:
            return [thinking(0), text("Hold, because...")], "end_turn"  # 다시 묻게 한다
        if schema:
            return [thinking(0), {"type": "tool_use", "id": f"toolu_{n}", "name": schema,
                                  "input": SCHEMA_ARGS[schema]}], "tool_use"
        turns = sum(1 for m in body["messages"] if m["role"] == "assistant")
        if not tools or (turns >= TOOL_ROUNDS and not self.endless):
            return [thinking(0), text("**Rating**: Hold")], "end_turn"
        tool = tools[0]
        args = {name: _sample(tool["input_schema"]["properties"][name])
                for name in tool["input_schema"].get("required", [])}

        def use(k):
            return {"type": "tool_use", "id": f"toolu_{n}_{k}", "name": tool["name"],
                    "input": args, "caller": {"type": "direct"}}

        shape = turns % TOOL_ROUNDS
        if shape == 0:  # 생각 블록 여럿 + 도구 둘
            return [thinking(0), {"type": "redacted_thinking", "data": f"red-{n}"},
                    thinking(1, "Checking prices."), text("Looking up."), use(0), use(1)], "tool_use"
        if shape == 1:  # 글 없이 도구만(공백뿐인 글 블록은 langchain 이 버린다)
            return [thinking(0), text("\n\n"), use(0)], "tool_use"
        return [text("One more."), use(0)], "tool_use"  # 생각 블록 없음


def _blocks(message: dict) -> list[dict]:
    content = message["content"]
    return [{"type": "text", "text": content}] if isinstance(content, str) else content


def _wire_bytes(value) -> str:
    return json.dumps(value, ensure_ascii=False)  # 키 순서까지 그대로 견준다


def _canonical(block: dict) -> str:
    return json.dumps(block, ensure_ascii=False, sort_keys=True)


def _echoable(reply: list[dict]) -> list[str]:
    """돌려보내야 하는 블록: 공백뿐인 글(API 가 입력으로 받지 않는다)만 빼고 전부, 순서대로."""
    return [_canonical(b) for b in reply if not (b["type"] == "text" and not b["text"].strip())]


def _kinds(body: dict) -> set[str]:
    return {b["type"] for m in body["messages"] for b in _blocks(m)}


def _secrets(body: dict) -> list[str]:
    """본문에 실린 생각 블록의 서명·데이터를 순서대로."""
    return [b.get("signature") or b.get("data")
            for m in body["messages"] for b in _blocks(m) if b["type"] in BLOCK_TYPES]


def _conversations(bodies: list[dict]) -> list[list[int]]:
    """분석가의 tool 루프: 구조화 스키마가 아닌 tools 를 묶은 요청을 tools 별로."""
    groups: dict[str, list[int]] = {}
    for n, body in enumerate(bodies):
        names = [t["name"] for t in body.get("tools") or []]
        if names and not set(names) & set(SCHEMA_ARGS):
            groups.setdefault(_wire_bytes(names), []).append(n)
    return list(groups.values())


@pytest.fixture
def wire(monkeypatch, tmp_path):
    """``(transport, run)``. ``run(**config)`` 은 main.py 처럼(debug=True) 한 판을 돌린다."""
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

    def run(**overrides):
        config = {**main.build_config(), "results_dir": str(tmp_path / "results"),
                  "data_cache_dir": str(tmp_path / "cache"),
                  "memory_log_path": str(tmp_path / "memory.md"), **overrides}
        return tg.TradingAgentsGraph(debug=True, config=config).propagate("MU", "2026-01-15")

    return transport, run


@pytest.fixture
def ran(wire):
    transport, run = wire
    state, rating = run()
    assert rating == "Hold", state["final_trade_decision"]
    return transport


@pytest.mark.unit
def test_no_request_carries_what_claude_5_6_rejects(ran):
    assert ran.bodies
    for body in ran.bodies:
        assert not {"temperature", "top_p", "top_k"} & set(body), sorted(body)
        assert body["thinking"] == {"type": "adaptive"}
        assert body.get("tool_choice") in (None, {"type": "auto"}), body.get("tool_choice")
        assert body["max_tokens"] == 32000  # 모르는 모델의 langchain 기본값 4096 이 아니다
        assert body["output_config"] == {"effort": MODELS[body["model"]]}
        assert body["messages"][-1]["role"] == "user"  # prefill 없음
    assert {body["model"] for body in ran.bodies} == set(MODELS)


@pytest.mark.unit
def test_a_tool_loop_returns_every_block_as_received_and_only_appends(ran):
    conversations = _conversations(ran.bodies)
    assert [len(c) for c in conversations] == [TOOL_ROUNDS + 1] * ANALYSTS, conversations
    for numbers in conversations:
        first = ran.bodies[numbers[0]]
        for before, after in zip(numbers, numbers[1:], strict=False):
            previous, body = ran.bodies[before], ran.bodies[after]
            assert _wire_bytes(body.get("system")) == _wire_bytes(first.get("system"))
            assert _wire_bytes(body["tools"]) == _wire_bytes(first["tools"])
            kept = len(previous["messages"])
            assert _wire_bytes(body["messages"][:kept]) == _wire_bytes(previous["messages"])
            echoed, results = body["messages"][kept:]
            assert echoed["role"] == "assistant"
            assert [_canonical(b) for b in _blocks(echoed)] == _echoable(ran.replies[before])
            assert results["role"] == "user"
            assert [b["tool_use_id"] for b in _blocks(results)] == [
                b["id"] for b in ran.replies[before] if b["type"] == "tool_use"]


@pytest.mark.unit
def test_thinking_blocks_stay_inside_their_own_tool_loop(ran):
    """한 루프의 요청은 그 루프가 앞서 받은 생각 블록을 전부(순서대로) 싣고, 그 밖의 어떤
    요청에도 — 다른 분석가, Opus 심판, 토론자 — 생각 블록이 없다."""
    in_a_loop = set()
    for numbers in _conversations(ran.bodies):
        issued: list[str] = []
        for n in numbers:
            in_a_loop.add(n)
            assert _secrets(ran.bodies[n]) == issued, n
            issued += [b.get("signature") or b.get("data")
                       for b in ran.replies[n] if b["type"] in BLOCK_TYPES]
        assert issued  # 이 시험이 빈 것을 견주지 않는다
    outside = [n for n in range(len(ran.bodies)) if n not in in_a_loop]
    assert {ran.bodies[n]["model"] for n in outside} == set(MODELS)
    for n in outside:
        assert not _kinds(ran.bodies[n]) & set(BLOCK_TYPES), n


@pytest.mark.unit
def test_thinking_blocks_reach_neither_stdout_nor_the_reports(wire, capsys, tmp_path):
    from tradingagents.reporting import write_report_tree

    transport, run = wire
    state, _ = run()
    out = capsys.readouterr().out
    assert "Looking up." in out and "Tool Calls:" in out  # debug 출력은 지나갔다
    write_report_tree(state, "MU", tmp_path / "report")
    saved = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "report").rglob("*.md"))
    memory = (tmp_path / "memory.md").read_text(encoding="utf-8")
    for text in (out, saved, memory):
        for leak in ("sig-", "red-", "redacted_thinking", "Checking prices.", "'type':"):
            assert leak not in text, leak
    for name in ("market_report", "news_report", "fundamentals_report"):
        assert state[name] == "**Rating**: Hold"


@pytest.mark.unit
def test_a_resumed_checkpoint_sends_the_same_bytes(wire):
    """루프 중간에 죽고 체크포인트에서 이어도, 직렬화를 거친 블록이 같다."""
    transport, run = wire
    transport.fail = {2: 400}  # 시장 분석가의 세 번째 요청
    with pytest.raises(Exception, match="boom"):
        run(checkpoint_enabled=True)
    assert len(transport.bodies) == 3
    failed = transport.raw[2]
    assert len(_secrets(transport.bodies[2])) == 4
    run(checkpoint_enabled=True)
    assert transport.raw[3] == failed


@pytest.mark.unit
def test_an_sdk_retry_resends_the_same_bytes(wire):
    transport, run = wire
    transport.fail = {2: 529}
    run()
    assert _secrets(transport.bodies[2])
    assert transport.raw[3] == transport.raw[2]


@pytest.mark.unit
def test_a_runaway_tool_loop_stops_at_the_recursion_limit(wire):
    """분석가별 도구 루프 상한은 없다: 그래프의 ``max_recur_limit``(100 스텝)만 있다."""
    from langgraph.errors import GraphRecursionError

    transport, run = wire
    transport.endless = True
    with pytest.raises(GraphRecursionError):
        run()
    assert len(transport.bodies) == 50


@pytest.mark.unit
def test_the_cli_shows_only_the_text_of_a_tool_loop_turn():
    from langchain_core.messages import AIMessage

    from cli.display import classify_message_type

    message = AIMessage(content=[
        {"type": "thinking", "thinking": "private", "signature": "sig-cli"},
        {"type": "redacted_thinking", "data": "red-cli"},
        {"type": "text", "text": "Looking up."},
        {"type": "tool_use", "id": "toolu_1", "name": "f", "input": {}}],
        tool_calls=[{"name": "f", "args": {}, "id": "toolu_1"}])
    assert classify_message_type(message) == ("Agent", "Looking up.")
