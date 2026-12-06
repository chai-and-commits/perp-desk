from types import SimpleNamespace as NS

import httpx
import openai
import pytest
from pydantic import BaseModel, Field

from desk.llm.base import LLMResult, ToolCall, ToolSpec
from desk.llm.providers import (
    AnthropicLLM,
    FakeLLM,
    GroqLLM,
    LLMUnavailable,
    StructuredOutputError,
    cost_usd,
    to_anthropic,
)

PRICING = {"anthropic/claude-sonnet-5-5": {"input": 3.0, "output": 15.0},
           "groq/llama-3.3-70b-versatile": {"input": 0.0, "output": 0.0},
           "fake/priced": {"input": 1.0, "output": 2.0}}


class Proposal(BaseModel):
    symbol: str
    side: str
    size_usd: float = Field(gt=0)


def test_cost_from_pricing():
    assert cost_usd("anthropic", "claude-sonnet-5-5", 1_000_000, 100_000, PRICING) == pytest.approx(4.5)
    assert cost_usd("groq", "llama-3.3-70b-versatile", 10**6, 10**6, PRICING) == 0.0
    assert cost_usd("unknown", "x", 10**6, 10**6, PRICING) == 0.0


def test_fake_result_cost_uses_pricing():
    llm = FakeLLM([LLMResult(text="hi", tokens_in=1000, tokens_out=500)], model="priced", pricing=PRICING)
    r = llm.complete([{"role": "user", "content": "x"}])
    assert r.cost_usd == pytest.approx((1000 * 1 + 500 * 2) / 1e6)
    assert (r.provider, r.model) == ("fake", "priced")


def test_structured_retries_then_succeeds():
    llm = FakeLLM([
        "Sure! here: {symbol: 'BTC', side: 'long'",            # truncated, missing field
        '```json\n{"symbol": "BTC", "side": "long", "size_usd": "-5"}\n```',  # violates gt=0
        '{"symbol": "BTC", "side": "long", "size_usd": "1,500",}',
    ])
    obj, res = llm.structured([{"role": "user", "content": "propose"}], Proposal, max_retries=2)
    assert obj == Proposal(symbol="BTC", side="long", size_usd=1500.0)
    assert res.attempts == 3
    assert res.tokens_in > 0 and res.tokens_out > 0
    # schema went into the system prompt, validation errors were fed back verbatim
    assert "size_usd" in llm.calls[0][0]["content"] and llm.calls[0][0]["role"] == "system"
    assert "size_usd" in llm.calls[2][-1]["content"] and "greater than 0" in llm.calls[2][-1]["content"]


def test_structured_raises_after_retries():
    llm = FakeLLM(["not json at all"])
    with pytest.raises(StructuredOutputError) as ei:
        llm.structured([{"role": "user", "content": "x"}], Proposal, max_retries=1)
    assert ei.value.raw == "not json at all"
    assert ei.value.result.attempts == 2
    assert len(llm.calls) == 2


def test_fake_default_structured_returns_valid_instance():
    class Plan(BaseModel):
        action: str = "hold"
        confidence: float
        reasons: list[str]
    obj, _ = FakeLLM().structured([{"role": "user", "content": "x"}], Plan)
    assert obj.action == "hold"


def test_fake_stream():
    llm = FakeLLM(["hello there world"])
    items = list(llm.stream([{"role": "user", "content": "x"}]))
    assert "".join(i for i in items if isinstance(i, str)) == "hello there world"
    assert isinstance(items[-1], LLMResult) and items[-1].text == "hello there world"


def _status_error(code: int, headers: dict | None = None):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(code, request=req, headers=headers or {})
    cls = {429: openai.RateLimitError, 500: openai.InternalServerError, 401: openai.AuthenticationError,
           400: openai.BadRequestError}[code]
    return cls("err", response=resp, body=None)


def _chat_response(text="ok", tool_calls=None):
    msg = NS(content=text, tool_calls=tool_calls)
    return NS(choices=[NS(message=msg)], usage=NS(prompt_tokens=11, completion_tokens=7))


class FakeOpenAIClient:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.kwargs = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.kwargs.append(kw)
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def test_groq_retries_on_429_respecting_retry_after_then_succeeds():
    sleeps = []
    client = FakeOpenAIClient([_status_error(429, {"retry-after": "3"}), _status_error(500), _chat_response()])
    llm = GroqLLM("llama-3.3-70b-versatile", client=client, pricing=PRICING, sleep=sleeps.append)
    r = llm.complete([{"role": "user", "content": "hi"}])
    assert r.text == "ok" and r.tokens_in == 11 and r.tokens_out == 7 and r.cost_usd == 0.0
    assert sleeps[0] == 3.0 and len(sleeps) == 2


def test_groq_unavailable_after_retries():
    client = FakeOpenAIClient([_status_error(500)] * 4)
    llm = GroqLLM("m", client=client, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        llm.complete([{"role": "user", "content": "hi"}])


def test_auth_error_is_unavailable_without_retry():
    client = FakeOpenAIClient([_status_error(401)])
    with pytest.raises(LLMUnavailable):
        GroqLLM("m", client=client, sleep=lambda s: None).complete([{"role": "user", "content": "hi"}])


def test_missing_key_is_unavailable():
    with pytest.raises(LLMUnavailable):
        GroqLLM("m", api_key=None).complete([{"role": "user", "content": "hi"}])


def test_groq_tool_calls_and_json_mode():
    tc = NS(id="c1", function=NS(name="get_price", arguments='{"symbol": "ETH"}'))
    client = FakeOpenAIClient([_chat_response(None, [tc]), _chat_response('{"symbol":"ETH","side":"short",'
                                                                          '"size_usd":100}')])
    llm = GroqLLM("m", client=client)
    tool = ToolSpec("get_price", "price", {"type": "object", "properties": {"symbol": {"type": "string"}}})
    r = llm.complete([{"role": "user", "content": "x"}], tools=[tool])
    assert r.tool_calls == [ToolCall("c1", "get_price", {"symbol": "ETH"})]
    assert client.kwargs[0]["tools"][0]["function"]["name"] == "get_price"
    obj, _ = llm.structured([{"role": "user", "content": "x"}], Proposal)
    assert obj.side == "short"
    assert client.kwargs[1]["response_format"] == {"type": "json_object"}


def test_to_anthropic_conversion():
    system, msgs = to_anthropic([
        {"role": "system", "content": "be terse"},
        {"role": "user", "content": "price?"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "get_price", "arguments": '{"symbol":"BTC"}'}},
            {"id": "t2", "type": "function", "function": {"name": "get_price", "arguments": '{"symbol":"ETH"}'}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "100"},
        {"role": "tool", "tool_call_id": "t2", "content": "50"},
    ])
    assert system == "be terse"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"][0] == {"type": "tool_use", "id": "t1", "name": "get_price", "input": {"symbol": "BTC"}}
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["t1", "t2"]  # both results in ONE user turn


def test_anthropic_complete_maps_usage_and_tools():
    captured = {}
    msg = NS(content=[NS(type="thinking", thinking=""), NS(type="text", text="ok "),
                      NS(type="tool_use", id="tu1", name="get_price", input={"symbol": "SOL"})],
             usage=NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                      cache_creation_input_tokens=0))

    def create(**kw):
        captured.update(kw)
        return msg

    llm = AnthropicLLM("claude-sonnet-5-5", client=NS(messages=NS(create=create)), pricing=PRICING)
    r = llm.complete([{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
                     tools=[ToolSpec("get_price", "p", {"type": "object"})])
    assert r.text == "ok " and r.tool_calls[0].arguments == {"symbol": "SOL"}
    assert r.cost_usd == pytest.approx((1000 * 3 + 200 * 15) / 1e6)
    assert captured["system"] == "sys" and "temperature" not in captured
    assert captured["tools"][0]["input_schema"] == {"type": "object"}


def test_repr_never_contains_key():
    key = "gsk_supersecretvalue1234567890"
    for llm in (GroqLLM("m", api_key=key), AnthropicLLM("claude-sonnet-5-5", api_key="sk-ant-" + key)):
        assert key not in repr(llm) and key not in str(llm)
        assert key not in repr(vars(llm))


def test_groq_stream_collects_text_tools_and_usage():
    def chunk(content=None, tcs=None, usage=None, choices=True):
        return NS(choices=[NS(delta=NS(content=content, tool_calls=tcs))] if choices else [], usage=usage)
    tc1 = NS(index=0, id="c1", function=NS(name="get_price", arguments='{"sym'))
    tc2 = NS(index=0, id=None, function=NS(name=None, arguments='bol": "BTC"}'))
    chunks = [chunk("Hel"), chunk("lo"), chunk(tcs=[tc1]), chunk(tcs=[tc2]),
              chunk(choices=False, usage=NS(prompt_tokens=5, completion_tokens=3))]
    client = FakeOpenAIClient([iter(chunks)])
    items = list(GroqLLM("m", client=client).stream([{"role": "user", "content": "x"}]))
    assert items[:2] == ["Hel", "lo"]
    final = items[-1]
    assert final.text == "Hello" and (final.tokens_in, final.tokens_out) == (5, 3)
    assert final.tool_calls == [ToolCall("c1", "get_price", {"symbol": "BTC"})]


def test_anthropic_stream():
    final_msg = NS(content=[NS(type="text", text="ab")], usage=NS(input_tokens=10, output_tokens=2))

    class S:
        text_stream = iter(["a", "b"])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return final_msg

    llm = AnthropicLLM("claude-sonnet-5-5", client=NS(messages=NS(stream=lambda **kw: S())), pricing=PRICING)
    items = list(llm.stream([{"role": "user", "content": "x"}]))
    assert items[:2] == ["a", "b"] and items[-1].text == "ab" and items[-1].cost_usd > 0


def test_structured_rejects_truncated_output_and_reprompts():
    # cut off mid-number: "40" arrived as "4"; bracket auto-closing would make that a valid, wrong value
    llm = FakeLLM([
        LLMResult(text='{"symbol": "BTC", "side": "long", "size_usd": 4', stop_reason="length"),
        '{"symbol": "BTC", "side": "long", "size_usd": 40}',
    ])
    obj, res = llm.structured([{"role": "user", "content": "propose"}], Proposal)
    assert obj.size_usd == 40.0 and res.attempts == 2
    assert "cut off" in llm.calls[1][-1]["content"]


def test_structured_never_closes_brackets_of_cut_off_json():
    llm = FakeLLM(['{"symbol": "BTC", "side": "long", "size_usd": 4'])  # no stop_reason reported
    with pytest.raises(StructuredOutputError):
        llm.structured([{"role": "user", "content": "x"}], Proposal, max_retries=0)


def test_providers_report_stop_reason():
    resp = _chat_response('{"a": 1')
    resp.choices[0].finish_reason = "length"
    llm = GroqLLM("llama-3.3-70b-versatile", client=FakeOpenAIClient([resp]), pricing=PRICING)
    assert llm.complete([{"role": "user", "content": "x"}]).stop_reason == "length"
