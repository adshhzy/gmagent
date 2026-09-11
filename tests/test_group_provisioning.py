from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.group_formation.provisioning import (
    HIGH_RISK_APPROVAL_PERMISSION,
    GroupProvisioningService,
    MockGroupProvisioningAdapter,
    ProvisioningApprovalRequiredError,
    ProvisioningAuthorizationError,
    ProvisioningStateError,
)
from gmagent.group_formation.schema import (
    GroupFormationConstraints,
    GroupFormationSelectionRequest,
    GroupFormationSessionCreateRequest,
    GroupProvisioningApprovalRequest,
    GroupProvisioningExecutionRequest,
    GroupProvisioningPlanCreateRequest,
)
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import ProvisioningRevisionConflictError


def _selected_session(
    core: GMAgentCoreService,
    *,
    confidential: bool = False,
):
    service = core.group_formation_service
    session = service.create_session(GroupFormationSessionCreateRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="分析退款上涨原因并写报告",
        requesterId="alice",
        originGroupKey="control-room-key",
        sourceMessageId=(
            "message-create-confidential" if confidential else "message-create"
        ),
        constraintOverrides=(
            GroupFormationConstraints(dataClassification="confidential")
            if confidential
            else None
        ),
    ))
    team = next(
        item
        for item in session.current_recommendation.recommendations
        if not item.missing_required_capabilities
    )
    return service.select_recommendation(
        session.id,
        GroupFormationSelectionRequest(
            expectedRevision=session.revision,
            recommendationId=team.id,
            actorId="alice",
            sourceMessageId=(
                "message-select-confidential" if confidential else "message-select"
            ),
        ),
    )


def test_approved_plan_provisions_group_idempotently(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "provisioning.db")
    session = _selected_session(core)
    provisioning = core.group_provisioning_service
    plan = provisioning.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
            idempotencyKey="provision-refund-team",
            sourceMessageId="message-plan",
        ),
    )
    duplicate = provisioning.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
            idempotencyKey="provision-refund-team",
            sourceMessageId="message-plan-duplicate",
        ),
    )
    assert duplicate.id == plan.id
    assert plan.status == "pending_approval"
    assert plan.high_risk is False
    assert plan.confirmation_required is True
    assert plan.approval_mode == "requester"

    active = provisioning.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=plan.revision,
            actorId="alice",
            sourceMessageId="message-approve",
            executeImmediately=True,
        ),
    )
    assert active.status == "active"
    assert active.external_group_id
    assert active.group_key
    assert active.attempts == 1
    statuses = {item.name: item.status for item in active.steps}
    assert statuses == {
        "create_external_group": "succeeded",
        "add_agents": "succeeded",
        "send_welcome": "succeeded",
        "register_runtime_group": "succeeded",
        "compensate_external_group": "pending",
    }

    group_state = core.state(active.group_key)
    member_ids = {item["id"] for item in group_state["group"]["members"]}
    assert set(session.selected_agent_ids).issubset(member_ids)
    assert "alice" in member_ids
    runtime_metadata = core.get_runtime(active.group_key).metadata
    assert runtime_metadata["formationSessionId"] == session.id
    assert runtime_metadata["provisioningPlanId"] == plan.id
    assert group_state["tasks"] == []
    assert group_state["goalTracks"] == []

    replay = provisioning.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=1,
            actorId="alice",
            sourceMessageId="message-approve",
        ),
    )
    assert replay.status == "active"
    assert replay.revision == active.revision
    history = provisioning.get_plan(plan.id, include_history=True)
    assert history.plan.status == "active"
    assert [item["event_type"] for item in history.events] == [
        "plan_created",
        "plan_approved",
        "provisioning_started",
        "provisioning_step_completed",
        "provisioning_step_completed",
        "provisioning_step_completed",
        "provisioning_completed",
    ]


def test_high_risk_plan_requires_privileged_approval(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "high-risk.db")
    session = _selected_session(core, confidential=True)
    provisioning = core.group_provisioning_service
    plan = provisioning.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
        ),
    )
    assert plan.high_risk is True
    assert plan.approval_mode == "privileged"
    assert "sensitive_data:confidential" in plan.risk_reasons
    assert plan.required_approval_permission == HIGH_RISK_APPROVAL_PERMISSION

    with pytest.raises(ProvisioningApprovalRequiredError):
        provisioning.approve_plan(
            plan.id,
            GroupProvisioningApprovalRequest(
                expectedRevision=plan.revision,
                actorId="alice",
            ),
        )

    active = provisioning.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=plan.revision,
            actorId="security-admin",
            actorPermissions=[HIGH_RISK_APPROVAL_PERMISSION],
        ),
    )
    assert active.status == "active"
    assert active.approved_by == "security-admin"


def test_adapter_failure_is_compensated_and_can_retry(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "compensation.db")
    adapter = MockGroupProvisioningAdapter(fail_step="add_agents")
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service,
        core.store,
        adapter,
        group_registrar=core._register_provisioned_group,
    )
    session = _selected_session(core)
    plan = core.group_provisioning_service.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
        ),
    )
    failed = core.group_provisioning_service.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=plan.revision,
            actorId="alice",
        ),
    )
    assert failed.status == "failed"
    assert "mock_failure:add_agents" in str(failed.last_error)
    compensation = next(
        item for item in failed.steps
        if item.name == "compensate_external_group"
    )
    assert compensation.status == "succeeded"
    external = adapter.inspect_group(str(failed.external_group_id))
    assert external is not None and external["deleted"] is True

    adapter.fail_step = None
    active = core.group_provisioning_service.execute_plan(
        plan.id,
        GroupProvisioningExecutionRequest(
            expectedRevision=failed.revision,
            actorId="alice",
        ),
    )
    assert active.status == "active"
    assert active.attempts == 2
    assert adapter.inspect_group(str(active.external_group_id))["deleted"] is False


def test_plan_revision_and_actor_guards(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "guards.db")
    session = _selected_session(core)
    provisioning = core.group_provisioning_service
    plan = provisioning.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
        ),
    )
    with pytest.raises(ProvisioningAuthorizationError):
        provisioning.approve_plan(
            plan.id,
            GroupProvisioningApprovalRequest(
                expectedRevision=plan.revision,
                actorId="bob",
            ),
        )
    approved = provisioning.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=plan.revision,
            actorId="alice",
            executeImmediately=False,
        ),
    )
    assert approved.status == "approved"
    with pytest.raises(ProvisioningRevisionConflictError):
        provisioning.execute_plan(
            plan.id,
            GroupProvisioningExecutionRequest(
                expectedRevision=plan.revision,
                actorId="alice",
            ),
        )


def test_execute_revalidates_agent_capacity_after_selection(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "capacity-revalidation.db")
    session = _selected_session(core)
    provisioning = core.group_provisioning_service
    plan = provisioning.create_plan(
        session.id,
        GroupProvisioningPlanCreateRequest(
            expectedSessionRevision=session.revision,
            actorId="alice",
        ),
    )
    approved = provisioning.approve_plan(
        plan.id,
        GroupProvisioningApprovalRequest(
            expectedRevision=plan.revision,
            actorId="alice",
            executeImmediately=False,
        ),
    )
    directory = core.group_formation_service.directory
    snapshot = directory.snapshot()
    selected_id = session.selected_agent_ids[0]
    updated_agents = []
    for agent in snapshot.agents:
        if agent.id != selected_id:
            updated_agents.append(agent)
            continue
        availability = agent.availability.model_copy(update={
            "current_load": agent.availability.max_concurrency,
        })
        updated_agents.append(agent.model_copy(update={
            "availability": availability,
        }))
    directory._snapshot = snapshot.model_copy(update={"agents": updated_agents})

    with pytest.raises(ProvisioningStateError, match="agent_capacity_exhausted"):
        provisioning.execute_plan(
            approved.id,
            GroupProvisioningExecutionRequest(
                expectedRevision=approved.revision,
                actorId="alice",
            ),
        )


def test_provisioning_api_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "provisioning-secret")
    core = GMAgentCoreService(db_path=tmp_path / "api.db")
    session = _selected_session(core)
    app = FastAPI()
    app.include_router(create_integration_router(core))
    with TestClient(app) as client:
        assert client.get(
            f"/api/v1/group-formations/{session.id}"
        ).status_code == 401
        assert client.get(
            f"/api/v1/group-formations/{session.id}",
            headers={"Authorization": "Bearer provisioning-secret"},
        ).status_code == 200
        unauthorized = client.post(
            f"/api/v1/group-formations/{session.id}/provisioning-plans",
            json={
                "expectedSessionRevision": session.revision,
                "actorId": "alice",
                "idempotencyKey": "api-plan",
            },
        )
        assert unauthorized.status_code == 401
        created = client.post(
            f"/api/v1/group-formations/{session.id}/provisioning-plans",
            headers={"Authorization": "Bearer provisioning-secret"},
            json={
                "expectedSessionRevision": session.revision,
                "actorId": "alice",
                "idempotencyKey": "api-plan",
            },
        )
        assert created.status_code == 201
        plan = created.json()
        approved = client.post(
            f"/api/v1/group-provisioning-plans/{plan['id']}/approve",
            headers={"Authorization": "Bearer provisioning-secret"},
            json={
                "expectedRevision": plan["revision"],
                "actorId": "alice",
            },
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "active"
        detail = client.get(
            f"/api/v1/group-provisioning-plans/{plan['id']}",
            headers={"Authorization": "Bearer provisioning-secret"},
            params={"includeHistory": "true"},
        )
        assert detail.status_code == 200
        assert detail.json()["plan"]["groupKey"]
        assert len(detail.json()["events"]) == 7


def _im_event(
    event_id: str,
    message_id: str,
    text: str,
    *,
    reply_to: str | None = None,
) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "formation-control-room"},
        "messageId": message_id,
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": text, "replyToMessageId": reply_to},
        "timestamp": "2026-08-16T10:00:00+08:00",
        "forceMock": True,
    })


def test_im_confirmation_provisions_selected_team(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "im.db")
    created = asyncio.run(core.ingest_im_event(_im_event(
        "event-create",
        "message-create",
        "帮我拉个 Agent 群分析退款上涨原因并写报告",
    )))
    assert created["analysis"]["groupFormation"]["status"] == "awaiting_selection"
    selected = asyncio.run(core.ingest_im_event(_im_event(
        "event-select",
        "message-select",
        "选第一个方案",
        reply_to="message-create",
    )))
    assert selected["analysis"]["groupFormation"]["status"] == "selected"

    confirmed = asyncio.run(core.ingest_im_event(_im_event(
        "event-confirm",
        "message-confirm",
        "确认建群",
        reply_to="message-select",
    )))
    analysis = confirmed["analysis"]
    assert analysis["routing"]["route"] == "group_provisioning"
    assert analysis["groupProvisioning"]["status"] == "active"
    group_key = analysis["groupProvisioning"]["groupKey"]
    assert core.get_runtime(group_key).metadata[
        "formationSessionId"
    ] == analysis["groupProvisioning"]["sessionId"]

    origin_key = confirmed["group"]["groupKey"]
    replies = core.store.list_outbox(group_key=origin_key, channel="im")
    payload = replies[-1]["payload"]
    assert payload["groupProvisioningPlan"]["status"] == "active"
    assert payload["groupProvisioningPlan"]["groupKey"] == group_key
