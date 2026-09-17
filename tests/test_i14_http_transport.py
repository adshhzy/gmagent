"""Offline connection lifetime, byte parity and content-free phase telemetry."""
import asyncio
import inspect
import json

import httpx
import pytest

from gmagent import llm_http_transport as transport
from gmagent import openai_compatible_chat as chat
from gmagent.intent_application_service import GMAgentEngineV65


SECRET = "offline-key-never-in-timing"


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.delenv("GM_AGENT_CHAT_CONNECTION_REUSE", raising=False)
    monkeypatch.setenv("GM_AGENT_LLM_IO_MODE", "off")
    real_client = httpx.AsyncClient
    clients, requests = [], []
    state = {"mode": "ok", "trace": True}

    async def handle(request):
        requests.append(request)
        trace = request.extensions.get("trace")
        if trace and state["trace"]:
            for event in ("connection.connect_tcp", "connection.start_tls",
                          "http11.send_request_headers", "http11.send_request_body",
                          "http11.receive_response_headers", "http11.receive_response_body"):
                await trace(event + ".started", {"secret": SECRET, "request": request})
                await trace(event + ".complete", {"secret": SECRET})
        if state["mode"] == "error":
            raise httpx.ConnectError("offline failure", request=request)
        if state["mode"] == "cancel":
            state["entered"].set()
            await asyncio.Event().wait()
        if state["mode"] == "invalid_protocol":
            return httpx.Response(200, json=[])
        if state["mode"] == "http_error":
            return httpx.Response(429, json={"error": {"code": "rate_limited"}})
        return httpx.Response(200, headers={"set-cookie": "provider_session=do-not-forward; Path=/"}, json={
            "id": "offline-response", "choices": [{"index": 0,
                "message": {"role": "assistant", "content": '{"ok":true}'},
                "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105},
        })

    def factory(**kwargs):
        client = real_client(**kwargs, transport=httpx.MockTransport(handle), trust_env=False)
        clients.append(client)
        return client

    monkeypatch.setattr(transport.httpx, "AsyncClient", factory)
    return clients, requests, state


async def _call(*, api_key=SECRET, timeout=7, parse=json.loads):
    return await chat.call_openai_compatible_structured_skill(
        {"message": "保持请求原样"}, api_key=api_key, base_url="https://offline.invalid/v1",
        model="offline-model", provider_label="Offline", timeout_seconds=timeout,
        instructions="offline test", output_name="offline_test", parse_output=parse,
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                       "required": ["ok"], "additionalProperties": False},
        max_output_tokens=128, request_overrides={"temperature": 0},
    )


def test_default_off_preserves_body_headers_and_metadata(offline, monkeypatch):
    clients, requests, _state = offline

    async def run():
        async with transport.llm_http_scope():
            old = await _call()
            await _call()
        assert len(clients) == 2 and all(c.is_closed for c in clients)
        monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")
        async with transport.llm_http_scope():
            new = await _call()
        return old, new

    old, new = asyncio.run(run())
    assert requests[0].content == requests[1].content == requests[2].content
    assert requests[0].headers == requests[2].headers
    assert requests[0].extensions["timeout"] == requests[2].extensions["timeout"]
    assert old[0] == new[0] and "transport_timing" not in old[1]
    assert old[1] == {k: v for k, v in new[1].items() if k != "transport_timing"}
    assert "trace" not in requests[0].extensions


def test_nested_scope_reuses_only_same_owner_and_task(offline, monkeypatch):
    clients, requests, _state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")
    owner, other = object(), object()

    async def run():
        async with transport.llm_http_scope(owner):
            await _call(api_key="first", timeout=3)
            async with transport.llm_http_scope(owner):
                await _call(api_key="second", timeout=17)
            assert len(clients) == 1 and not clients[0].is_closed
            async with transport.llm_http_scope(other):
                await _call()
            assert clients[1].is_closed and not clients[0].is_closed
            await _call()
        assert all(c.is_closed for c in clients)

    asyncio.run(run())
    assert len(clients) == 2 and len(requests) == 4
    assert requests[0].headers["authorization"] == "Bearer first"
    assert requests[1].headers["authorization"] == "Bearer second"
    assert requests[0].extensions["timeout"]["read"] == 3
    assert requests[1].extensions["timeout"]["read"] == 17
    assert all("cookie" not in request.headers for request in requests)


def test_trace_records_only_observed_phase_timings(offline, monkeypatch):
    _clients, requests, state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")
    _result, meta = asyncio.run(_call())
    timing = meta["transport_timing"]
    assert set(timing["phase_ms"]) == {"connect", "tls", "send", "receive_headers", "body"}
    assert timing["observed_phase_events"]["send"] == 2
    assert all(v >= 0 for v in timing["phase_ms"].values())
    assert timing["trace_observed"] and not timing["scoped_client"]
    assert SECRET not in json.dumps(timing)
    assert "offline.invalid" not in json.dumps(timing)
    assert requests[0].extensions["gmagent_transport_timing"] == timing
    state["trace"] = False
    _result, meta = asyncio.run(_call())
    assert not meta["transport_timing"]["trace_observed"]
    assert meta["transport_timing"]["phase_ms"] == {}  # Missing is not zero network time.


@pytest.mark.parametrize("mode,error", [("error", httpx.ConnectError),
    ("http_error", chat.OpenAICompatibleAPIError), ("invalid_protocol", chat.ProviderProtocolError)])
def test_failures_preserve_timing_close_scope_and_do_not_retry(offline, monkeypatch, mode, error):
    clients, requests, state = offline
    state["mode"] = mode
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")

    async def run():
        async with transport.llm_http_scope():
            await _call()

    with pytest.raises(error) as caught:
        asyncio.run(run())
    assert len(requests) == len(clients) == 1 and clients[0].is_closed
    assert caught.value.response_meta["transport_timing"]["request_elapsed_ms"] >= 0
    assert SECRET not in json.dumps(caught.value.response_meta["transport_timing"])


def test_cancellation_closes_client_and_clears_context(offline, monkeypatch):
    clients, requests, state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")
    state["mode"] = "cancel"

    async def scoped():
        async with transport.llm_http_scope():
            await _call()

    async def run():
        state["entered"] = asyncio.Event()
        task = asyncio.create_task(scoped())
        await state["entered"].wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert clients[0].is_closed
        state["mode"] = "ok"
        await scoped()

    asyncio.run(run())
    assert len(clients) == len(requests) == 2 and all(c.is_closed for c in clients)


def test_parallel_children_do_not_inherit_another_ingest_client(offline, monkeypatch):
    clients, _requests, _state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")

    async def run():
        async with transport.llm_http_scope():
            results = await asyncio.gather(_call(), _call())
            assert all(not meta["transport_timing"]["scoped_client"] for _r, meta in results)
            assert not clients[0].is_closed

    asyncio.run(run())
    assert len(clients) == 3 and all(c.is_closed for c in clients)


def test_repeated_cancellation_during_cleanup_still_closes(offline, monkeypatch):
    clients, _requests, _state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")

    async def run():
        started, release = asyncio.Event(), asyncio.Event()

        async def operation():
            async with transport.llm_http_scope():
                close = clients[-1].aclose

                async def slow_close():
                    started.set()
                    await release.wait()
                    await close()

                clients[-1].aclose = slow_close
                await _call()

        task = asyncio.create_task(operation())
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not clients[0].is_closed and not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert clients[0].is_closed

    asyncio.run(run())


def test_separate_event_loops_and_decorated_nested_ingest(offline, monkeypatch):
    clients, _requests, _state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")

    class Engine:
        @transport.scoped_chat_connections
        async def single(self):
            return await _call()

        @transport.scoped_chat_connections
        async def batch(self):
            await self.single()
            await self.single()

    engine = Engine()
    asyncio.run(engine.batch())
    asyncio.run(engine.batch())
    assert len(clients) == 2 and all(c.is_closed for c in clients)
    for method in (GMAgentEngineV65.ingest_message, GMAgentEngineV65.ingest_message_batch):
        assert hasattr(method, "__wrapped__") and inspect.iscoroutinefunction(method)


def test_parser_failure_keeps_charged_usage_with_timing(offline, monkeypatch):
    clients, requests, _state = offline
    monkeypatch.setenv("GM_AGENT_CHAT_CONNECTION_REUSE", "1")

    def fail(_raw):
        raise ValueError("offline schema rejected")

    with pytest.raises(chat.StructuredOutputError) as caught:
        asyncio.run(_call(parse=fail))
    assert caught.value.response_meta["usage"]["total_tokens"] == 105
    assert "transport_timing" in caught.value.response_meta
    assert len(requests) == 1 and clients[0].is_closed
