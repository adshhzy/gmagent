from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import gmagent.openai_client as responses
import gmagent.openai_compatible_chat as compatible
import gmagent.structured_llm as structured
from gmagent.latency_probe import capture_latency_trace
from gmagent.openai_compatible_chat import StructuredOutputError


SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def _stub_http(monkeypatch, body: dict):
    requests: list[dict] = []
    original_client = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=body)

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=transport, **kwargs
    ))
    return requests


def _chat_body(text: str = "{}", finish: str = "stop", *, tool: bool = False):
    message = (
        {"tool_calls": [{"type": "function", "function": {
            "name": "emit_short_op", "arguments": text,
        }}]}
        if tool else {"role": "assistant", "content": text}
    )
    return {
        "id": "chat-short-op", "choices": [{"message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 21, "completion_tokens": 8, "total_tokens": 29},
    }


def _call_chat(**kwargs):
    return asyncio.run(compatible.call_openai_compatible_structured_skill(
        {"message": "上限改为4"}, api_key="test-key", base_url="https://test.invalid/v1",
        model="test-model", provider_label="Test", timeout_seconds=1,
        instructions="Return JSON", output_name="short_op", output_schema=SCHEMA,
        parse_output=kwargs.pop("parse_output", json.loads), **kwargs,
    ))


def _call_responses(**kwargs):
    return asyncio.run(responses.call_openai_structured_skill(
        {"message": "上限改为4"}, api_key="test-key", model="test-model",
        reasoning_effort="low", timeout_seconds=1, instructions="Return JSON",
        output_name="short_op", output_schema=SCHEMA,
        parse_output=kwargs.pop("parse_output", json.loads), **kwargs,
    ))


@pytest.mark.parametrize("budget,benchmark,override,expected", [
    (192, None, None, 192),
    (192, 128, None, 128),
    (192, 256, None, 192),
    (192, 256, 64, 64),
    (192, 64, 128, 64),
    (None, None, None, None),
    (None, 128, None, 128),
    # Legacy overrides still win when the caller did not opt into a budget.
    (None, 128, 256, 256),
])
def test_chat_per_call_budget_composes_without_changing_default(
    monkeypatch, budget, benchmark, override, expected,
):
    requests = _stub_http(monkeypatch, _chat_body())
    kwargs = {} if budget is None else {"max_output_tokens": budget}
    if override is not None:
        kwargs["request_overrides"] = {"max_tokens": override}
    with capture_latency_trace("budget", max_output_tokens=benchmark):
        result, meta = _call_chat(**kwargs)
    assert result == {}
    assert requests[0].get("max_tokens") == expected
    assert "max_output_tokens" not in requests[0]
    if budget is not None:
        assert meta["max_output_tokens"] == expected


@pytest.mark.parametrize("budget,benchmark,expected", [
    (192, None, 192), (192, 128, 128), (192, 256, 192),
    (None, None, None), (None, 128, None),
])
def test_responses_per_call_budget_composes_without_changing_default(
    monkeypatch, budget, benchmark, expected,
):
    requests = _stub_http(monkeypatch, {"id": "resp-short", "output_text": "{}"})
    kwargs = {} if budget is None else {"max_output_tokens": budget}
    with capture_latency_trace("budget", max_output_tokens=benchmark):
        result, meta = _call_responses(**kwargs)
    assert result == {}
    assert requests[0].get("max_output_tokens") == expected
    assert "max_tokens" not in requests[0]
    if budget is not None:
        assert meta["max_output_tokens"] == expected


@pytest.mark.parametrize("text", ["", '{"op":', "{}"])
@pytest.mark.parametrize("tool", [False, True])
def test_chat_length_finish_is_rejected_before_parsing_even_valid_json(monkeypatch, text, tool):
    _stub_http(monkeypatch, _chat_body(text, "length", tool=tool))
    parsed: list[str] = []
    with pytest.raises(StructuredOutputError) as captured:
        _call_chat(
            max_output_tokens=192,
            structured_output_mode="named_tool" if tool else "json_schema",
            parse_output=lambda raw: parsed.append(raw),
        )
    assert parsed == []
    assert captured.value.category == "output_truncated"
    assert captured.value.response_meta["output_truncated"] is True
    assert captured.value.response_meta["finish_reason"] == "length"
    assert captured.value.response_meta["usage"]["output_tokens"] == 8
    assert captured.value.output_length == len(text)


@pytest.mark.parametrize("text", ["", '{"op":', "{}"])
def test_responses_truncation_is_rejected_before_parsing_even_valid_json(monkeypatch, text):
    _stub_http(monkeypatch, {
        "id": "resp-truncated", "status": "incomplete", "output_text": text,
        "incomplete_details": {"reason": "max_output_tokens"},
        "usage": {"input_tokens": 21, "output_tokens": 192},
    })
    parsed: list[str] = []
    with pytest.raises(StructuredOutputError) as captured:
        _call_responses(max_output_tokens=192, parse_output=lambda raw: parsed.append(raw))
    assert parsed == []
    assert captured.value.category == "output_truncated"
    assert captured.value.response_meta["incomplete_reason"] == "max_output_tokens"
    assert captured.value.response_meta["usage"]["output_tokens"] == 192


def test_responses_non_budget_incomplete_is_not_accepted(monkeypatch):
    _stub_http(monkeypatch, {
        "status": "incomplete", "output_text": "{}",
        "incomplete_details": {"reason": "content_filter"},
    })
    parsed: list[str] = []
    with pytest.raises(StructuredOutputError) as captured:
        _call_responses(parse_output=lambda raw: parsed.append(raw))
    assert parsed == []
    assert captured.value.category == "output_incomplete"
    assert captured.value.response_meta["output_truncated"] is False


@pytest.mark.parametrize("budget", [0, -1, True, 1.5, "192"])
@pytest.mark.parametrize("call", [_call_chat, _call_responses])
def test_invalid_explicit_budget_fails_before_network(monkeypatch, budget, call):
    requests = _stub_http(monkeypatch, _chat_body())
    with pytest.raises(ValueError, match="max_output_tokens must be a positive integer"):
        call(max_output_tokens=budget)
    assert requests == []


@pytest.mark.parametrize("model,env,callee", [
    ("gpt-test", "OPENAI_API_KEY", "call_openai_structured_skill"),
    ("deepseek:deepseek-v4-flash", "DEEPSEEK_API_KEY", "call_openai_compatible_structured_skill"),
])
@pytest.mark.parametrize("budget", [None, 192])
def test_generic_structured_entrypoint_forwards_only_explicit_budget(
    monkeypatch, model, env, callee, budget,
):
    calls: list[dict] = []

    async def fake_provider(payload, **kwargs):
        calls.append(kwargs)
        return {}, {"usage": {"input_tokens": 21, "output_tokens": 8}}

    monkeypatch.setenv(env, "test-key")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)
    monkeypatch.setattr(structured, callee, fake_provider)
    kwargs = {} if budget is None else {"max_output_tokens": budget}
    result, _ = asyncio.run(structured.run_structured_skill(
        {}, instructions="Return JSON", output_name="short_op", output_schema=SCHEMA,
        parse_output=json.loads, model=model, retry_limit=0, **kwargs,
    ))
    assert result == {}
    assert calls[0].get("max_output_tokens") == budget
    assert ("max_output_tokens" in calls[0]) is (budget is not None)


def test_generic_truncation_keeps_usage_and_does_not_parse_or_retry(monkeypatch):
    requests = _stub_http(monkeypatch, _chat_body("{}", "length", tool=True))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)
    parsed: list[str] = []
    with pytest.raises(StructuredOutputError) as captured:
        asyncio.run(structured.run_structured_skill(
            {}, instructions="Return JSON", output_name="short_op", output_schema=SCHEMA,
            parse_output=lambda raw: parsed.append(raw), model="deepseek:deepseek-v4-flash",
            max_output_tokens=192, retry_limit=0, retry_structured_output=False,
        ))
    assert len(requests) == 1
    assert parsed == []
    assert captured.value.planner_meta["attempts"][0]["failure_category"] == "output_truncated"
    assert captured.value.planner_meta["usage"]["output_tokens"] == 8


@pytest.mark.skipif(
    not hasattr(compatible, "_perform_streaming_request"),
    reason="Integration release excludes the optional benchmark streaming transport; non-streaming truncation is tested separately",
)
def test_streamed_chat_truncation_is_rejected_before_parsing(monkeypatch):
    requests: list[dict] = []
    original_client = httpx.AsyncClient
    chunks = [
        {"id": "stream-short", "choices": [{"index": 0, "delta": {"tool_calls": [{
            "index": 0, "type": "function", "function": {
                "name": "emit_short_op", "arguments": "{}",
            },
        }]}, "finish_reason": None}]},
        {"id": "stream-short", "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
        {"id": "stream-short", "choices": [], "usage": {"prompt_tokens": 21, "completion_tokens": 8}},
    ]

    def handle(request):
        requests.append(json.loads(request.content))
        content = "\n\n".join(f"data: {json.dumps(chunk)}" for chunk in chunks) + "\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=content, headers={"Content-Type": "text/event-stream"})

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=transport, **kwargs
    ))
    parsed: list[str] = []
    with capture_latency_trace("stream-budget", stream_llm=True, max_output_tokens=256) as trace:
        with pytest.raises(StructuredOutputError) as captured:
            _call_chat(
                max_output_tokens=192, structured_output_mode="named_tool",
                parse_output=lambda raw: parsed.append(raw),
            )
    assert parsed == []
    assert requests[0]["max_tokens"] == 192
    assert requests[0]["stream"] is True
    assert captured.value.category == "output_truncated"
    assert captured.value.response_meta["usage"]["output_tokens"] == 8
    assert trace.events[-1].status == "output_truncated"
