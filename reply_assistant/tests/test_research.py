import asyncio
import copy
import json
import time

import httpx
import pytest

from reply_assistant.config import Settings
from reply_assistant.contracts import Audit, Preflight, Proposal, SearchPlan
from reply_assistant.errors import ReplyError
from reply_assistant.research import ResearchCache, SearchGateway, public_url
from reply_assistant.tests.test_reply_assistant import Provider, execute, principal, request, service_session


SOURCE = {"id": "web-doc", "url": "https://www.rfc-editor.org/rfc/rfc9110.html", "title": "HTTP Semantics",
          "content": "A client SHOULD NOT automatically retry a request with a non-idempotent method.",
          "published_at": "2022-06", "retrieved_at": "2026-09-16T00:00:00+00:00", "content_kind": "search_excerpt", "provider": "fixture"}
CLAIM = "不应自动重试非幂等请求。"


class Search:
    def __init__(self, sources=None):
        self.calls = []
        self.sources = [SOURCE] if sources is None else sources

    def ensure_ready(self):
        pass

    async def search(self, query, freshness):
        self.calls.append((query, freshness))
        return copy.deepcopy(self.sources)


from reply_assistant.tests.tool_fixture import ProposalFixture, payload_from, tool_call


class Model(ProposalFixture):
    def __init__(self, bad_quote=False):
        self.calls, self.bad_quote = [], bad_quote

    async def turn(self, messages, tools):
        payload = payload_from(messages)
        if payload["task"]["research"] and not payload["research"]["sources"]:
            self.calls.append(("agent", copy.deepcopy(payload)))
            return tool_call("search_web", {"query": "HTTP non-idempotent retry RFC 9110"}, len(messages)), {}
        return await super().turn(messages, tools)

    async def complete(self, stage, payload):
        self.calls.append((stage, copy.deepcopy(payload)))
        if stage == "audit":
            return Audit(passed=True), {}
        return Proposal(status="draft", text=CLAIM, reply_to=["m1"], web_evidence=[{
            "source_id": SOURCE["id"], "quote": "not in source" if self.bad_quote else SOURCE["content"], "claim": CLAIM
        }] if payload["research"]["sources"] else []), {}


def configured(model=None, sources=None):
    service, sid = service_session(model=model or Model())
    service.search = Search(sources)
    return service, sid






def test_cache_isolated_by_group_user_scope_and_context_and_expires():
    now = [100]
    cache = ResearchCache(ttl=900, clock=lambda: now[0])
    p = principal()
    key = cache.key(p, "g", "snapshot-1")
    cache.put(key, ["HTTP"], "day", [SOURCE])
    assert cache.get(key)
    for other in [cache.key(principal("other"), "g", "snapshot-1"), cache.key(p, "other-group", "snapshot-1"),
                  cache.key(p, "g", "snapshot-2"), cache.key(p.model_copy(update={"scope_version": "2"}), "g", "snapshot-1")]:
        assert cache.get(other) is None
    now[0] = 161
    assert cache.get(key) is None




def test_bad_citation_is_rejected_without_backend_rewriting():
    async def scenario():
        service, sid = configured(Model(bad_quote=True))
        result = await execute(service, sid, request(research=True))
        assert result["status"] == "failed" and result["error_code"] == "validation_failed"
        assert "proposal" not in result
        stored = service.store.run(result["run_id"], principal())["data"]
        assert all(p["web_evidence"][0]["quote"] == "not in source" for p in stored["attempts"])
    asyncio.run(scenario())






def test_expired_web_sources_cannot_insert():
    async def scenario():
        service, sid = configured()
        result = await execute(service, sid, request(research=True))
        row = service.store.run(result["run_id"], principal())
        row["data"]["research"]["expires_at"] = time.time() - 1
        service.store.update(result["run_id"], row["status"], row["data"])
        with pytest.raises(ReplyError) as exc:
            await service.preflight(result["run_id"], principal(), Preflight(composer_revision=1))
        assert exc.value.code == "research_expired"
    asyncio.run(scenario())




@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://127.0.0.1/a", "http://169.254.169.254/a", "https://x.local/a", "https://user:pw@example.com/a", "https://example.com\\@evil.com/", "https://2130706433/a"])
def test_unsafe_source_links_rejected(url):
    assert not public_url(url)


@pytest.mark.parametrize("provider", ["tavily", "bocha"])
def test_provider_request_and_source_projection(provider):
    captured = []
    async def handler(req):
        captured.append(json.loads(req.content))
        assert req.headers["authorization"] == "Bearer test-key"
        item = {"url": SOURCE["url"], "title": "HTTP", "name": "HTTP", "content": SOURCE["content"], "summary": SOURCE["content"]}
        return httpx.Response(200, json={"results": [item]} if provider == "tavily" else {"code": 200, "data": {"webPages": {"value": [item]}}})
    gateway = SearchGateway(Settings(search_provider=provider, search_api_key="test-key"), transport=httpx.MockTransport(handler))
    sources = asyncio.run(gateway.search("HTTP retry", "week"))
    assert sources[0]["content"] == SOURCE["content"] and sources[0]["published_at"] == ""
    assert captured[0]["query"] == "HTTP retry"
    assert not {"messages", "draft", "context", "user_id"} & captured[0].keys()
    assert captured[0].get("time_range", captured[0].get("freshness")) in {"week", "oneWeek"}


def test_provider_error_never_leaks_response_body():
    def handler(req):
        return httpx.Response(401, json={"error": "sensitive-provider-response"})
    gateway = SearchGateway(Settings(search_api_key="test-key"), transport=httpx.MockTransport(handler))
    with pytest.raises(ReplyError) as exc:
        asyncio.run(gateway.search("HTTP", "any"))
    assert "sensitive-provider-response" not in str(exc.value)


def test_private_query_rejected_before_network():
    from reply_assistant.research import check_query
    for text in ["林悦的采购计划", "someone@example.com", "电话13812345678", "http://internal.local/private"]:
        with pytest.raises(ReplyError):
            check_query(text, {"messages": [{"author": "林悦"}]})


@pytest.mark.parametrize("status", ["planning", "searching"])
def test_restart_marks_interrupted_research_failed(tmp_path, status):
    from reply_assistant.store import Store
    from reply_assistant.contracts import SessionCreate
    settings = Settings(database=str(tmp_path / "research.sqlite3"))
    store = Store(settings)
    sid = store.create(principal(), SessionCreate(group_id="g", composer_id="test"))["id"]
    run, _, _ = store.reserve(sid, principal(), request(research=True))
    store.update(run["id"], status, run["data"])
    store.close()
    restored = Store(settings)
    try:
        assert restored.run(run["id"], principal())["status"] == "failed"
    finally:
        restored.close()




@pytest.mark.parametrize("failure", ["timeout", "oversize"])
def test_search_timeout_and_response_budget(failure):
    def handler(req):
        if failure == "timeout":
            raise httpx.ReadTimeout("private diagnostic")
        return httpx.Response(200, content=b"x" * 1_000_001)
    gateway = SearchGateway(Settings(search_api_key="test"), transport=httpx.MockTransport(handler))
    with pytest.raises(ReplyError) as exc:
        asyncio.run(gateway.search("HTTP", "any"))
    assert exc.value.code == {"timeout": "search_timeout", "oversize": "search_response_large"}[failure]
    assert "private diagnostic" not in str(exc.value)
