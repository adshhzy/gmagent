"""Native message-loop, tool budgets and real persisted editing state contracts."""
import asyncio
import copy
import json
from dataclasses import replace

import httpx
import pytest

from reply_assistant.config import Settings
from reply_assistant.contracts import Audit, Message, Preflight, Proposal, SessionCreate, Snapshot
from reply_assistant.errors import ReplyError
from reply_assistant.model import ModelGateway
from reply_assistant.research import SearchGateway
from .test_reply_assistant import execute, principal, request, service_session, Model as SimpleModel
from .test_research import Search, SOURCE, CLAIM, configured
from .tool_fixture import tool_call, payload_from


def proposal(**extra):
    return Proposal(status="draft", text="如果测试通过，我们争取周五给到。", reply_to=["m1"], **extra).model_dump()


class Scripted:
    def __init__(self, turns, audits=None):
        self.turns, self.messages = list(turns), []
        self.audits, self.audit_inputs = list(audits or []), []

    async def turn(self, messages, tools):
        self.messages.append(copy.deepcopy(messages))
        step = self.turns.pop(0)
        return step(messages, tools) if callable(step) else step, {}

    async def complete(self, stage, payload):
        assert stage == "audit"
        self.audit_inputs.append(copy.deepcopy(payload))
        return self.audits.pop(0) if self.audits else Audit(passed=True), {}


def test_native_search_read_search_submit_consumes_actual_tool_results():
    async def scenario():
        page = {**SOURCE, "id": "page-doc", "content_kind": "page_excerpt"}
        final = proposal(web_evidence=[{"source_id": page["id"], "quote": page["content"], "claim": "如果测试通过"}])
        def fetch(messages, tools):
            observed = json.loads(messages[-1]["content"])["sources"][0]
            assert observed["id"] == SOURCE["id"]
            return tool_call("fetch_page", {"source_id": observed["id"]}, 2)
        def search_again(messages, tools):
            assert json.loads(messages[-1]["content"])["sources"][0]["content_kind"] == "page_excerpt"
            return tool_call("search_web", {"query": "RFC 9110 idempotency exceptions"}, 3)
        model = Scripted([tool_call("search_web", {"query": "HTTP retry"}, 1), fetch,
                          search_again, tool_call("submit_reply", final, 4)])
        service, sid = service_session(model)
        service.search = Search()
        async def fetch_page(source):
            assert source["id"] == SOURCE["id"]
            return page
        service.search.fetch_page = fetch_page
        result = await execute(service, sid, request(research=True))
        assert result["status"] == "completed"
        assert (result["model_calls"], result["tool_calls"], result["search_calls"], result["page_calls"]) == (5, 3, 2, 1)
        assert [m["role"] for m in model.messages[-1]] == ["system", "user", "assistant", "tool", "assistant", "tool", "assistant", "tool"]
        assert result["research"]["sources"][0]["id"] == "page-doc"
        assert "content" not in result["research"]["sources"][0]
    asyncio.run(scenario())


def test_multi_round_selected_variant_mode_switch_and_original_constraints():
    async def scenario():
        first = proposal(variants=[{"id": "friendly", "label": "自然版", "text": "测试过了的话，咱们争取周五给到。"}])
        second = proposal(editor_note="补充确认测试窗口的请求")
        model = Scripted([tool_call("submit_reply", first), tool_call("submit_reply", second), tool_call("submit_reply", proposal())])
        service, sid = service_session(model)
        r1 = await execute(service, sid, request().model_copy(update={"mode": "compose", "instruction": "对比风格"}))
        selected = await service.preflight(r1["run_id"], principal(), Preflight(composer_revision=1, variant_id="friendly"))
        assert selected["text"] == first["variants"][0]["text"]
        r2 = await execute(service, sid, request(1, "next", research=True, base_run_id=r1["run_id"], base_variant_id="friendly").model_copy(
            update={"draft": selected["text"], "instruction": "请对方确认测试窗口"}))
        assert r2["status"] == "completed" and r2["search_calls"] == 0
        payload = json.loads(model.messages[1][1]["content"])
        assert payload["selected_base"]["text"] == selected["text"]
        assert payload["original_anchor"]["instruction"] == "对比风格"
        assert payload["approved_history"][0]["run_id"] == r1["run_id"]
        r3 = await execute(service, sid, request(2, "short", base_run_id=r2["run_id"]).model_copy(update={"instruction": "缩短，保留前提"}))
        assert r3["status"] == "completed"
        state = service.store.session(sid, principal())["data"]
        assert len(state["history"]) == 3 and state["anchor"]["mode"] == "compose"
        with pytest.raises(ReplyError):
            await service.preflight(r3["run_id"], principal(), Preflight(composer_revision=1, variant_id="invented"))
    asyncio.run(scenario())


def test_reject_foreign_base_before_reservation():
    async def scenario():
        service, sid = service_session()
        first = await execute(service, sid, request())
        other = service.store.create(principal(), SessionCreate(group_id="g", composer_id="other"))["id"]
        with pytest.raises(ReplyError) as exc:
            await service.start(principal(), other, request(base_run_id=first["run_id"]))
        assert exc.value.code == "base_unavailable"
        assert service.store.session(other, principal())["revision"] == 0
    asyncio.run(scenario())


def test_all_variants_validate_and_audit_without_rewriting():
    async def scenario():
        bad = proposal(variants=[{"id": "formal", "label": "正式", "text": "保证周五交付"}])
        model = Scripted([tool_call("submit_reply", bad), tool_call("submit_reply", proposal())],
                         [Audit(passed=False, violations=["正式版提高承诺"]), Audit(passed=True)])
        service, sid = service_session(model)
        result = await execute(service, sid, request())
        assert result["status"] == "completed" and result["model_calls"] == 4
        assert model.audit_inputs[0]["candidate"] == bad
        assert "rejected_candidate" not in model.audit_inputs[1]
        error = json.loads(model.messages[1][-1]["content"])
        assert error["validation_errors"] == ["正式版提高承诺"]
        assert service.store.run(result["run_id"], principal())["data"]["attempts"][0] == bad
    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["model", "tools", "search"])
def test_budget_caps_attempted_calls_without_partial_success(kind):
    async def scenario():
        settings = replace(Settings(), max_model_calls=4, max_tool_calls=3 if kind == "search" else 1, max_search_calls=1)
        turn = {"role": "assistant", "content": "还需研究"} if kind == "model" else tool_call(
            "unknown" if kind == "tools" else "search_web", {"query": "HTTP"})
        model = Scripted([copy.deepcopy(turn) for _ in range(8)])
        service, sid = service_session(model, settings=settings)
        service.search = Search()
        result = await execute(service, sid, request(research=True))
        assert result["status"] == "failed" and result["error_code"] == "call_limit"
        assert result["model_calls"] == 3 and result["tool_calls"] <= settings.max_tool_calls and result["search_calls"] <= 1
        if kind == "search":
            assert json.loads(model.messages[-1][-1]["content"])["error"] == "tool_budget_exhausted"
        assert "proposal" not in result and not service.store.session(sid, principal())["data"]["history"]
    asyncio.run(scenario())


def test_tool_errors_are_returned_to_model_and_auditor_not_masked_as_success():
    async def scenario():
        model = Scripted([tool_call("search_web", {"query": "HTTP"}), tool_call("submit_reply", {"status": "needs_input", "question": "检索未配置，请提供可依据的公开资料。"})])
        service, sid = service_session(model)
        result = await execute(service, sid, request(research=True))
        assert result["status"] == "needs_input" and result["model_calls"] == 3
        assert json.loads(model.messages[1][-1]["content"])["error"] == "search_unconfigured"
        assert model.audit_inputs[0]["tool_errors"][0]["error"] == "search_unconfigured"
        assert result["research"]["action"] == "unavailable"
    asyncio.run(scenario())


def test_offline_permission_and_mixed_final_batch_execute_no_search():
    async def scenario():
        mixed = tool_call("submit_reply", proposal())
        mixed["tool_calls"] += tool_call("search_web", {"query": "HTTP"}, 2)["tool_calls"]
        model = Scripted([mixed, tool_call("search_web", {"query": "HTTP"}), tool_call("submit_reply", proposal())])
        service, sid = service_session(model)
        service.search = Search()
        result = await execute(service, sid, request())
        assert result["status"] == "completed" and not service.search.calls
        assert json.loads(model.messages[1][-1]["content"])["error"] == "tool_batch_invalid"
        assert json.loads(model.messages[2][-1]["content"])["error"] == "tool_unavailable"
    asyncio.run(scenario())


def test_cache_reuse_skips_planner_and_refresh_hides_old_sources():
    async def scenario():
        service, sid = configured()
        first = await execute(service, sid, request(research=True))
        second = await execute(service, sid, request(1, "reuse", research=True))
        third = await execute(service, sid, request(2, "fresh", research=True, refresh_research=True))
        assert [r["status"] for r in [first, second, third]] == ["completed"] * 3
        assert [r["model_calls"] for r in [first, second, third]] == [3, 2, 3]
        assert [r["search_calls"] for r in [first, second, third]] == [1, 0, 1]
        assert second["research"]["cache_hit"] and not third["research"]["cache_hit"]
    asyncio.run(scenario())


def test_time_budget_and_failed_model_count():
    async def scenario():
        model = SimpleModel()
        async def slow(*args):
            await asyncio.sleep(2)
        model.turn = slow
        service, sid = service_session(model, settings=Settings(run_timeout=1))
        result = await execute(service, sid, request())
        assert result["error_code"] == "run_timeout" and result["model_calls"] == 1
        assert not service.store.session(sid, principal())["data"]["history"]
    asyncio.run(scenario())


def test_context_revocation_during_tool_stops_before_submit():
    async def scenario():
        service, sid = service_session()
        def read(messages, tools):
            service.provider.denied = True
            return tool_call("read_group_context", {"message_ids": ["m2"]})
        service.model = Scripted([read])
        handle = await service.start(principal(), sid, request())
        await service.tasks[handle["run_id"]]
        row = service.store.run(handle["run_id"], principal())
        assert row["status"] == "failed" and row["data"]["error_code"] == "forbidden"
        assert not service.model.audit_inputs
    asyncio.run(scenario())


def test_cancel_during_search_discards_returned_results():
    async def scenario():
        model = Scripted([tool_call("search_web", {"query": "HTTP"})])
        service, sid = service_session(model)
        service.search = Search()
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(*args):
            started.set(); await release.wait(); return [SOURCE]
        service.search.search = slow
        handle = await service.start(principal(), sid, request(research=True))
        task = service.tasks[handle["run_id"]]
        await started.wait()
        service.store.cancel(handle["run_id"], principal()); release.set(); await task
        assert (await service.result(handle["run_id"], principal()))["status"] == "cancelled"
        assert not model.audit_inputs
        assert not service.research_cache.entries
    asyncio.run(scenario())


def test_gateway_uses_native_tools_and_preserves_call_ids(monkeypatch):
    captured = []
    response = tool_call("submit_reply", proposal(), 77)
    def handler(req):
        captured.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": response}], "usage": {"completion_tokens": 12}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    messages = [{"role": "user", "content": "test"}]
    result, usage = asyncio.run(ModelGateway(Settings(api_key="test")).turn(messages, [{"type": "function", "function": {"name": "submit_reply"}}]))
    assert result["tool_calls"][0]["id"] == "call_77"
    assert captured[0]["messages"] == messages and captured[0]["tool_choice"] == "auto"
    assert "response_format" not in captured[0] and usage["completion_tokens"] == 12


def test_bad_variant_citation_rejects_whole_submission_before_audit():
    async def scenario():
        bad = proposal(variants=[{"id": "formal", "label": "正式", "text": "保证交付", "evidence": [
            {"message_id": "m1", "revision": "1", "quote": "这不是原文"}]}])
        model = Scripted([tool_call("submit_reply", bad), tool_call("submit_reply", bad)])
        service, sid = service_session(model)
        result = await execute(service, sid, request())
        assert result["error_code"] == "validation_failed" and "proposal" not in result
        assert not model.audit_inputs
        assert service.store.run(result["run_id"], principal())["data"]["attempts"] == [bad, bad]
    asyncio.run(scenario())


def test_request_id_cannot_be_used_as_message_id():
    async def scenario():
        model = Scripted([tool_call("read_group_context", {"message_ids": ["r"]}),
                          tool_call("submit_reply", {"status": "needs_input", "question": "请补充相关原消息。"})])
        service, sid = service_session(model)
        result = await execute(service, sid, request())
        assert result["status"] == "needs_input"
        assert json.loads(model.messages[1][-1]["content"])["error"] == "message_id_unknown"
        assert service.provider.reads == 4  # Start, initial, completion, result; no invented-ID lookup.
    asyncio.run(scenario())


def test_failed_page_keeps_successful_search_evidence_for_auditor():
    async def scenario():
        final = proposal(web_evidence=[{"source_id": SOURCE["id"], "quote": SOURCE["content"], "claim": "如果测试通过"}])
        model = Scripted([tool_call("search_web", {"query": "HTTP"}), tool_call("fetch_page", {"source_id": SOURCE["id"]}),
                          tool_call("submit_reply", final)])
        service, sid = service_session(model)
        service.search = Search()
        async def unavailable(source):
            raise ReplyError("page_unavailable", "正文未取得")
        service.search.fetch_page = unavailable
        result = await execute(service, sid, request(research=True))
        assert result["status"] == "completed"
        audited = model.audit_inputs[0]
        assert audited["research"]["action"] == "search"
        assert audited["research"]["sources"][0]["id"] == SOURCE["id"]
        assert audited["tool_errors"][0]["error"] == "page_unavailable"
    asyncio.run(scenario())


def test_loaded_history_is_reauthorized_on_result_insert_and_next_round():
    class WindowedProvider:
        async def read(self, p, g, ids):
            messages = [Message(id="m1", revision="1", author="同事", text="能给个回复吗？", reply_to="older")]
            if "older" in ids:
                messages.append(Message(id="older", revision="1", author="用户", text="如果测试通过，我们争取周五给到。"))
            return Snapshot(group_id="g", scope="s", acl_version="1", cursor="1", messages=messages)
    async def scenario():
        candidate = proposal(evidence=[{"message_id": "older", "revision": "1", "quote": "如果测试通过"}])
        model = Scripted([tool_call("read_group_context", {"message_ids": ["older"]}),
                          tool_call("submit_reply", candidate), tool_call("submit_reply", candidate)])
        service, sid = service_session(model, WindowedProvider())
        first = await execute(service, sid, request())
        assert first["status"] == "completed"
        assert (await service.preflight(first["run_id"], principal(), Preflight(composer_revision=1)))["allowed"]
        second = await execute(service, sid, request(1, "next", base_run_id=first["run_id"]))
        assert second["status"] == "completed"
        assert "older" in {m["id"] for m in json.loads(model.messages[-1][1]["content"])["context"]["messages"]}
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["ok", "empty", "wrong_url", "private", "oversize"])
def test_page_extraction_is_bounded_and_only_registered_public_url(case):
    calls = []
    def handler(req):
        calls.append(json.loads(req.content))
        assert str(req.url) == "https://api.tavily.com/extract"
        if case == "oversize":
            return httpx.Response(200, content=b"x" * 1_000_001)
        return httpx.Response(200, json={"results": [] if case == "empty" else [{"url": "https://other.example.org" if case == "wrong_url" else SOURCE["url"], "raw_content": "正文" * 5000}]})
    gateway = SearchGateway(Settings(search_api_key="test"), transport=httpx.MockTransport(handler))
    source = {**SOURCE, "url": "http://127.0.0.1"} if case == "private" else SOURCE
    if case == "ok":
        page = asyncio.run(gateway.fetch_page(source))
        assert len(page["content"]) == 8000 and page["truncated"] and page["parent_id"] == SOURCE["id"]
        assert calls[0]["urls"] == [SOURCE["url"]]
    else:
        with pytest.raises(ReplyError):
            asyncio.run(gateway.fetch_page(source))
        if case == "private":
            assert not calls
