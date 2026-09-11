from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.core_service import GMAgentCoreService
from gmagent.group_formation.notifications import GroupProvisioningOutboxNotifier
from gmagent.group_formation.provisioning_worker import GroupProvisioningWorker
from gmagent.integration_schema import IMMessageEvent
from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
from gmagent.scenarios.module_runtime import ScenarioClaim, ScenarioDispatchContext


def _core_and_session(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "formation-integration.db",
                              background_group_provisioning=True)
    origin = core.ensure_group(tenant_id="tenant-a", platform="test-im", group_id="control-room")
    session = core.group_formation_service.create_session({
        "tenantId": "tenant-a", "platform": "test-im", "requesterId": "alice",
        "originGroupKey": origin.group_key, "sourceMessageId": "purpose-message",
        "purpose": "分析退款原因并写报告，不要联网",
    })
    return core, session


def test_dialogue_explanation_is_read_only_through_api_and_im(tmp_path: Path) -> None:
    core, session = _core_and_session(tmp_path)
    app = FastAPI()
    app.include_router(create_integration_router(core))
    with TestClient(app) as client:
        response = client.post(f"/api/v1/group-formations/{session.id}/dialogue", json={
            "expectedRevision": session.revision, "actorId": "alice",
            "sourceMessageId": "why-api", "text": "为什么推荐这些 Agent？",
        })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["kind"] == "explanation"
    assert body["session"]["revision"] == session.revision
    assert body["interpretationTrace"]["llmCalled"] is False
    event = IMMessageEvent.model_validate({
        "eventId": "why-im", "tenantId": "tenant-a", "platform": "test-im",
        "conversation": {"id": "control-room"}, "messageId": "why-im",
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": "为什么推荐这些 Agent？"},
        "timestamp": "2026-09-06T10:00:00+08:00", "forceMock": True,
    })
    result = asyncio.run(core.ingest_group_formation_event(event))
    assert result["handled"] is True
    assert result["analysis"]["groupFormationDialogue"]["kind"] == "explanation"
    assert core.group_formation_service.get_session(session.id).revision == session.revision
    assert core.group_provisioning_service.get_plan_for_session(session.id) is None


def test_api_enqueue_defers_side_effects_and_replays_result_outbox(tmp_path: Path) -> None:
    core, session = _core_and_session(tmp_path)
    formation = core.group_formation_service
    session = formation.select_recommendation(session.id, {
        "expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id,
    })
    provisioning = core.group_provisioning_service
    plan = provisioning.create_plan(session.id, {
        "expectedSessionRevision": session.revision, "actorId": "alice",
        "sourceMessageId": "confirm-source",
    })
    plan = provisioning.approve_plan(plan.id, {
        "expectedRevision": plan.revision, "actorId": "alice", "executeImmediately": False,
    })
    app = FastAPI()
    app.include_router(create_integration_router(core))
    request = {"expectedRevision": plan.revision, "actorId": "alice", "sourceMessageId": "enqueue-1"}
    with TestClient(app) as client:
        response = client.post(f"/api/v1/group-provisioning-plans/{plan.id}/enqueue", json=request)
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "queued"
        assert response.json()["externalGroupId"] is None
        notifier = GroupProvisioningOutboxNotifier(provisioning)
        worker = GroupProvisioningWorker(provisioning, on_plan_update=notifier)
        assert asyncio.run(worker.run_once()) is True
        completed = client.get(f"/api/v1/group-provisioning-plans/{plan.id}").json()
        assert completed["status"] == "active"
        assert completed["groupKey"]
        notifier(provisioning.get_plan(plan.id))
        replay = client.post(f"/api/v1/group-provisioning-plans/{plan.id}/enqueue", json=request)
        assert replay.status_code == 202, replay.text
        assert replay.json()["externalGroupId"] == completed["externalGroupId"]
    outbox = core.store.list_outbox(channel="im", group_key=session.origin_group_key, status=None)
    completed_events = [item for item in outbox if item["payload"].get("groupProvisioningPlan", {}).get("status") == "active"]
    assert len(completed_events) == 1


def test_standalone_receipt_reports_server_timing_without_claiming_delivery(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "timings.db")
    processor = AsyncIMProcessingService(core, worker_count=0, debounce_ms=0, batching_enabled=False)
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=processor))
    with TestClient(app) as client:
        accepted = client.post("/api/v1/special-scenarios/group-formation/events", json={
            "eventId": "timed-request", "tenantId": "tenant-a", "platform": "test-im",
            "conversation": {"id": "timed-room"}, "messageId": "timed-message",
            "sender": {"id": "alice", "displayName": "Alice"},
            "content": {"text": "帮我建一个Agent群分析退款原因并写报告"},
            "timestamp": "2026-09-06T11:00:00+08:00", "forceMock": True,
        })
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["formationTimings"]["acceptanceMs"] >= 0
        asyncio.run(processor.process_once())
        result = client.get(accepted.headers["location"]).json()
        assert result["status"] == "completed", result.get("error")
        timings = result["formationTimings"]
        assert timings["serverTotalMs"] >= timings["latestAttemptMs"] >= 0
        assert timings["queueMs"] >= 0
        assert timings["cardDeliveryMs"] is None


def test_long_dialogue_uses_latest_context_and_replays_past_first_page(tmp_path: Path) -> None:
    core, session = _core_and_session(tmp_path)
    service = core.group_formation_service
    for index in range(105):
        core.store.append_formation_dialogue_event(
            session_id=session.id, expected_revision=session.revision, actor_id="alice",
            source_message_id=f"older-explanation-{index}",
            payload={"kind": "explanation", "sourceText": f"older question {index}", "content": "Earlier answer"},
        )
    request = {"expectedRevision": session.revision, "actorId": "alice",
               "sourceMessageId": "latest-clarification", "text": "把那个换掉"}
    clarification = asyncio.run(service.respond_to_feedback_async(session.id, request, force_mock=True))
    assert clarification.kind == "clarification"
    context = service.dialogue_context(session)
    assert len(context["recentChanges"]) == 5
    assert context["recentChanges"][-1]["request"] == "把那个换掉"
    assert context["pendingQuestions"] == [clarification.content]
    latest_events = core.store.list_formation_events(session.id, recent=True, limit=5)
    assert latest_events[-1]["source_message_id"] == "latest-clarification"
    changed = asyncio.run(service.respond_to_feedback_async(session.id, {
        "expectedRevision": session.revision, "actorId": "alice",
        "sourceMessageId": "new-budget", "text": "预算最多30元",
    }, force_mock=True))
    assert changed.session.revision > session.revision
    replay = asyncio.run(service.respond_to_feedback_async(session.id, request, force_mock=True))
    assert replay.model_dump() == clarification.model_dump()
    assert service.get_session(session.id).revision == changed.session.revision


def test_semantic_confirmation_with_edits_cannot_bypass_dialogue_guard(tmp_path: Path) -> None:
    core, session = _core_and_session(tmp_path)
    service = core.group_formation_service
    session = service.select_recommendation(session.id, {
        "expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id,
    })

    class Interpreter:
        minimum_confidence = .7
        calls = 0

        async def interpret_feedback(self, **kwargs):
            self.calls += 1
            return LLMGroupFormationAnalysis(
                decision="confirm_group_formation", confidence=.98,
                changed_fields=["constraints.maxEstimatedCost"],
                constraints={"maxEstimatedCost": 10},
            ), {"provider": "mock", "usedMock": True, "llm_called": False}

    interpreter = Interpreter()
    service.language_interpreter = interpreter
    module = GroupFormationScenarioModule(service, core.group_provisioning_service,
                                         background_provisioning=True)
    context = ScenarioDispatchContext(
        tenant_id="tenant-a", platform="test-im", origin_group_key=session.origin_group_key,
        requester_id="alice", requester_name="Alice", requester_type="human",
        requester_permissions=(), message_id="compound-confirm",
        text="好就开始落实吧，不过花费别超过之前一半",
    )
    claim = ScenarioClaim(
        scenario_type="collaboration.group_formation", status="candidate", action="session_action",
        rule_score=.6, confidence=.6, strength="semantic_candidate", reason_codes=(),
        parameters={"session": session}, requires_llm=True,
    )

    async def run():
        refined = await module.refine(context, claim, force_mock=True)
        assert refined.action == "session_feedback"
        return await module.handle_async(context, refined, force_mock=True)

    result = asyncio.run(run())
    assert result.projection.phase == "clarification"
    assert interpreter.calls == 1
    assert core.group_provisioning_service.get_plan_for_session(session.id) is None
    assert service.get_session(session.id).model_dump() == session.model_dump()
    # A later feedback racing between interpretation and provisioning cannot
    # redirect the earlier authorization to a newly changed plan.
    service.apply_feedback(session.id, {
        "expectedRevision": session.revision, "actorId": "alice", "text": "预算最多30元",
    })
    blocked = module._confirm_provisioning(context, confirmed_session=session)
    assert "group_provisioning_blocked" in blocked.reason_codes
    assert core.group_provisioning_service.get_plan_for_session(session.id) is None
