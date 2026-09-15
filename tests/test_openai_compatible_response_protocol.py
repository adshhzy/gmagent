"""HTTP-envelope contract at the real provider adapter; MockTransport is offline."""
import asyncio
import hashlib
import json

import httpx
import pytest

from gmagent import openai_compatible_chat as chat


SECRET = "protocol-test-key-NEVER-EXPOSE-abcdef0123456789"
PRIVATE = "PRIVATE_PROVIDER_RESPONSE_DO_NOT_ECHO"
TOOL = "emit_response_protocol_test"
OUTPUT = '{  "answer": "原样保留中文", "value": 7 }'
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"},
          "value": {"type": "integer"}}, "required": ["answer", "value"], "additionalProperties": False}


def named(name=TOOL, arguments=OUTPUT):
    return {"id": "call-test", "type": "function", "function": {"name": name, "arguments": arguments}}


def envelope(message, *, finish_reason="tool_calls"):
    return {"id": "response-test", "model": "model-test", "choices": [{"index": 0,
            "message": message, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 101, "completion_tokens": 17, "total_tokens": 118}}


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def test_protocol_usage_extras_do_not_leak_credentials(adapter):
    run, sent, parsed, path = adapter
    body = envelope({"tool_calls": [named(name="wrong-tool")]})
    body["usage"]["note"] = SECRET
    with pytest.raises(chat.ProviderProtocolError) as caught:
        run(encoded(body))
    assert len(sent) == 1 and parsed == []
    assert SECRET not in json.dumps(caught.value.response_meta)
    assert "raw" not in caught.value.response_meta["usage"]
    assert SECRET not in path.read_text("utf-8")


@pytest.fixture
def adapter(monkeypatch, tmp_path):
    sent, parsed = [], []
    configured = {"raw": b"null", "status": 200}
    path = tmp_path / "protocol-io.jsonl"
    monkeypatch.setenv("GM_AGENT_LLM_IO_LOG", str(path))
    monkeypatch.setenv("GM_AGENT_LLM_IO_MODE", "full")
    real_client = httpx.AsyncClient

    def handle(request):
        sent.append(request)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        return httpx.Response(configured["status"], content=configured["raw"],
                              headers={"content-type": "application/json"})

    def client(**kwargs):
        return real_client(**kwargs, transport=httpx.MockTransport(handle), trust_env=False)

    async def forbid_network(*args, **kwargs):
        raise AssertionError("A protocol unit test must never reach a network transport")

    monkeypatch.setattr(chat.httpx, "AsyncClient", client)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbid_network)

    def run(raw, *, mode="named_tool", parser=None):
        configured["raw"] = raw

        def parse(text):
            parsed.append(text)
            return parser(text) if parser else json.loads(text)

        return asyncio.run(chat.call_openai_compatible_structured_skill(
            {"message": "test"}, api_key=SECRET, base_url="https://offline.invalid/v1",
            model="model-test", provider_label="TestProvider", timeout_seconds=1,
            instructions="Return only the requested structured value.", output_name="response_protocol_test",
            output_schema=SCHEMA, parse_output=parse, structured_output_mode=mode,
            strict_tool_schema=True, max_output_tokens=64))

    return run, sent, parsed, path


INVALID = [
    ("empty", b""), ("non_json", ("<html>" + PRIVATE + SECRET + "</html>").encode()),
    ("null", b"null"), ("array", b"[]"), ("number", b"42"), ("boolean", b"true"),
    ("string", encoded(PRIVATE + SECRET)), ("missing_choices", encoded({"id": "test"})),
    ("null_choices", encoded({"choices": None})), ("object_choices", encoded({"choices": {}})),
    ("empty_choices", encoded({"choices": []})), ("bad_choice", encoded({"choices": [None]})),
    ("missing_message", encoded({"choices": [{}]})), ("bad_message", encoded({"choices": [{"message": []}]})),
    ("null_message", encoded({"choices": [{"message": None}]})),
    ("missing_tool", encoded(envelope({"role": "assistant", "content": OUTPUT}))),
    ("empty_tools", encoded(envelope({"tool_calls": []}))),
    ("wrong_tool", encoded(envelope({"tool_calls": [named("wrong_name")], "content": OUTPUT}))),
    ("bad_tool", encoded(envelope({"tool_calls": [None]}))),
    ("bad_function", encoded(envelope({"tool_calls": [{"type": "function", "function": None}]}))),
    ("missing_arguments", encoded(envelope({"tool_calls": [{"type": "function", "function": {"name": TOOL}}]}))),
    ("empty_arguments", encoded(envelope({"tool_calls": [named(arguments="")]}))),
    ("null_arguments", encoded(envelope({"tool_calls": [named(arguments=None)]}))),
    ("numeric_arguments", encoded(envelope({"tool_calls": [named(arguments=7)]}))),
    ("multiple_named_tools", encoded(envelope({"tool_calls": [named(), named()]}))),
    ("mixed_multiple_tools", encoded(envelope({"tool_calls": [named("wrong_name"), named()]}))),
    ("multiple_choices", encoded({"choices": envelope({"tool_calls": [named()]})["choices"] * 2})),
]


@pytest.mark.parametrize("label,raw", INVALID, ids=[x[0] for x in INVALID])
def test_invalid_http200_envelope_never_reaches_semantic_parser(adapter, label, raw):
    run, sent, parsed, path = adapter
    with pytest.raises(chat.ProviderProtocolError) as captured:
        run(raw)
    assert len(sent) == 1 and parsed == []
    exc = captured.value
    assert isinstance(exc, RuntimeError) and not isinstance(exc, chat.StructuredOutputError)
    assert exc.category
    assert exc.status_code == exc.response_meta["http_status"] == 200
    assert exc.response_meta["response_body_length"] == len(raw)
    assert exc.response_meta["response_body_sha256"] == hashlib.sha256(raw).hexdigest()
    assert {"response_body_type", "json_decode_status"} <= exc.response_meta.keys()
    assert len(exc.response_meta.get("response_preview", "")) <= 1024
    text = path.read_text(encoding="utf-8")
    log = json.loads(text)
    assert log["status"] == 200 and log.get("error")
    assert log["response"]["body"]["protocol_error"] == exc.category
    assert log["response"]["body"]["http_status"] == 200
    assert log["response"]["body"]["response_body_length"] == len(raw)
    assert SECRET not in text + str(exc) + repr(exc.response_meta)
    assert PRIVATE not in str(exc)  # Stable errors do not echo provider text.
    assert hashlib.sha256(raw).hexdigest() in json.dumps(exc.response_meta)
    assert hashlib.sha256(raw).hexdigest() in text
    assert log["response"]["parsed_output"] is None


@pytest.mark.parametrize("message,category", [
    ({"role": "assistant", "content": None}, "provider_missing_content"),
    ({"role": "assistant", "content": ""}, "provider_missing_content"),
    ({"role": "assistant", "content": [{"type": "text", "text": OUTPUT},
        {"type": "image_url", "image_url": {"url": "https://offline.invalid/image"}}]}, "provider_missing_content"),
    ({"role": "assistant", "refusal": "blocked", "content": OUTPUT}, "provider_refusal"),
])
def test_json_schema_invalid_message_content_is_not_salvaged(adapter, message, category):
    run, sent, parsed, path = adapter
    raw = encoded(envelope(message))
    with pytest.raises(chat.ProviderProtocolError) as captured:
        run(raw, mode="json_schema")
    assert captured.value.category == category
    assert parsed == [] and len(sent) == 1
    body = json.loads(path.read_text(encoding="utf-8"))["response"]["body"]
    assert body["protocol_error"] == category and body["response_body_length"] == len(raw)
    assert body["response_body_sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("mode", ["json_schema", "named_tool"])
def test_valid_reply_preserves_payload_and_existing_metadata(adapter, mode):
    run, sent, parsed, path = adapter
    message = {"role": "assistant", "content": OUTPUT} if mode == "json_schema" else {
        "role": "assistant", "content": None, "tool_calls": [named()]}
    finish = "stop" if mode == "json_schema" else "tool_calls"
    result, meta = run(encoded(envelope(message, finish_reason=finish)), mode=mode)
    assert result == json.loads(OUTPUT) and parsed == [OUTPUT]
    assert len(sent) == 1
    assert meta["response_id"] == "response-test" and meta["finish_reason"] == finish
    assert meta["structured_output_mode"] == mode and meta["strict_tool_schema"] is True
    assert meta["usage"]["input_tokens"] == 101 and meta["usage"]["output_tokens"] == 17
    assert meta["usage"]["total_tokens"] == 118 and meta["prompt_cache_key_sent"] is False
    log = json.loads(path.read_text(encoding="utf-8"))
    assert log["status"] == 200 and "error" not in log
    assert log["response"]["parsed_output"] == result
    assert SECRET not in json.dumps(log)


@pytest.mark.parametrize("mode,message", [
    ("named_tool", {"tool_calls": named()}),
    ("named_tool", {"tool_calls": [named(arguments=json.loads(OUTPUT))]}),
    ("json_schema", {"content": json.loads(OUTPUT)}),
    ("json_schema", {"content": [{"type": "text", "text": OUTPUT[:10]},
                                  {"type": "text", "text": OUTPUT[10:]}]}),
])
def test_preexisting_lossless_representations_remain_supported(adapter, mode, message):
    run, sent, parsed, path = adapter
    result, meta = run(encoded(envelope(message)), mode=mode)
    assert result == json.loads(OUTPUT) and len(parsed) == len(sent) == 1
    assert meta["response_id"] == "response-test"
    assert json.loads(path.read_text(encoding="utf-8"))["response"]["parsed_output"] == result


def test_invalid_semantic_json_remains_structured_error_not_protocol_error(adapter):
    run, sent, parsed, path = adapter
    with pytest.raises(chat.StructuredOutputError) as captured:
        run(encoded(envelope({"tool_calls": [named(arguments="not valid JSON")]})))
    assert len(sent) == 1 and parsed == ["not valid JSON"]
    assert captured.value.category == "invalid_json_arguments"
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == 200
