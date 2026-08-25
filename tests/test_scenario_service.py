from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from gmagent.scenarios.contracts import (
    CancelScenarioRunRequest,
    ExtendScenarioDeadlineRequest,
    ParticipantResultRequest,
    PublishResultRequest,
    StartScenarioRunRequest,
    SynthesisResultRequest,
)
from gmagent.scenarios.errors import (
    ScenarioAuthorizationError,
    ScenarioConflictError,
)
from gmagent.scenarios.service import ScenarioService
from gmagent.scenarios.store import ScenarioStore


BASE_TIME = datetime(2026, 8, 16, 9, 0, tzinfo=timezone(timedelta(hours=8)))


def start_request(
    *,
    minimum_success_ratio: float = 0.6,
    requester_authorized: bool = True,
    project_id: str = "project-a",
) -> StartScenarioRunRequest:
    return StartScenarioRunRequest.model_validate({
        "eventId": "evt-standup-1",
        "groupKey": "group-delivery",
        "sourceMessageId": "msg-standup-1",
        "requester": {
            "id": "user-owner",
            "displayName": "交付负责人",
            "actorType": "human",
            "roles": ["delivery_owner"] if requester_authorized else ["observer"],
            "decisionAuthority": False,
        },
        "scenarioType": "meeting.daily_standup",
        "parameters": {
            "project": {
                "id": project_id,
                "name": "A 项目",
                "raw": "A项目",
            },
            "timeWindow": {
                "start": "2026-08-15T00:00:00+08:00",
                "end": "2026-08-16T00:00:00+08:00",
                "timezone": "Asia/Shanghai",
                "raw": "昨天",
            },
            "reportTimeoutSeconds": 300,
            "minimumSuccessRatio": minimum_success_ratio,
            "presentationMode": "individual_then_summary",
        },
        "groupMembers": [
            {
                "id": "user-owner",
                "displayName": "交付负责人",
                "actorType": "human",
                "roles": ["delivery_owner"],
            },
            {
                "id": "agent-coordinator",
                "displayName": "CoordinatorAgent",
                "actorType": "agent",
                "roles": ["delivery_coordinator"],
                "metadata": {
                    "project_ids": ["project-a", "project-b"],
                    "execution": {
                        "backend": "hermes",
                        "agent_key": "coordinator",
                    },
                },
            },
            {
                "id": "agent-research",
                "displayName": "ResearchAgent",
                "actorType": "agent",
                "roles": ["research_specialist"],
                "metadata": {
                    "projectIds": ["project-a"],
                    "execution": {
                        "backend": "hermes",
                        "agent_key": "research",
                    },
                },
            },
            {
                "id": "agent-no-route",
                "displayName": "NoRouteAgent",
                "actorType": "agent",
                "metadata": {},
            },
            {
                "id": "agent-other-project",
                "displayName": "OtherProjectAgent",
                "actorType": "agent",
                "metadata": {
                    "projectIds": ["project-z"],
                    "execution": {"backend": "hermes"},
                },
            },
        ],
        "occurredAt": BASE_TIME.isoformat(),
    })


def report_result(
    command_id: str,
    participant_id: str,
    *,
    no_activity: bool = False,
    offset_seconds: int = 60,
) -> ParticipantResultRequest:
    report = {
        "schemaVersion": "1.0",
        "noActivity": no_activity,
        "completed": [] if no_activity else ["完成进度核验"],
        "inProgress": [],
        "nextActions": [],
        "blockers": [],
        "risks": [],
        "decisionsNeeded": [],
        "metrics": [],
        "evidenceRefs": [] if no_activity else ["task://progress-1"],
    }
    return ParticipantResultRequest.model_validate({
        "commandId": command_id,
        "participantId": participant_id,
        "status": "no_activity" if no_activity else "reported",
        "report": report,
        "occurredAt": (BASE_TIME + timedelta(seconds=offset_seconds)).isoformat(),
    })


def service(tmp_path: object) -> ScenarioService:
    return ScenarioService(
        store=ScenarioStore(getattr(tmp_path, "__truediv__")("scenarios.db")),
    )


def report_commands(scenario_service: ScenarioService, run_id: str) -> dict[str, str]:
    commands = scenario_service.store.list_commands(
        run_id=run_id,
        event_type="gm.scenario.agent-report.requested",
    )
    return {
        item.payload["participant"]["memberId"]: item.id
        for item in commands
    }


def test_start_freezes_eligible_roster_and_compiles_locked_sop(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    result = scenario_service.start(start_request())

    assert result.duplicate is False
    assert result.run.status == "collecting"
    assert [item.member_id for item in result.run.participants] == [
        "agent-coordinator",
        "agent-research",
    ]
    assert result.run.coordinator_agent_id == "agent-coordinator"
    assert {item.reason for item in result.run.excluded_members} == {
        "missing_execution_backend",
        "project_access_not_granted",
    }
    assert len(result.emitted_command_ids) == 2
    assert result.run.plan.graph["graph_type"] == "control_flow"
    assert result.run.plan.graph["topology_policy"] == "locked"
    assert next(
        item for item in result.run.plan.graph["nodes"] if item["id"] == "wait_reports"
    )["join"] == "all_settled"
    assert result.run.plan.graph["metadata"]["planning_strategy"] == "sop_compiled"


def test_start_supports_selected_and_role_filtered_participants(
    tmp_path: object,
) -> None:
    selected_request = start_request()
    selected_request.idempotency_key = "selected-participants"
    selected_request.parameters.participant_scope = "selected_agents"
    selected_request.parameters.participant_ids = ["agent-research"]
    selected = service(tmp_path).start(selected_request).run
    assert [item.member_id for item in selected.participants] == ["agent-research"]
    assert selected.coordinator_agent_id == "agent-research"
    assert any(
        item.member_id == "agent-coordinator" and item.reason == "not_selected"
        for item in selected.excluded_members
    )

    role_request = start_request()
    role_request.idempotency_key = "role-filtered-participants"
    role_request.parameters.participant_scope = "role_filtered_agents"
    role_request.parameters.participant_roles = ["delivery_coordinator"]
    role_service = ScenarioService(
        store=ScenarioStore(
            getattr(tmp_path, "__truediv__")("role-filtered-scenarios.db"),
        ),
    )
    role_filtered = role_service.start(role_request).run
    assert [item.member_id for item in role_filtered.participants] == [
        "agent-coordinator",
    ]

    project_request = start_request()
    project_request.idempotency_key = "project-participants"
    project_request.parameters.participant_scope = "project_agents"
    project_request.group_members.append(type(project_request.group_members[1]).model_validate({
        "id": "agent-global",
        "displayName": "GlobalAgent",
        "actorType": "agent",
        "metadata": {"execution": {"backend": "hermes"}},
    }))
    project_service = ScenarioService(
        store=ScenarioStore(
            getattr(tmp_path, "__truediv__")("project-participants.db"),
        ),
    )
    project_filtered = project_service.start(project_request).run
    assert [item.member_id for item in project_filtered.participants] == [
        "agent-coordinator",
        "agent-research",
    ]
    assert any(
        item.member_id == "agent-global"
        and item.reason == "project_membership_not_declared"
        for item in project_filtered.excluded_members
    )


def test_start_is_idempotent_but_rejects_changed_payload(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    first = scenario_service.start(start_request())
    replay = scenario_service.start(start_request())

    assert replay.duplicate is True
    assert replay.run.id == first.run.id
    assert replay.emitted_command_ids == first.emitted_command_ids

    changed = start_request(project_id="project-b")
    with pytest.raises(ScenarioConflictError, match="different request"):
        scenario_service.start(changed)


def test_only_authorized_humans_can_start_runs(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    with pytest.raises(ScenarioAuthorizationError):
        scenario_service.start(start_request(requester_authorized=False))


def test_full_report_synthesis_and_publish_lifecycle(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    started = scenario_service.start(start_request())
    run_id = started.run.id
    commands = report_commands(scenario_service, run_id)

    after_first = scenario_service.record_participant_result(
        run_id,
        report_result(commands["agent-coordinator"], "agent-coordinator"),
    )
    assert after_first.status == "collecting"

    after_second = scenario_service.record_participant_result(
        run_id,
        report_result(
            commands["agent-research"],
            "agent-research",
            no_activity=True,
            offset_seconds=80,
        ),
    )
    assert after_second.status == "synthesizing"
    assert after_second.completion_mode == "full"
    replayed_first = scenario_service.record_participant_result(
        run_id,
        report_result(commands["agent-coordinator"], "agent-coordinator"),
    )
    assert replayed_first.status == "synthesizing"
    synthesis = scenario_service.store.list_commands(
        run_id=run_id,
        event_type="gm.scenario.synthesis.requested",
    )
    assert len(synthesis) == 1
    assert len(synthesis[0].payload["reports"]) == 2
    assert synthesis[0].payload["followupTaskPolicy"] == "require_human_confirmation"

    synthesized = scenario_service.record_synthesis_result(
        run_id,
        SynthesisResultRequest.model_validate({
            "commandId": synthesis[0].id,
            "summaryMarkdown": "## A 项目晨会\n\n进展正常。",
            "followupSuggestions": ["建议确认一个风险项"],
            "occurredAt": (BASE_TIME + timedelta(seconds=90)).isoformat(),
        }),
    )
    assert synthesized.status == "publishing"
    publish = scenario_service.store.list_commands(
        run_id=run_id,
        event_type="gm.scenario.publish.requested",
    )
    assert len(publish) == 1
    assert publish[0].payload["createFollowupTasks"] is False

    completed = scenario_service.record_publish_result(
        run_id,
        PublishResultRequest.model_validate({
            "commandId": publish[0].id,
            "success": True,
            "externalMessageIds": ["im-msg-1", "im-msg-2"],
            "occurredAt": (BASE_TIME + timedelta(seconds=100)).isoformat(),
        }),
    )
    assert completed.status == "completed"
    assert completed.external_message_ids == ["im-msg-1", "im-msg-2"]


def test_timeout_allows_partial_synthesis_at_threshold(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    started = scenario_service.start(start_request(minimum_success_ratio=0.5))
    run_id = started.run.id
    commands = report_commands(scenario_service, run_id)
    scenario_service.record_participant_result(
        run_id,
        report_result(commands["agent-research"], "agent-research"),
    )

    swept = scenario_service.sweep(
        run_id,
        now=BASE_TIME + timedelta(minutes=6),
    )

    assert swept.status == "synthesizing"
    assert swept.completion_mode == "partial"
    timed_out = next(
        item for item in swept.participants if item.member_id == "agent-coordinator"
    )
    assert timed_out.status == "timed_out"


def test_timeout_blocks_when_success_ratio_is_too_low(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    started = scenario_service.start(start_request(minimum_success_ratio=0.75))
    commands = report_commands(scenario_service, started.run.id)
    scenario_service.record_participant_result(
        started.run.id,
        report_result(commands["agent-research"], "agent-research"),
    )

    swept = scenario_service.sweep(
        started.run.id,
        now=BASE_TIME + timedelta(minutes=6),
    )

    assert swept.status == "blocked"
    assert "below required" in str(swept.blocking_reason)
    assert scenario_service.store.list_commands(
        run_id=started.run.id,
        event_type="gm.scenario.synthesis.requested",
    ) == []


def test_deadline_extension_and_cancel_emit_control_commands(tmp_path: object) -> None:
    scenario_service = service(tmp_path)
    started = scenario_service.start(start_request())
    extended = scenario_service.extend_deadline(
        started.run.id,
        ExtendScenarioDeadlineRequest.model_validate({
            "eventId": "evt-extend-1",
            "actor": started.run.requester.model_dump(mode="json", by_alias=True),
            "reportDeadline": (BASE_TIME + timedelta(minutes=10)).isoformat(),
            "reason": "等待数据同步完成",
            "occurredAt": (BASE_TIME + timedelta(minutes=1)).isoformat(),
        }),
    )
    assert extended.report_deadline == BASE_TIME + timedelta(minutes=10)

    cancelled = scenario_service.cancel(
        started.run.id,
        CancelScenarioRunRequest.model_validate({
            "eventId": "evt-cancel-1",
            "actor": started.run.requester.model_dump(mode="json", by_alias=True),
            "reason": "主持人取消",
            "occurredAt": (BASE_TIME + timedelta(minutes=2)).isoformat(),
        }),
    )
    assert cancelled.status == "cancelled"
    assert scenario_service.store.list_commands(
        run_id=started.run.id,
        event_type="gm.scenario.run.cancel-requested",
    )


def test_no_activity_contract_rejects_contradictory_activity() -> None:
    with pytest.raises(ValidationError, match="noActivity reports"):
        ParticipantResultRequest.model_validate({
            "commandId": "cmd-1",
            "participantId": "agent-1",
            "status": "no_activity",
            "report": {
                "noActivity": True,
                "completed": ["不应存在"],
            },
        })


def test_run_and_outbox_survive_store_reopen(tmp_path: object) -> None:
    database_path = getattr(tmp_path, "__truediv__")("scenario-reopen.db")
    first_store = ScenarioStore(database_path)
    first_service = ScenarioService(store=first_store)
    started = first_service.start(start_request())
    first_store.close()

    reopened = ScenarioStore(database_path)
    restored = reopened.require_run(started.run.id)
    commands = reopened.list_commands(run_id=started.run.id)

    assert restored.plan.graph_sha256 == started.run.plan.graph_sha256
    assert restored.sop_sha256 == started.run.sop_sha256
    assert len(commands) == 2
    reopened.close()
