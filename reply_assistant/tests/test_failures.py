import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reply_assistant.api import create_app
from reply_assistant.config import Settings
from reply_assistant.contracts import Feedback, Message, Proposal, Preflight
from reply_assistant.errors import ReplyError
from .test_reply_assistant import Model, Provider, execute, principal, request, service_session


def test_original_only_polish_when_context_is_unavailable_but_never_when_denied():
    class Down(Provider):
        async def read(self, p, g, t):
            raise ReplyError("context_unavailable", "offline", 503)
    async def scenario():
        service, sid = service_session(Model([Proposal(status="draft", text="如果测试通过，我们争取周五给到。")]), Down())
        result = await execute(service, sid, request().model_copy(update={"target_ids": []}))
        assert result["status"] == "completed"
        assert "仅依据" in result["notices"][0]
        denied = Provider(); denied.denied = True
        service.provider = denied
        with pytest.raises(ReplyError) as e:
            await service.result(result["run_id"], principal())
        assert e.value.status == 403
    asyncio.run(scenario())


def test_sent_feedback_requires_matching_author_and_closes_private_round():
    async def scenario():
        service, sid = service_session()
        result = await execute(service, sid, request())
        service.provider.value.messages.append(Message(id="sent", revision="1", author="other", author_id="other", text="已发送"))
        feedback = Feedback(event_id="f", kind="sent", message_id="sent")
        with pytest.raises(ReplyError):
            await service.feedback(result["run_id"], principal(), feedback)
        service.provider.value.messages[-1].author_id = "u"
        await service.feedback(result["run_id"], principal(), feedback)
        with pytest.raises(ReplyError) as e:
            await service.start(principal(), sid, request(1, "next"))
        assert e.value.code == "new_branch_required"
    asyncio.run(scenario())


def test_cancel_during_inference_never_commits_result():
    async def scenario():
        started = asyncio.Event()
        class Slow(Model):
            async def complete(self, stage, payload):
                started.set()
                await asyncio.sleep(10)
        service, sid = service_session(Slow())
        run = await service.start(principal(), sid, request())
        await started.wait()
        service.store.cancel(run["run_id"], principal())
        task = service.tasks[run["run_id"]]; task.cancel(); await task
        result = await service.result(run["run_id"], principal())
        assert result["status"] == "cancelled" and "proposal" not in result
        assert not service.store.session(sid, principal())["data"]["history"]
    asyncio.run(scenario())


def test_source_revision_change_requires_new_private_branch():
    async def scenario():
        service, sid = service_session()
        await execute(service, sid, request())
        service.provider.value.messages[0].revision = "2"
        result = await execute(service, sid, request(1, "next"))
        assert result["status"] == "failed" and result["error_code"] == "new_branch_required"
        assert len(service.model.calls) == 2
    asyncio.run(scenario())


def test_old_completed_candidate_cannot_be_inserted_after_new_generation():
    async def scenario():
        service, sid = service_session()
        first = await execute(service, sid, request())
        await execute(service, sid, request(1, "new"))
        with pytest.raises(ReplyError) as error:
            await service.preflight(first["run_id"], principal(), Preflight(composer_revision=1))
        assert error.value.code == "draft_unavailable"
    asyncio.run(scenario())


def test_nested_app_accepts_same_origin_and_denies_dns_rebinding():
    parent = FastAPI()
    parent.mount("/reply-assist", create_app(Settings(), provider=Provider(), model=Model(), simulator=True))
    with TestClient(parent) as client:
        assert client.post("/reply-assist/v1/bootstrap", headers={"Origin": "http://testserver"}).status_code == 200
        assert client.post("/reply-assist/v1/bootstrap", headers={"Host": "evil.invalid"}).status_code == 403


def test_authorization_scope_excludes_unlisted_group():
    config = Settings(auth_tokens=json.dumps({"token": principal().model_dump()}))
    app = create_app(config, provider=Provider(), model=Model())
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer token"
        result = client.post("/v1/sessions", json={"group_id": "other", "composer_id": "c"})
        assert result.status_code == 403
