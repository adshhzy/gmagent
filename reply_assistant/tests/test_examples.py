"""Fixture integrity / real service control flow. These tests do not score LLM semantics."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from reply_assistant.api import create_app
from reply_assistant.config import Settings
from reply_assistant.contracts import Audit, Preflight, Principal, Proposal, RunRequest, SessionCreate, Snapshot
from reply_assistant.errors import ReplyError
from reply_assistant.examples import ExampleProvider, catalog
from reply_assistant.service import ReplyService


class ForbiddenFallback:
    async def read(self, *args):
        raise AssertionError("Synthetic cases must never touch the GM provider")


from reply_assistant.tests.tool_fixture import ProposalFixture, payload_from, tool_call


class EchoModel(ProposalFixture):
    def __init__(self):
        self.calls = []

    async def complete(self, stage, payload):
        self.calls.append((stage, payload))
        if stage == "audit":
            return Audit(passed=True), {}
        message = payload["context"]["messages"][0]
        return Proposal(status="draft", text=message["text"], reply_to=payload["task"]["target_ids"],
            evidence=[{"message_id": message["id"], "revision": message["revision"], "quote": message["text"]}]), {}


def setup(case_id):
    provider = ExampleProvider(ForbiddenFallback())
    p = Principal(tenant_id="test", user_id="browser:lin", actor_id="lin", groups=[])
    room = provider.load(p, case_id)
    p.groups = [room["group_id"]]
    return provider, p, room


@pytest.mark.parametrize("case", catalog(), ids=lambda c: c["id"])
def test_every_case_loads_without_gm_or_model(case):
    provider, p, room = setup(case["id"])
    snapshot = asyncio.run(provider.read(p, room["group_id"], case["target_ids"]))
    Snapshot.model_validate(snapshot.model_dump())
    assert set(case["target_ids"]) <= {m.id for m in snapshot.messages}
    assert case["steps"] and all(step["expect"] for step in case["steps"])
    RunRequest(request_id="check", base_revision=0, mode=case["mode"], draft=case["draft"],
               instruction=case["steps"][0]["instruction"], target_ids=case["target_ids"], composer_revision=0)
    snapshot.messages[0].text = "copy mutation"
    assert asyncio.run(provider.read(p, room["group_id"], [] )).messages[0].text != "copy mutation"


@pytest.mark.parametrize("case_id", ["source-edited", "source-recalled"])
def test_real_preflight_rejects_changed_case_source(case_id):
    async def scenario():
        provider, p, room = setup(case_id)
        model = EchoModel()
        service = ReplyService(Settings(), provider, model)
        sid = service.store.create(p, SessionCreate(group_id=room["group_id"], composer_id="test"))["id"]
        try:
            handle = await service.start(p, sid, RunRequest(request_id="first", base_revision=0,
                mode="compose", target_ids=["m1"], instruction=room["case"]["steps"][0]["instruction"], composer_revision=0))
            await service.tasks[handle["run_id"]]
            assert (await service.result(handle["run_id"], p))["status"] == "completed"
            provider.advance(p, room["group_id"], 0)
            assert (await service.result(handle["run_id"], p))["status"] == "invalidated"
            with pytest.raises(ReplyError, match="不可插入"):
                await service.preflight(handle["run_id"], p, Preflight(composer_revision=0))
            assert len(model.calls) == 2
            with pytest.raises(ReplyError):
                provider.advance(p, room["group_id"], 0)
            if case_id == "source-recalled":
                message = (await provider.read(p, room["group_id"], [])).messages[0]
                assert message.deleted and not message.text
        finally:
            await service.stop()
            service.store.close()
    asyncio.run(scenario())


def test_continuous_steps_use_actual_results_and_original_anchor():
    async def scenario():
        provider, p, room = setup("continuous")
        model = EchoModel()
        service = ReplyService(Settings(), provider, model)
        sid = service.store.create(p, SessionCreate(group_id=room["group_id"], composer_id="test"))["id"]
        draft = room["case"]["draft"]
        try:
            for index, step in enumerate(room["case"]["steps"]):
                if index:
                    provider.advance(p, room["group_id"], index - 1)
                handle = await service.start(p, sid, RunRequest(request_id=str(index), base_revision=index,
                    mode="polish", draft=draft, target_ids=["m1"], instruction=step["instruction"], composer_revision=0))
                await service.tasks[handle["run_id"]]
                result = await service.result(handle["run_id"], p)
                assert result["status"] == "completed"
                assert result["cache_hit"] == (index > 0)
                assert model.calls[index * 2][1]["task"]["draft"] == draft
                assert model.calls[index * 2][1]["original_anchor"]["draft"] == room["case"]["draft"]
                draft = result["proposal"]["text"]
        finally:
            await service.stop()
            service.store.close()
    asyncio.run(scenario())


def test_case_routes_auth_isolation_cleanup_and_production_disabled():
    app = create_app(Settings(), provider=ForbiddenFallback(), model=EchoModel(), simulator=True)
    with TestClient(app) as client:
        assert len(client.get("/v1/examples").json()["cases"]) == len(catalog())
        assert client.post("/v1/examples/conditional/load").status_code == 401
        client.post("/v1/bootstrap")
        headers = {"X-Reply-Actor": "lin"}
        first = client.post("/v1/examples/conditional/load", headers=headers).json()
        group = first["group_id"]
        headers["X-Reply-Group"] = group
        assert client.post("/v1/sessions", headers=headers, json={"group_id": group, "composer_id": "test"}).status_code == 201
        cookie = client.cookies.get("reply_assist_browser")
        client.cookies.clear()
        client.post("/v1/bootstrap")
        assert client.post("/v1/sessions", headers=headers, json={"group_id": group, "composer_id": "test"}).status_code == 403
        client.cookies.clear()
        client.cookies.set("reply_assist_browser", cookie)
        assert client.delete(f"/v1/example-rooms/{group}", headers=headers).status_code == 200
        assert client.post("/v1/sessions", headers=headers, json={"group_id": group, "composer_id": "test"}).status_code == 403
        assert app.state.reply_service.model.calls == []
    with TestClient(create_app(Settings(), provider=ForbiddenFallback(), model=EchoModel())) as production:
        assert production.get("/v1/examples").status_code == 404
