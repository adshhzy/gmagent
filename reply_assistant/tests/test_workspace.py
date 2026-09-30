"""Private editing workspace lifecycle; synthetic models, no external services."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from reply_assistant.api import create_app
from reply_assistant.config import Settings
from reply_assistant.contracts import Proposal
from reply_assistant.errors import ReplyError
from reply_assistant.tests.test_reply_assistant import Model, Provider, principal, request


class ControlledModel(Model):
    def __init__(self, proposals=None):
        super().__init__(proposals)
        self.delay = 0
        self.fail = False

    async def complete(self, stage, payload):
        if stage != "audit":
            await asyncio.sleep(self.delay)
            if self.fail:
                raise ReplyError("model_timeout", "合成模型超时", 504)
        return await super().complete(stage, payload)


def app_for(*, model=None, provider=None, database=":memory:"):
    tokens = {"owner": principal().model_dump(), "other": principal("other").model_dump(),
              "other-tenant": principal().model_copy(update={"tenant_id": "other"}).model_dump(),
              "revoked": principal().model_copy(update={"groups": []}).model_dump()}
    return create_app(Settings(database=database, auth_tokens=json.dumps(tokens)),
                      provider=provider or Provider(), model=model or ControlledModel())


def create(client):
    client.headers["Authorization"] = "Bearer owner"
    response = client.post("/v1/sessions", json={"group_id": "g", "composer_id": "workspace-test"})
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def restore(client, sid):
    response = client.get(f"/v1/sessions/{sid}")
    assert response.status_code == 200, response.text
    return response.json()


def save(client, sid, **updates):
    state = restore(client, sid)
    fields = ("editor_text", "instruction", "mode", "research", "target_ids", "requirements")
    body = {key: state["workspace"][key] for key in fields}
    body.update(updates, workspace_revision=state["workspace_revision"])
    response = client.put(f"/v1/sessions/{sid}/workspace", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def start(client, sid, **updates):
    state = restore(client, sid)
    body = request(state["revision"], f"run-{state['revision']}").model_dump()
    body.update(updates)
    response = client.post(f"/v1/sessions/{sid}/runs", json=body)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def terminal(client, rid, timeout=4):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        response = client.get(f"/v1/runs/{rid}/progress")
        assert response.status_code == 200, response.text
        if response.json()["status"] not in {"queued", "fetching", "planning", "searching", "generating", "validating"}:
            result = client.get(f"/v1/runs/{rid}")
            assert result.status_code == 200, result.text
            return result.json()
        time.sleep(.01)
    raise AssertionError("Synthetic run did not finish")


def select(client, sid, rid, *, variant=None, composer_revision=1):
    state = restore(client, sid)
    response = client.post(f"/v1/sessions/{sid}/selection", json={
        "workspace_revision": state["workspace_revision"], "run_id": rid,
        "variant_id": variant, "composer_revision": composer_revision})
    assert response.status_code == 200, response.text
    return response.json()


def preflight(client, rid, selection, *, variant=None, composer_revision=1):
    return client.post(f"/v1/runs/{rid}/preflight", json={"composer_revision": composer_revision,
        "variant_id": variant, "binding_token": selection["binding_token"]})


def test_progress_is_private_metadata_and_never_reads_group_context():
    provider, model = Provider(), ControlledModel()
    model.delay = 30
    app = app_for(provider=provider, model=model)
    with TestClient(app) as client:
        sid = create(client)
        rid = start(client, sid)
        for _ in range(100):
            progress = client.get(f"/v1/runs/{rid}/progress").json()
            if progress["status"] == "generating":
                break
            time.sleep(.01)
        assert progress["status"] == "generating"
        before = provider.reads
        for _ in range(30):
            response = client.get(f"/v1/runs/{rid}/progress")
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert not ({"proposal", "workspace", "request", "research", "tool_trace"} & response.json().keys())
            assert "测试通过" not in response.text
        assert provider.reads == before
        client.headers["Authorization"] = "Bearer other"
        assert client.get(f"/v1/runs/{rid}/progress").status_code == 404
        client.headers["Authorization"] = "Bearer revoked"
        assert client.get(f"/v1/runs/{rid}/progress").status_code == 403
        assert provider.reads == before
        client.headers["Authorization"] = "Bearer owner"
        assert client.post(f"/v1/runs/{rid}/cancel").status_code == 200


@pytest.mark.parametrize("finish_kind", ["cancel", "failure"])
def test_cancel_or_failure_keeps_previous_version_and_unfinished_instruction(finish_kind):
    model = ControlledModel()
    with TestClient(app_for(model=model)) as client:
        sid = create(client)
        rid = start(client, sid)
        first = terminal(client, rid)
        save(client, sid, editor_text="用户仍在编辑的原稿", instruction="补充测试窗口，但不要增加承诺。",
             requirements=["保留测试通过的前提。"])
        model.delay = 30 if finish_kind == "cancel" else 0
        model.fail = finish_kind == "failure"
        second = start(client, sid, draft=first["proposal"]["text"],
                       instruction="补充测试窗口，但不要增加承诺。", requirements=["保留测试通过的前提。"],
                       base_run_id=rid)
        if finish_kind == "cancel":
            assert client.post(f"/v1/runs/{second}/cancel").status_code == 200
        ended = terminal(client, second)
        assert ended["status"] == ("cancelled" if finish_kind == "cancel" else "failed")
        state = restore(client, sid)
        assert state["revision"] == 2 and not state["closed"]
        assert state["workspace"]["instruction"] == "补充测试窗口，但不要增加承诺。"
        assert state["workspace"]["requirements"] == ["保留测试通过的前提。"]
        assert next(v for v in state["versions"] if v["run_id"] == rid)["proposal"] == first["proposal"]
        assert state["active_run"] is None
        chosen = select(client, sid, rid, composer_revision=77)
        checked = preflight(client, rid, chosen, composer_revision=77)
        assert checked.status_code == 200, checked.text
        assert checked.json()["text"] == first["proposal"]["text"]


def test_workspace_cas_and_explicit_requirements_reach_real_generation_payload():
    model = ControlledModel()
    with TestClient(app_for(model=model)) as client:
        sid = create(client)
        original = restore(client, sid)
        assert original["workspace_revision"] == 0 and original["versions"] == []
        state = save(client, sid, editor_text="不要提高承诺", instruction="自然一些", mode="polish",
                     target_ids=["m1"], requirements=["保留测试前提。", "请对方确认测试窗口。"])
        assert state["workspace_revision"] > original["workspace_revision"]
        stale = client.put(f"/v1/sessions/{sid}/workspace", json={"workspace_revision": 0,
            "editor_text": "覆盖", "instruction": "", "mode": "compose", "research": False,
            "target_ids": [], "requirements": []})
        assert stale.status_code == 409
        assert model.calls == []  # Saving/recovering requirements is not a model action.
        rid = start(client, sid, requirements=state["workspace"]["requirements"])
        assert terminal(client, rid)["status"] == "completed"
        generate = next(payload for stage, payload in model.calls if stage == "generate")
        assert generate["current_requirements"] == state["workspace"]["requirements"]
        save(client, sid, requirements=[])
        second = start(client, sid, requirements=[])
        assert terminal(client, second)["status"] == "completed"
        assert [payload for stage, payload in model.calls if stage == "generate"][-1]["current_requirements"] == []


def test_history_choice_keeps_original_anchor_and_explicit_current_requirements():
    proposals = [Proposal(status="draft", text=text, reply_to=["m1"])
                 for text in ["第一版：如果测试通过，争取周五给到。", "第二版：请确认测试窗口。", "第三版：保留条件并确认窗口。"]]
    model = ControlledModel(proposals)
    with TestClient(app_for(model=model)) as client:
        sid = create(client)
        first = terminal(client, start(client, sid))
        second = terminal(client, start(client, sid, draft=first["proposal"]["text"], base_run_id=first["run_id"],
            requirements=["请对方确认测试窗口。"], instruction="补充测试窗口"))
        chosen = select(client, sid, first["run_id"])
        third = terminal(client, start(client, sid, draft=chosen["result"]["proposal"]["text"],
            base_run_id=first["run_id"], requirements=["请对方确认测试窗口。"], instruction="从第一版继续，更简短"))
        assert third["status"] == "completed"
        payload = [payload for stage, payload in model.calls if stage == "generate"][-1]
        assert payload["selected_base"]["text"] == first["proposal"]["text"]
        assert payload["selected_base"]["text"] != second["proposal"]["text"]
        assert payload["original_anchor"]["draft"] == request().draft
        assert payload["current_requirements"] == ["请对方确认测试窗口。"]
        assert len(restore(client, sid)["versions"]) == 3


@pytest.mark.parametrize("mutation", ["save", "select", "run"])
def test_historical_selection_binding_expires_after_workspace_mutation(mutation):
    with TestClient(app_for()) as client:
        sid = create(client)
        first = terminal(client, start(client, sid))
        choice = select(client, sid, first["run_id"], composer_revision=15)
        if mutation == "save":
            save(client, sid, instruction="改变要求")
        elif mutation == "select":
            select(client, sid, first["run_id"], composer_revision=15)
        else:
            terminal(client, start(client, sid))
        assert preflight(client, first["run_id"], choice, composer_revision=15).status_code == 409
        fresh = select(client, sid, first["run_id"], composer_revision=15)
        assert preflight(client, first["run_id"], fresh, composer_revision=16).status_code == 409
        fresh = select(client, sid, first["run_id"], composer_revision=15)
        assert preflight(client, first["run_id"], fresh, composer_revision=15).status_code == 200
        assert preflight(client, first["run_id"], fresh, composer_revision=15).status_code == 409


def test_restore_ownership_and_changed_sources_cannot_expose_previous_draft():
    provider = Provider()
    with TestClient(app_for(provider=provider)) as client:
        sid = create(client)
        first = terminal(client, start(client, sid))
        for token, status in [("other", 404), ("other-tenant", 404), ("revoked", 403)]:
            client.headers["Authorization"] = f"Bearer {token}"
            response = client.get(f"/v1/sessions/{sid}")
            assert response.status_code == status
            assert first["proposal"]["text"] not in response.text
        client.headers["Authorization"] = "Bearer owner"
        provider.value.messages[0].deleted = True
        state = restore(client, sid)
        old = next(v for v in state["versions"] if v["run_id"] == first["run_id"])
        assert old["status"] == "invalidated" and "proposal" not in old
        response = client.post(f"/v1/sessions/{sid}/selection", json={
            "workspace_revision": state["workspace_revision"], "run_id": first["run_id"],
            "variant_id": None, "composer_revision": 1})
        assert response.status_code == 409
        provider.denied = True
        assert client.get(f"/v1/sessions/{sid}").status_code == 403


def test_workspace_versions_and_selection_survive_database_reopen(tmp_path):
    database = str(tmp_path / "private-workspace.sqlite3")
    candidate = Proposal(status="draft", text="原版：如果测试通过，争取周五给到。", reply_to=["m1"], variants=[
        {"id": "friendly", "label": "自然版", "text": "测试过了的话，咱们争取周五给到。"}])
    with TestClient(app_for(database=database, model=ControlledModel([candidate]))) as client:
        sid = create(client)
        first = terminal(client, start(client, sid))
        save(client, sid, editor_text="尚未发送的私人草稿", instruction="保留原意，改短", requirements=["保留测试前提。"])
        select(client, sid, first["run_id"], variant="friendly")
    model = ControlledModel()
    with TestClient(app_for(database=database, model=model)) as client:
        client.headers["Authorization"] = "Bearer owner"
        state = restore(client, sid)
        assert state["workspace"]["editor_text"] == "尚未发送的私人草稿"
        assert state["workspace"]["instruction"] == "保留原意，改短"
        assert state["workspace"]["requirements"] == ["保留测试前提。"]
        assert state["workspace"]["selected_run_id"] == first["run_id"]
        assert state["workspace"]["selected_variant_id"] == "friendly"
        assert state["versions"][0]["proposal"]["variants"][0]["text"] == candidate.variants[0].text
        assert model.calls == []


def test_restore_remains_consistent_when_generation_finishes_during_authorization():
    from reply_assistant.contracts import SessionCreate
    from reply_assistant.service import ReplyService

    async def scenario():
        model_entered, model_release = asyncio.Event(), asyncio.Event()
        restore_entered, restore_release = asyncio.Event(), asyncio.Event()

        class WaitingModel(Model):
            async def complete(self, stage, payload):
                if stage == "generate" and payload["task"]["request_id"] == "second":
                    model_entered.set()
                    await model_release.wait()
                return await super().complete(stage, payload)

        class WaitingProvider(Provider):
            block_next = False

            async def read(self, *args):
                if self.block_next:
                    self.block_next = False
                    restore_entered.set()
                    await restore_release.wait()
                return await super().read(*args)

        provider = WaitingProvider()
        service = ReplyService(Settings(), provider, WaitingModel())
        owner = principal()
        sid = service.store.create(owner, SessionCreate(group_id="g", composer_id="race"))["id"]
        try:
            first = await service.start(owner, sid, request())
            await service.tasks[first["run_id"]]
            second = await service.start(owner, sid, request(1, "second"))
            running = service.tasks[second["run_id"]]
            await asyncio.wait_for(model_entered.wait(), 1)
            provider.block_next = True
            recovery = asyncio.create_task(service.restore(sid, owner))
            await asyncio.wait_for(restore_entered.wait(), 1)
            model_release.set()
            await running
            restore_release.set()
            state = await asyncio.wait_for(recovery, 1)
            assert state["workspace"]["selected_run_id"] == second["run_id"]
            assert state["active_run"] is None
            assert [v["run_id"] for v in state["versions"]] == [first["run_id"], second["run_id"]]
        finally:
            restore_release.set()
            model_release.set()
            await service.stop()
            service.store.close()

    asyncio.run(scenario())
