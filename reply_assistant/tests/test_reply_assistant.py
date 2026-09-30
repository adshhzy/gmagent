from __future__ import annotations

import asyncio
import copy
import json
import time
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from reply_assistant.api import create_app
from reply_assistant.config import Settings
from reply_assistant.context import ContextCache
from reply_assistant.contracts import Audit, Fact, Feedback, Message, Principal, Proposal, RunRequest, SessionCreate, Snapshot
from reply_assistant.errors import ReplyError
from reply_assistant.model import ModelGateway
from reply_assistant.service import ReplyService
from reply_assistant.simulator import SimulatorContextProvider
from reply_assistant.store import Store


def principal(user="u", groups=None):
    return Principal(tenant_id="t", user_id=user, groups=groups or ["g"])


def snapshot():
    return Snapshot(group_id="g", scope="scope", acl_version="1", cursor="1", messages=[
        Message(id="m1", revision="1", author="甲", text="如果测试通过，我们争取周五给到。"),
        Message(id="m2", revision="1", author="乙", text="请确认进度", reply_to="m1")])


class Provider:
    def __init__(self):
        self.value, self.reads, self.denied = snapshot(), 0, False

    async def read(self, principal, group, target_ids):
        self.reads += 1
        if self.denied:
            raise ReplyError("forbidden", "access revoked", 403)
        return self.value.model_copy(deep=True)


from reply_assistant.tests.tool_fixture import ProposalFixture, payload_from, tool_call


class Model(ProposalFixture):
    def __init__(self, proposals=None, audits=None):
        self.proposals = list(proposals or [])
        self.audits = list(audits or [])
        self.calls = []

    async def complete(self, stage, payload):
        self.calls.append((stage, copy.deepcopy(payload)))
        if stage == "audit":
            return self.audits.pop(0) if self.audits else Audit(passed=True), {"prompt_tokens": 10}
        return self.proposals.pop(0) if self.proposals else Proposal(status="draft", text="我们争取周五给到，前提是测试通过。", reply_to=["m1"],
            evidence=[{"message_id": "m1", "revision": "1", "quote": "如果测试通过"}]), {"prompt_tokens": 10}


def request(revision=0, request_id="r", **kwargs):
    return RunRequest(request_id=request_id, base_revision=revision, mode="polish",
                      draft="如果测试通过，我们争取周五给到。", instruction="自然一点",
                      target_ids=["m1"], composer_revision=1, **kwargs)


async def execute(service, sid, req, p=None):
    p = p or principal()
    run = await service.start(p, sid, req)
    task = service.tasks.get(run["run_id"])
    if task:
        await task
    return await service.result(run["run_id"], p)


def service_session(model=None, provider=None, settings=None):
    service = ReplyService(settings or Settings(), provider or Provider(), model or Model())
    session = service.store.create(principal(), SessionCreate(group_id="g", composer_id="c"))
    return service, session["id"]


def test_continuous_edits_keep_anchor_and_reuse_context_without_model_on_messages():
    async def scenario():
        service, sid = service_session()
        first = await execute(service, sid, request())
        assert first["status"] == "completed" and first["model_calls"] == 2
        second_request = request(1, "r2").model_copy(update={"instruction": "更客气", "draft": first["proposal"]["text"]})
        second = await execute(service, sid, second_request)
        assert second["cache_hit"] is True
        assert service.model.calls[2][1]["original_anchor"]["draft"] == request().draft
        assert service.model.calls[2][1]["user_edits"][0]["instruction"] == "自然一点"
        assert second["revision"] == 2
        service.provider.value.messages.append(Message(id="m3", revision="1", author="乙", text="测试没过"))
        service.provider.value.cursor = "2"
        changed = await service.result(second["run_id"], principal())
        assert changed["freshness"] == "stale"
        assert len(service.model.calls) == 4  # Reading changes never invokes the model.
    asyncio.run(scenario())


def test_failed_semantics_regenerate_whole_proposal_and_record_original():
    async def scenario():
        bad = Proposal(status="draft", text="保证周五交付", reply_to=["m1"])
        model = Model([bad], [Audit(passed=False, violations=["提高承诺"]), Audit(passed=True)])
        service, sid = service_session(model)
        result = await execute(service, sid, request())
        assert result["proposal"]["text"] != bad.text
        assert result["model_calls"] == 4
        raw = service.store.run(result["run_id"], principal())["data"]
        assert raw["attempts"][0]["text"] == bad.text
        assert model.calls[2][1]["validation_errors"] == ["提高承诺"]
        assert model.calls[2][1]["rejected_candidate"]["text"] == bad.text
        assert "rejected_candidate" not in model.calls[3][1]
        assert "validation_errors" not in model.calls[3][1]
        assert model.calls[3][1]["candidate"]["text"] == result["proposal"]["text"]
    asyncio.run(scenario())


def test_repeated_invalid_evidence_is_failure_not_successful_partial_reply():
    async def scenario():
        bad = Proposal(status="draft", text="回复", reply_to=["unknown"])
        service, sid = service_session(Model([bad, bad]))
        result = await execute(service, sid, request())
        assert result["status"] == "failed"
        assert "proposal" not in result
        assert service.store.session(sid, principal())["data"]["anchor"]["draft"] == request().draft
    asyncio.run(scenario())


def test_retracted_input_invalidates_even_if_not_declared_in_evidence():
    async def scenario():
        service, sid = service_session()
        result = await execute(service, sid, request())
        service.provider.value.messages[1].deleted = True
        result = await service.result(result["run_id"], principal())
        assert result["status"] == "invalidated" and "proposal" not in result
    asyncio.run(scenario())


def test_source_edit_during_generation_rejects_result():
    async def scenario():
        provider = Provider()
        class EditingModel(Model):
            async def complete(self, stage, payload):
                result = await super().complete(stage, payload)
                if stage == "audit":
                    provider.value.messages[0].text = "无法周五给到"
                return result
        service, sid = service_session(EditingModel(), provider)
        result = await execute(service, sid, request())
        assert result["status"] == "failed" and result["error_code"] == "source_changed"
    asyncio.run(scenario())


def test_access_revocation_prevents_reading_result():
    async def scenario():
        service, sid = service_session()
        result = await execute(service, sid, request())
        service.provider.denied = True
        with pytest.raises(ReplyError) as error:
            await service.result(result["run_id"], principal())
        assert error.value.status == 403
    asyncio.run(scenario())


def test_idempotency_and_new_generation_have_distinct_meanings():
    async def scenario():
        service, sid = service_session()
        first = await execute(service, sid, request())
        duplicate = await execute(service, sid, request())
        assert first["run_id"] == duplicate["run_id"] and len(service.model.calls) == 2
        with pytest.raises(ReplyError):
            await service.start(principal(), sid, request().model_copy(update={"instruction": "different"}))
        regenerated = await execute(service, sid, request(1, "new"))
        assert regenerated["run_id"] != first["run_id"] and len(service.model.calls) == 4
    asyncio.run(scenario())


def test_parallel_old_result_cannot_overwrite_new_revision():
    async def scenario():
        gate = asyncio.Event()
        class SlowModel(Model):
            async def complete(self, stage, payload):
                if stage == "generate" and payload["task"]["request_id"] == "slow":
                    await gate.wait()
                return await super().complete(stage, payload)
        service, sid = service_session(SlowModel())
        first = await service.start(principal(), sid, request(request_id="slow"))
        await asyncio.sleep(0)
        second = await execute(service, sid, request(1, "fast"))
        gate.set()
        await asyncio.gather(*list(service.tasks.values()))
        assert second["status"] == "completed"
        old = await service.result(first["run_id"], principal())
        assert old["status"] == "superseded" and "proposal" not in old
        assert len(service.store.session(sid, principal())["data"]["history"]) == 1
    asyncio.run(scenario())


def test_private_owner_tenant_and_composer_revisions():
    service, sid = service_session()
    with pytest.raises(ReplyError):
        service.store.session(sid, principal("other"))
    with pytest.raises(ReplyError):
        service.store.session(sid, principal().model_copy(update={"tenant_id": "other"}))
    first, _, _ = service.store.reserve(sid, principal(), request())
    with pytest.raises(ReplyError):
        service.store.reserve(sid, principal(), request(0, "stale"))
    assert first["revision"] == 1


def test_preflight_preserves_new_composer_text():
    from reply_assistant.contracts import Preflight
    async def scenario():
        service, sid = service_session()
        result = await execute(service, sid, request())
        with pytest.raises(ReplyError) as error:
            await service.preflight(result["run_id"], principal(), Preflight(composer_revision=2))
        assert error.value.code == "composer_changed"
        assert (await service.preflight(result["run_id"], principal(), Preflight(composer_revision=1)))["allowed"]
    asyncio.run(scenario())


def test_needs_input_is_not_an_insertable_draft():
    async def scenario():
        model = Model([Proposal(status="needs_input", question="你希望承诺周五吗？")])
        service, sid = service_session(model)
        result = await execute(service, sid, request())
        assert result["status"] == "needs_input"
        assert not result["proposal"]["text"]
    asyncio.run(scenario())


def test_context_budget_preserves_targets_and_facts_or_rejects():
    cache = ContextCache(200)
    with pytest.raises(ReplyError) as error:
        cache.prepare(principal(), snapshot(), ["m1", "m2"])
    assert error.value.code == "context_too_large"
    cache = ContextCache(3000)
    _, _, first = cache.prepare(principal(), snapshot(), ["m1"])
    _, _, second = cache.prepare(principal(), snapshot(), ["m1"])
    _, _, other_user = cache.prepare(principal("other"), snapshot(), ["m1"])
    assert (first, second, other_user) == (False, True, False)


def test_session_expiry_and_sqlite_restart(tmp_path):
    now = [100.0]
    settings = Settings(database=str(tmp_path / "reply.sqlite3"), session_ttl=10)
    store = Store(settings, clock=lambda: now[0])
    sid = store.create(principal(), SessionCreate(group_id="g", composer_id="c"))["id"]
    run, _, _ = store.reserve(sid, principal(), request())
    store.close()
    store = Store(settings, clock=lambda: now[0])
    assert store.run(run["id"], principal())["status"] == "failed"
    now[0] = 111
    with pytest.raises(ReplyError):
        store.session(sid, principal())
    store.close()


def test_api_auth_assets_async_run_and_result():
    settings = Settings(auth_tokens=json.dumps({"test-token": principal().model_dump()}))
    model = Model()
    app = create_app(settings, provider=Provider(), model=model)
    with TestClient(app) as client:
        assert client.get("/assets/widget.js").status_code == 200
        assert client.post("/v1/sessions", json={"group_id": "g", "composer_id": "c"}).status_code == 401
        client.headers["Authorization"] = "Bearer test-token"
        session = client.post("/v1/sessions", json={"group_id": "g", "composer_id": "c"}).json()
        run = client.post(f"/v1/sessions/{session['session_id']}/runs", json=request().model_dump())
        assert run.status_code == 202
        for _ in range(50):
            response = client.get(f"/v1/runs/{run.json()['run_id']}")
            if response.json()["status"] == "completed":
                break
            time.sleep(.01)
        assert response.json()["status"] == "completed"
        assert response.headers["cache-control"] == "no-store"
        assert "attempts" not in response.json()


def test_simulator_signed_browser_identity_and_cross_origin_rejection():
    class Core:
        async def state_consistent(self, group):
            return {"groupMembers": [{"id": "alice"}], "messages": [], "tasks": []}
    app = create_app(Settings(), provider=SimulatorContextProvider(Core()), model=Model(), simulator=True)
    with TestClient(app) as client:
        assert client.post("/v1/bootstrap", headers={"Origin": "https://evil.invalid"}).status_code == 403
        assert client.post("/v1/bootstrap").status_code == 200
        client.headers.update({"X-Reply-Actor": "alice", "X-Reply-Group": "g"})
        session = client.post("/v1/sessions", json={"group_id": "g", "composer_id": "c"})
        assert session.status_code == 201
        client.cookies.clear()
        assert client.get(f"/v1/sessions/{session.json()['session_id']}").status_code == 401


def test_simulator_narrow_projection_excludes_logs_and_revoked_evidence():
    class Core:
        async def state_consistent(self, group):
            return {"groupMembers": [{"id": "u"}], "llmCalls": [{"secret": "never expose"}],
                "messages": [{"id": "m1", "author": "u", "text": "原话", "metadata": {"deleted": True}}],
                "tasks": [{"id": "t1", "business_state": {"commit": {"command_id": "c"},
                    "summary": {"value": "secret fact", "evidence_message_ids": ["m1"]}}}]}
    async def scenario():
        value = await SimulatorContextProvider(Core()).read(principal().model_copy(update={"actor_id": "u"}), "g", [])
        assert value.messages[0].deleted and value.messages[0].text == ""
        assert not value.facts
        assert "never expose" not in value.model_dump_json()
    asyncio.run(scenario())


def test_model_missing_credential_is_explicit_and_no_mock_output():
    async def scenario():
        with pytest.raises(ReplyError) as error:
            await ModelGateway(Settings()).complete("generate", {"task": {"mode": "polish"}})
        assert error.value.code == "model_unconfigured"
    asyncio.run(scenario())
