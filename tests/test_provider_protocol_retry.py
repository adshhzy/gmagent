"""Offline HTTP tests of protocol retry boundaries through run_structured_skill."""
import asyncio
import hashlib
import json

import httpx
import pytest

from gmagent import structured_llm as skills
from gmagent.openai_compatible_chat import ProviderProtocolError


SECRET = "offline-protocol-retry-secret-do-not-log"
OUTPUT = '{"answer":"完整原始语义","value":7}'
PAYLOAD = {"message": "请保留全部内容", "context": {"tasks": []}}
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"},
          "value": {"type": "integer"}}, "required": ["answer", "value"],
          "additionalProperties": False}
MISSING = object()


def response(usage=MISSING, *, refusal=False, bad_tool=False):
    message = {"role": "assistant", "tool_calls": [{"type": "function", "function": {
        "name": "wrong" if bad_tool else "emit_protocol_retry_test", "arguments": OUTPUT}}]}
    if refusal:
        message["refusal"] = "declined"
    body = {"id": "test-response", "choices": [{"message": message, "finish_reason": "tool_calls"}]}
    if usage is not MISSING:
        body["usage"] = usage
    return json.dumps(body, ensure_ascii=False).encode()


@pytest.fixture
def runner(monkeypatch, tmp_path):
    sent, parsed, pending = [], [], []
    path = tmp_path / "retry-io.jsonl"
    monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://offline.invalid/v1")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "0")
    monkeypatch.setenv("GM_STRUCTURED_SKILL_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("GM_AGENT_LLM_IO_LOG", str(path))
    monkeypatch.setenv("GM_AGENT_LLM_IO_MODE", "full")
    original_client = httpx.AsyncClient

    def handle(request):
        sent.append(request.content)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert pending, "Unexpected additional physical HTTP call"
        return httpx.Response(200, content=pending.pop(0))

    def client(**kwargs):
        return original_client(**kwargs, transport=httpx.MockTransport(handle), trust_env=False)

    async def forbid_network(*args, **kwargs):
        raise AssertionError("Real network access is forbidden")

    def forbid_semantic_retry(*args, **kwargs):
        raise AssertionError("Protocol errors must not invoke semantic recovery")

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbid_network)
    monkeypatch.setattr(skills, "with_structured_retry_feedback", forbid_semantic_retry)

    def run(responses, retry_limit):
        pending.extend(responses)

        def parse(text):
            parsed.append(text)
            return json.loads(text)

        return asyncio.run(skills.run_structured_skill(
            PAYLOAD, instructions="Return the complete requested value.",
            output_name="protocol_retry_test", output_schema=SCHEMA, parse_output=parse,
            model="deepseek:deepseek-v4-flash", retry_limit=retry_limit,
            retry_payload_builder=forbid_semantic_retry, timeout_seconds=1))

    return run, sent, parsed, path


def test_zero_retry_protocol_error_keeps_evidence_and_planner_meta(runner):
    run, sent, parsed, path = runner
    raw = ("<html>" + SECRET + "</html>").encode()
    with pytest.raises(ProviderProtocolError) as caught:
        run([raw], 0)
    error = caught.value
    assert len(sent) == 1 and parsed == []
    assert error.category == "provider_invalid_json" and error.status_code == 200
    assert error.response_meta["response_body_sha256"] == hashlib.sha256(raw).hexdigest()
    assert error.response_meta["response_body_length"] == len(raw)
    meta = error.planner_meta
    assert meta["attempt_count"] == 1 and meta["retry_count"] == 0
    assert meta["failure_category"] == error.category and meta["http_status"] == 200
    assert meta["provider_response_received"] is True and meta["llm_called"] is True
    assert meta["usage_available"] is False
    for key, value in error.response_meta.items():
        assert meta[key] == value
    assert meta["attempts"][0]["provider_protocol"] == error.response_meta
    logs = path.read_text(encoding="utf-8")
    assert SECRET not in logs + str(error) + repr(meta)
    assert json.loads(logs)["status"] == 200


def test_protocol_retry_resends_identical_payload_without_semantic_feedback(runner):
    run, sent, parsed, _ = runner
    usage = {"prompt_tokens": 101, "completion_tokens": 17, "total_tokens": 118}
    result, meta = run([b"null", response(usage)], 1)
    assert result == json.loads(OUTPUT) and parsed == [OUTPUT]
    assert len(sent) == 2 and sent[0] == sent[1]
    assert b"structured_retry_feedback" not in sent[0]
    assert meta["attempt_count"] == 2 and meta["retry_count"] == 1
    assert meta["protocol_failure_count"] == 1 and meta["usage_complete"] is False
    assert meta["usage_available"] is True and meta["usage"]["total_tokens"] == 118
    first = meta["attempts"][0]
    assert first["failure_category"] == "provider_invalid_body_type"
    assert first["provider_protocol"]["http_status"] == 200
    assert first["provider_protocol"]["usage_available"] is False


def test_repeated_bad_protocol_stops_at_two_http_calls(runner):
    run, sent, parsed, _ = runner
    with pytest.raises(ProviderProtocolError) as caught:
        run([b"null", b"[]"], 1)
    meta = caught.value.planner_meta
    assert len(sent) == 2 and parsed == [] and sent[0] == sent[1]
    assert meta["attempt_count"] == 2 and meta["retry_count"] == 1
    assert all(row["failure_category"] == "provider_invalid_body_type" for row in meta["attempts"])
    assert all(row["provider_protocol"]["http_status"] == 200 for row in meta["attempts"])


def test_provider_refusal_is_not_retried(runner):
    run, sent, parsed, _ = runner
    with pytest.raises(ProviderProtocolError) as caught:
        run([response(refusal=True)], 3)
    assert caught.value.category == "provider_refusal"
    assert len(sent) == 1 and parsed == []
    assert caught.value.planner_meta["attempt_count"] == 1


@pytest.mark.parametrize("usage", [MISSING, None, [], "invalid", {},
    {"prompt_tokens": "bad"}, {"completion_tokens": -1}, {"total_tokens": True}])
def test_valid_semantic_output_survives_missing_or_invalid_usage(runner, usage):
    run, sent, parsed, _ = runner
    result, meta = run([response(usage)], 0)
    assert result == json.loads(OUTPUT) and parsed == [OUTPUT] and len(sent) == 1
    assert meta["usage_available"] is False
    assert meta["response_id"] == "test-response"
    assert meta["attempt_count"] == 1 and meta["retry_count"] == 0


def test_bad_optional_usage_details_do_not_discard_valid_counters_or_output(runner):
    run, sent, parsed, _ = runner
    usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5,
             "prompt_tokens_details": "invalid"}
    result, meta = run([response(usage)], 0)
    assert result == json.loads(OUTPUT) and parsed == [OUTPUT] and len(sent) == 1
    assert meta["usage_available"] is True and meta["usage"]["total_tokens"] == 5


def test_known_protocol_failure_usage_is_preserved_and_summed(runner):
    run, sent, _, _ = runner
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    result, meta = run([response(usage, bad_tool=True), response(usage)], 1)
    assert result == json.loads(OUTPUT) and len(sent) == 2 and sent[0] == sent[1]
    assert meta["protocol_failure_count"] == 1 and meta["usage_complete"] is True
    assert meta["usage"]["total_tokens"] == 30
    assert meta["attempts"][0]["provider_protocol"]["usage"]["total_tokens"] == 15
