"""Security boundaries and deterministic races of the private workspace."""
from __future__ import annotations

import asyncio
import time

import pytest

from reply_assistant.contracts import Feedback, Message, Preflight, SessionCreate, VersionSelection, WorkspaceSave
from reply_assistant.errors import ReplyError
from reply_assistant.tests.test_reply_assistant import Model, Provider, execute, principal, request, service_session


async def bind(service, sid, rid, composer_revision=9):
    state = await service.restore(sid, principal())
    return await service.select(sid, principal(), VersionSelection(
        workspace_revision=state["workspace_revision"], run_id=rid, composer_revision=composer_revision))


def test_binding_has_expiry_and_cannot_authorize_a_different_session():
    async def scenario():
        service, sid = service_session()
        now = [time.time()]
        service.store.clock = lambda: now[0]
        try:
            first = await execute(service, sid, request())
            other = service.store.create(principal(), SessionCreate(group_id="g", composer_id="other"))["id"]
            second = await execute(service, other, request())
            selected = await bind(service, sid, first["run_id"])
            preflight = Preflight(composer_revision=9, binding_token=selected["binding_token"])
            with pytest.raises(ReplyError, match="插入凭据"):
                await service.preflight(second["run_id"], principal(), preflight)
            now[0] += 121
            with pytest.raises(ReplyError, match="插入凭据"):
                await service.preflight(first["run_id"], principal(), preflight)
        finally:
            await service.stop()
            service.store.close()
    asyncio.run(scenario())


def test_invalidated_versions_do_not_return_old_host_notices_or_draft():
    async def scenario():
        provider = Provider()
        provider.value.notices = ["Old host-only note"]
        service, sid = service_session(provider=provider)
        try:
            completed = await execute(service, sid, request())
            provider.value.acl_version = "changed"
            restored = await service.restore(sid, principal())
            version = restored["versions"][0]
            assert version["run_id"] == completed["run_id"]
            assert version["status"] == "invalidated"
            assert version["notices"] == [] and version["tool_trace"] == []
            assert not ({"proposal", "before_text", "research"} & version.keys())
            provider.denied = True
            with pytest.raises(ReplyError) as error:
                await service.restore(sid, principal())
            assert error.value.code == "forbidden"
        finally:
            await service.stop()
            service.store.close()
    asyncio.run(scenario())


def test_send_closes_session_and_cancels_late_generation_atomically():
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        class WaitingModel(Model):
            async def complete(self, stage, payload):
                if stage == "generate" and payload["task"]["request_id"] == "second":
                    entered.set()
                    await release.wait()
                return await super().complete(stage, payload)

        service, sid = service_session(model=WaitingModel())
        try:
            first = await execute(service, sid, request())
            second = await service.start(principal(), sid, request(1, "second"))
            task = service.tasks[second["run_id"]]
            await asyncio.wait_for(entered.wait(), 1)
            service.provider.value.messages.append(Message(id="sent", revision="1", author="我", author_id="u", text=first["proposal"]["text"]))
            await service.feedback(first["run_id"], principal(), Feedback(event_id="sent", kind="sent", message_id="sent"))
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            state = await service.restore(sid, principal())
            assert state["closed"] is True and state["active_run"] is None
            assert [v["run_id"] for v in state["versions"]] == [first["run_id"]]
            assert service.progress(second["run_id"], principal())["status"] == "cancelled"
            # A late provider completion cannot publish even by calling Store
            # directly after feedback has committed the closed state.
            assert service.store.finish(second["run_id"], principal(), {}) is False
            assert service.store.update(second["run_id"], "generating", {}) is False
            with pytest.raises(ReplyError):
                await bind(service, sid, first["run_id"])
        finally:
            release.set()
            await service.stop()
            service.store.close()
    asyncio.run(scenario())


def test_save_rejects_cas_if_run_completes_during_host_authorization():
    async def scenario():
        model_entered, model_release = asyncio.Event(), asyncio.Event()
        save_entered, save_release = asyncio.Event(), asyncio.Event()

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
                    save_entered.set()
                    await save_release.wait()
                return await super().read(*args)

        provider = WaitingProvider()
        service, sid = service_session(model=WaitingModel(), provider=provider)
        try:
            await execute(service, sid, request())
            second = await service.start(principal(), sid, request(1, "second"))
            task = service.tasks[second["run_id"]]
            await asyncio.wait_for(model_entered.wait(), 1)
            state = await service.restore(sid, principal())
            body = {k: v for k, v in state["workspace"].items() if not k.startswith("selected_")}
            body.update(workspace_revision=state["workspace_revision"], editor_text="Another tab's unsaved edit")
            provider.block_next = True
            saving = asyncio.create_task(service.save_workspace(sid, principal(), WorkspaceSave(**body)))
            await asyncio.wait_for(save_entered.wait(), 1)
            model_release.set()
            await task
            save_release.set()
            with pytest.raises(ReplyError) as error:
                await saving
            assert error.value.code == "workspace_conflict"
            restored = await service.restore(sid, principal())
            assert restored["workspace"]["selected_run_id"] == second["run_id"]
            assert restored["workspace"]["editor_text"] != body["editor_text"]
        finally:
            model_release.set()
            save_release.set()
            await service.stop()
            service.store.close()
    asyncio.run(scenario())
