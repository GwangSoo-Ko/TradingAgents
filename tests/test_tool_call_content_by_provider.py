"""tool 호출이 든 응답의 content: 직접 API 의 Claude 만 블록 그대로 두고, 나머지는 글이다.

Claude 의 도구 루프는 받은 생각 블록을 돌려보내야 한다. 다른 공급자의 동작은 그것과 함께
바뀌지 않는다: 같은 ``normalize_content`` 로 글이 된다.
"""

from __future__ import annotations

import sys
import types

import pytest
from langchain_core.messages import AIMessage

BLOCKS = [
    {"type": "thinking", "thinking": "", "signature": "c2ln"},
    {"type": "text", "text": "Looking up."},
    {"type": "tool_use", "id": "toolu_1", "name": "f", "input": {}},
]


def _reply(*, tool_calls: bool) -> AIMessage:
    calls = [{"name": "f", "args": {}, "id": "toolu_1"}] if tool_calls else []
    return AIMessage(content=[dict(b) for b in BLOCKS], tool_calls=calls)


def _invoke(monkeypatch, cls, base, reply: AIMessage) -> AIMessage:
    monkeypatch.setattr(base, "invoke", lambda self, input, config=None, **kwargs: reply)
    return cls.__new__(cls).invoke("q")


def _openai(monkeypatch):
    from langchain_openai import ChatOpenAI

    from tradingagents.llm_clients import openai_client as c

    return [(cls, ChatOpenAI) for cls in (
        c.NormalizedChatOpenAI, c.LocalCompatibleChatOpenAI, c.DeepSeekChatOpenAI,
        c.MinimaxChatOpenAI)]


def _azure(monkeypatch):
    from langchain_openai import AzureChatOpenAI

    from tradingagents.llm_clients.azure_client import NormalizedAzureChatOpenAI

    return [(NormalizedAzureChatOpenAI, AzureChatOpenAI)]


def _google(monkeypatch):
    from langchain_google_genai import ChatGoogleGenerativeAI

    from tradingagents.llm_clients.google_client import NormalizedChatGoogleGenerativeAI

    return [(NormalizedChatGoogleGenerativeAI, ChatGoogleGenerativeAI)]


def _bedrock(monkeypatch):
    from tradingagents.llm_clients import bedrock_client

    class Converse:  # langchain-aws 는 선택 의존성이라 가짜 기반 클래스를 쓴다
        def invoke(self, input, config=None, **kwargs):
            raise AssertionError("patched")

    module = types.ModuleType("langchain_aws")
    module.ChatBedrockConverse = Converse
    monkeypatch.setitem(sys.modules, "langchain_aws", module)
    monkeypatch.setattr(bedrock_client, "_BEDROCK_CLASS", None)
    return [(bedrock_client._bedrock_class(), Converse)]


def _vertex(monkeypatch):
    """vertex_gemini·vertex_anthropic·vertex_grok 이 함께 쓰는 감싸기."""
    from tradingagents.llm_clients import vertex_clients

    class Base:
        def invoke(self, input, config=None, **kwargs):
            raise AssertionError("patched")

    monkeypatch.setattr(vertex_clients, "_NORMALIZED_CLASSES", {})
    return [(vertex_clients._normalized_subclass(Base), Base)]


@pytest.mark.unit
@pytest.mark.parametrize("classes", [_openai, _azure, _google, _bedrock, _vertex],
                         ids=lambda f: f.__name__.lstrip("_"))
def test_other_providers_still_flatten_a_tool_call_reply(monkeypatch, classes):
    for cls, base in classes(monkeypatch):
        out = _invoke(monkeypatch, cls, base, _reply(tool_calls=True))
        assert out.content == "Looking up.", cls.__name__


@pytest.mark.unit
def test_direct_claude_keeps_the_blocks_of_a_tool_call_reply(monkeypatch):
    from langchain_anthropic import ChatAnthropic

    from tradingagents.llm_clients.anthropic_client import NormalizedChatAnthropic

    out = _invoke(monkeypatch, NormalizedChatAnthropic, ChatAnthropic, _reply(tool_calls=True))
    assert out.content == BLOCKS
    answer = _invoke(monkeypatch, NormalizedChatAnthropic, ChatAnthropic, _reply(tool_calls=False))
    assert answer.content == "Looking up."


class _ListReplies:
    """``bind_tools`` 뒤의 ``invoke`` 가 정해 둔 응답을 차례로 준다."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages, config=None):
        self.requests.append(messages)
        return self.replies.pop(0)


@pytest.mark.unit
def test_structured_output_reads_a_tool_call_reply_as_text():
    """구조화 호출의 응답은 도구 루프가 아니다: raw 는 예전처럼 글이고, 다른 tool 을 부른
    응답을 다시 물을 때 그 글을 싣는다(블록과 tool 호출은 싣지 않는다)."""
    from pydantic import BaseModel

    from tradingagents.llm_clients.claude_structured import auto_tool_structured_output

    class Answer(BaseModel):
        word: str

    other = _reply(tool_calls=True)  # 준 적 없는 tool "f" 를 불렀다
    right = AIMessage(content=[{"type": "thinking", "thinking": "", "signature": "c2ln"},
                               {"type": "tool_use", "id": "t2", "name": "Answer",
                                "input": {"word": "yes"}}],
                      tool_calls=[{"name": "Answer", "args": {"word": "yes"}, "id": "t2"}])
    llm = _ListReplies(other, right)
    out = auto_tool_structured_output(llm, Answer, include_raw=True).invoke("q")
    assert out["parsed"] == Answer(word="yes")
    assert out["raw"].content == ""
    replayed = llm.requests[1][-2]
    assert (replayed.type, replayed.content, replayed.tool_calls) == ("ai", "Looking up.", [])
