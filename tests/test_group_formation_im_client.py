import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from gmagent.api import create_integration_router
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.group_formation.im_client import FormationIMClient, FormationProtocolError, classify_response
from test_group_formation_participants_core import core_fixture, event


@pytest.mark.parametrize("body,expected", [
    ({"handled": False}, "unhandled"), ({"handled": True}, "handled"),
    ({"handled": False, "discarded": True}, "discarded"),
    ({"receiptId": "r", "status": "queued", "result": {"handled": False}}, "pending"),
    ({"receiptId": "r", "status": "failed", "result": {"handled": False}}, "failed"),
    ({"receiptId": "r", "status": "superseded"}, "discarded"),
    ({"receiptId": "r", "status": "completed", "result": {"handled": False}}, "unhandled"),
])
def test_only_final_explicit_unhandled_permits_fallback(body, expected):
    outcome = classify_response(body)
    assert outcome.disposition == expected
    assert outcome.allow_generic_fallback == (expected == "unhandled")


@pytest.mark.parametrize("body", [{}, {"handled": "false"},
    {"receiptId": "r", "status": "completed", "result": None},
    {"receiptId": "r", "status": "unknown"}, {"receiptId": "", "status": "queued"}])
def test_incomplete_results_never_fall_back(body):
    with pytest.raises(FormationProtocolError):
        classify_response(body)


def test_wait_retains_receipt_without_reposting_on_timeout():
    calls = []
    async def run():
        async def slow(request):
            calls.append(request.method)
            await asyncio.sleep(1)
            return httpx.Response(200, json={"receiptId": "r", "status": "processing"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow), base_url="http://test") as http:
            pending = classify_response({"receiptId": "r", "status": "queued"})
            result = await FormationIMClient(http).wait(pending, timeout=0.03, poll_interval=0.01)
            assert result.receipt_id == "r" and not result.allow_generic_fallback
            assert result.disposition == "pending"
    asyncio.run(run())
    assert calls == ["GET"]


def test_async_http_bridge_consumes_persistent_state_and_idempotent_replay(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "local-test")
    processing = AsyncIMProcessingService(core, worker_count=1, debounce_ms=0, poll_interval_ms=10, batching_enabled=False)
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=processing))

    async def run():
        await processing.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                                        headers={"Authorization": "Bearer local-test"}) as http:
                bridge = FormationIMClient(http)
                first_event = event(1, "帮我建一个Agent群，分析销售数据并撰写报告")
                accepted = await bridge.submit(first_event)
                assert accepted.receipt_id and accepted.disposition == "pending"
                first = await bridge.wait(accepted, timeout=10, poll_interval=0.01)
                draft = first.result["analysis"]["groupDraft"]
                assert draft["agentRecommendation"]["recommendations"]
                replay = await bridge.wait(await bridge.submit(first_event), timeout=10)
                assert replay.receipt_id == first.receipt_id
                assert replay.result == first.result
                added = await bridge.wait(await bridge.submit(event(2, "拉上韩舟")), timeout=10, poll_interval=0.01)
                updated = added.result["analysis"]["groupDraft"]
                assert updated["id"] == draft["id"] and updated["revision"] > draft["revision"]
                assert updated["purpose"] == draft["purpose"]
                assert "supply" in {p["directoryId"] for p in updated["participants"]}
                candidates = await bridge.candidates(updated["id"], group_key=updated["originGroupKey"], requester_id="owner")
                assert candidates["draft"]["revision"] == updated["revision"]
                outbox = core.store.list_outbox(group_key=updated["originGroupKey"])
                cards = [item["payload"]["groupDraft"] for item in outbox if item["payload"].get("groupDraft")]
                assert len(cards) == 2
                assert max(card["revision"] for card in cards) == updated["revision"]
                command = {"action": "update_members", "draftId": updated["id"],
                           "operationId": "local-manual-remove", "expectedRevision": updated["revision"],
                           "remove": [{"kind": "human", "id": "supply"}]}
                edited = await bridge.edit(updated["id"], command, group_key=updated["originGroupKey"], requester_id="owner")
                saved = edited.result["analysis"]["groupDraft"]
                assert "supply" not in {p["directoryId"] for p in saved["participants"]}
                repeated = await bridge.edit(updated["id"], command, group_key=updated["originGroupKey"], requester_id="owner")
                assert repeated.result["analysis"]["groupDraft"]["revision"] == saved["revision"]
                stale = {**command, "operationId": "different-operation"}
                with pytest.raises(httpx.HTTPStatusError) as error:
                    await bridge.edit(updated["id"], stale, group_key=updated["originGroupKey"], requester_id="owner")
                assert error.value.response.status_code == 409
        finally:
            await processing.stop()
    asyncio.run(run())


def test_transport_failure_never_sends_a_second_business_request():
    calls = []
    async def run():
        def fail(request):
            calls.append(request.url.path)
            return httpx.Response(503, json={"detail": "unavailable"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail), base_url="http://test") as http:
            with pytest.raises(httpx.HTTPStatusError):
                await FormationIMClient(http).submit(event(1, "拉韩舟建群"))
    asyncio.run(run())
    assert calls == ["/api/v1/special-scenarios/group-formation/events"]
