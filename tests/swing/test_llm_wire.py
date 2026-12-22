"""The request body a swing judgement node sends on the real ``ChatAnthropic`` stack (offline).

The fake model of ``tests/swing/_fake_llm.py`` only shows ``bind_tools`` arguments. This test
builds the swing quick and deep clients through the real resolver and the real
``NormalizedChatAnthropic``, runs the shared structured helper over ``SingleCallTools`` and reads
the JSON body the installed langchain-anthropic and anthropic SDK put on the wire. Only the HTTP
transport is replaced (httpx / httpx2 ``HTTPTransport.handle_request``, whichever the SDK uses);
sockets stay blocked by the suite's network guard, so nothing leaves the machine.
"""

from __future__ import annotations

import importlib
import json

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from tests.swing.test_graph_resolver import resolver_graph
from tradingagents.graph import trading_graph as tg
from tradingagents.llm_clients.claude_structured import auto_tool_structured_output
from tradingagents.swing import contract as C
from tradingagents.swing.agents.llm import SingleCallTools, reask_once
from tradingagents.swing.agents.picks import SwingCatalystPick


@pytest.fixture
def wire(monkeypatch):
    """Bodies of the requests the SDK sends, answered with a one-call tool reply."""
    bodies: list[dict] = []
    patched = []
    for name in ("httpx", "httpx2"):
        try:
            lib = importlib.import_module(name)
        except ImportError:
            continue

        def handle_request(self, request, _lib=lib):
            body = json.loads(request.read().decode("utf-8"))
            bodies.append(body)
            reply = {"id": "msg_1", "type": "message", "role": "assistant",
                     "model": body["model"], "stop_reason": "tool_use", "stop_sequence": None,
                     "content": [{"type": "thinking", "thinking": "", "signature": "sig-wire"},
                                 {"type": "tool_use", "id": "toolu_1",
                                  "name": body["tools"][0]["name"], "input": {}}],
                     "usage": {"input_tokens": 1, "output_tokens": 1}}
            return _lib.Response(200, json=reply, request=request)

        monkeypatch.setattr(lib.HTTPTransport, "handle_request", handle_request)
        patched.append(name)
    assert patched, "neither httpx nor httpx2 is installed"
    real = tg.create_llm_client

    def with_key(provider, model, base_url=None, **kwargs):
        kwargs["api_key"] = "placeholder"  # never a real key; the transport above answers
        return real(provider=provider, model=model, base_url=base_url, **kwargs)

    monkeypatch.setattr(tg, "create_llm_client", with_key)
    return bodies


@pytest.mark.parametrize(("role", "model", "effort"), [
    (C.ROLE_TRADER, "claude-sonnet-5-6", "high"),
    (C.ROLE_PM, "claude-opus-5-6", "xhigh"),
])
def test_swing_structured_request_body_on_the_real_anthropic_stack(tmp_path, wire, role, model,
                                                                   effort):
    llm = resolver_graph(tmp_path)._llm_for(role)
    auto_tool_structured_output(SingleCallTools(llm), SwingCatalystPick,
                                include_raw=True).invoke("ping")
    assert len(wire) == 1
    body = wire[0]
    assert body["model"] == model
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert body["output_config"] == {"effort": effort}
    assert body["thinking"] == {"type": "adaptive"}
    assert body["max_tokens"] == 32000
    assert body.get("stream") in (None, False)
    assert len(body["tools"]) == 1
    assert not {"temperature", "top_p", "top_k"} & set(body)


def test_swing_re_ask_replays_no_thinking_block(tmp_path, wire):
    """Claude 5.6 answers 400 to a request that returns a thinking block after anything before
    it changed. The re-ask never replays the reply (R10), so it carries no block at all."""
    llm = resolver_graph(tmp_path)._llm_for(C.ROLE_PM)
    messages = [SystemMessage("system block"), HumanMessage("ping")]
    out = auto_tool_structured_output(SingleCallTools(llm), SwingCatalystPick,
                                      include_raw=True).invoke(messages)
    assert out["parsing_error"] is not None  # ``input: {}`` does not validate
    raw = reask_once(llm, SwingCatalystPick, messages, "correction line")
    assert isinstance(raw.content, str)  # 판단 응답은 도구 루프가 아니다: 예전처럼 글
    first, second = wire
    assert (second["system"], second["tools"]) == (first["system"], first["tools"])
    assert second["tool_choice"] == first["tool_choice"]
    assert [m["role"] for m in second["messages"]] == ["user"]
    assert "sig-wire" not in json.dumps(second) and '"thinking", "' not in json.dumps(second)
    text = json.dumps(second["messages"])
    assert "ping" in text and "correction line" in text
