from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gmagent.scenarios.contracts import (
    AmendScenarioRunRequest,
    ApprovalDecisionRequest,
    CreateScenarioScheduleRequest,
    DeployScenarioDefinitionRequest,
    InstallScenarioDefinitionRequest,
    RollbackScenarioDefinitionRequest,
    ScenarioScheduleControlRequest,
    StartScenarioRunRequest,
    SynthesisResultRequest,
)
from gmagent.scenarios.errors import ScenarioBindingError, ScenarioConflictError
from gmagent.scenarios.scheduler import ScenarioScheduler
from gmagent.scenarios.service import ScenarioService
from gmagent.scenarios.store import ScenarioStore
from tests.test_scenario_service import (
    BASE_TIME,
    report_commands,
    report_result,
    start_request,
)


def scenario_service(tmp_path: object) -> ScenarioService:
    return ScenarioService(
        store=ScenarioStore(getattr(tmp_path, "__truediv__")("phase-two.db")),
    )


def admin_actor() -> dict[str, object]:
    return {
        "id": "user-scenario-admin",
        "displayName": "场景管理员",
        "actorType": "human",
        "roles": ["scenario_admin"],
        "decisionAuthority": True,
    }


def complete_collection(service: ScenarioService, run_id: str) -> str:
    commands = report_commands(service, run_id)
    for index, (participant_id, command_id) in enumerate(commands.items(), start=1):
        service.record_participant_result(
            run_id,
            report_result(
                command_id,
                participant_id,
                offset_seconds=30 + index,
            ),
        )
    synthesis = service.store.list_commands(
        run_id=run_id,
        event_type="gm.scenario.synthesis.requested",
    )
    assert len(synthesis) == 1
    return synthesis[0].id


def schedule_request(
    *,
    scenario_type: str = "meeting.daily_standup",
    cadence: str = "daily",
    window_policy: str = "previous_calendar_day",
    days_of_week: list[int] | None = None,
    occurred_at: str = "2026-08-16T08:00:00+08:00",
) -> CreateScenarioScheduleRequest:
    base = start_request()
    return CreateScenarioScheduleRequest.model_validate({
        "eventId": f"schedule-{scenario_type}",
        "tenantId": "tenant-a",
        "groupKey": base.group_key,
        "requester": base.requester.model_dump(mode="json", by_alias=True),
        "scenarioType": scenario_type,
        "parameters": {
            "project": base.parameters.project.model_dump(mode="json", by_alias=True),
        },
        "recurrence": {
            "cadence": cadence,
            "localTime": "09:00",
            "timezone": "Asia/Shanghai",
            "daysOfWeek": days_of_week or [],
            "windowPolicy": window_policy,
        },
        "groupMembers": [
            item.model_dump(mode="json", by_alias=True)
            for item in base.group_members
        ],
        "occurredAt": occurred_at,
    })


def install_version(
    service: ScenarioService,
    *,
    version: str,
    title: str,
) -> None:
    definition = service.registry.get("meeting.daily_standup", "1.0.0").canonical_payload()
    definition["version"] = version
    definition["title"] = title
    service.definition_manager.install(InstallScenarioDefinitionRequest.model_validate({
        "definition": definition,
        "actor": admin_actor(),
        "occurredAt": BASE_TIME.isoformat(),
    }))


def test_running_collection_can_be_safely_amended_with_revision_guard(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    started = service.start(start_request())
    previous_sha = started.run.plan.graph_sha256

    amended = service.amend(
        started.run.id,
        AmendScenarioRunRequest.model_validate({
            "eventId": "amend-1",
            "actor": started.run.requester.model_dump(mode="json", by_alias=True),
            "expectedRevision": started.run.revision,
            "minimumSuccessRatio": 0.5,
            "presentationMode": "summary_only",
            "approvalMode": "before_publish",
            "reason": "晨会改为先审后发",
            "occurredAt": (BASE_TIME + timedelta(seconds=10)).isoformat(),
        }),
    )

    assert amended.revision == 2
    assert amended.minimum_success_ratio == 0.5
    assert amended.approval_mode == "before_publish"
    assert amended.plan.graph_sha256 != previous_sha
    approval = next(
        item for item in amended.plan.graph["nodes"] if item["id"] == "approve_publish"
    )
    publish = next(item for item in amended.plan.graph["nodes"] if item["id"] == "publish")
    assert approval["enabled"] is True
    assert publish["deps"] == ["approve_publish"]
    assert service.store.list_commands(
        run_id=amended.id,
        event_type="gm.scenario.run.amended",
    )

    with pytest.raises(ScenarioConflictError, match="expected run revision"):
        service.amend(
            started.run.id,
            AmendScenarioRunRequest.model_validate({
                "eventId": "amend-stale",
                "actor": started.run.requester.model_dump(mode="json", by_alias=True),
                "expectedRevision": 1,
                "publishSummary": False,
                "reason": "stale",
                "occurredAt": (BASE_TIME + timedelta(seconds=11)).isoformat(),
            }),
        )


def test_human_approval_gate_prevents_publish_until_approved(tmp_path: object) -> None:
    service = scenario_service(tmp_path)
    request = start_request()
    request.parameters.approval_mode = "before_publish"
    started = service.start(request)
    synthesis_id = complete_collection(service, started.run.id)

    synthesized = service.record_synthesis_result(
        started.run.id,
        SynthesisResultRequest.model_validate({
            "commandId": synthesis_id,
            "summaryMarkdown": "需要审批的晨会总结",
            "occurredAt": (BASE_TIME + timedelta(seconds=90)).isoformat(),
        }),
    )
    assert synthesized.status == "awaiting_approval"
    assert service.store.list_commands(
        run_id=started.run.id,
        event_type="gm.scenario.publish.requested",
    ) == []
    approvals = service.store.list_commands(
        run_id=started.run.id,
        event_type="gm.scenario.approval.requested",
    )

    approved = service.record_approval_decision(
        started.run.id,
        ApprovalDecisionRequest.model_validate({
            "eventId": "approve-1",
            "commandId": approvals[0].id,
            "actor": started.run.requester.model_dump(mode="json", by_alias=True),
            "decision": "approve",
            "reason": "内容准确，可以发布",
            "occurredAt": (BASE_TIME + timedelta(seconds=100)).isoformat(),
        }),
    )
    assert approved.status == "publishing"
    assert approved.approval_decision == "approve"
    assert service.store.list_commands(
        run_id=started.run.id,
        event_type="gm.scenario.publish.requested",
    )


def test_weekly_report_uses_sop_default_human_approval(tmp_path: object) -> None:
    service = scenario_service(tmp_path)
    payload = start_request().model_dump(mode="json", by_alias=True)
    payload["scenarioType"] = "report.weekly_project_status"
    payload["parameters"].pop("minimumSuccessRatio")
    payload["parameters"].pop("presentationMode")
    payload["parameters"].pop("approvalMode")
    request = StartScenarioRunRequest.model_validate(payload)

    started = service.start(request)

    assert started.run.sop_id == "report.weekly_project_status"
    assert started.run.approval_mode == "before_publish"
    assert started.run.minimum_success_ratio == 0.75
    assert started.run.parameters.presentation_mode == "summary_only"


def test_daily_schedule_fires_once_and_derives_previous_day_window(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    scheduler = ScenarioScheduler(service=service)
    schedule = scheduler.create(schedule_request())
    assert schedule.next_fire_at.isoformat() == "2026-08-16T09:00:00+08:00"

    tick = scheduler.tick(
        now=datetime(2026, 8, 16, 1, 1, tzinfo=timezone.utc),
    )

    assert tick["firedCount"] == 1
    run = service.store.require_run(str(tick["fired"][0]["runId"]))  # type: ignore[index]
    assert run.trigger_source == "schedule"
    assert run.schedule_id == schedule.id
    assert run.parameters.time_window.start.isoformat() == "2026-08-15T00:00:00+08:00"
    assert run.parameters.time_window.end.isoformat() == "2026-08-16T00:00:00+08:00"
    restored_schedule = service.store.require_schedule(schedule.id)
    assert restored_schedule.last_run_id == run.id
    assert restored_schedule.next_fire_at.isoformat() == "2026-08-17T09:00:00+08:00"


def test_schedule_occurrence_lease_prevents_duplicate_multi_runner_fire(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    scheduler = ScenarioScheduler(service=service, instance_id="runner-b")
    schedule = scheduler.create(schedule_request())
    due = datetime(2026, 8, 16, 1, 1, tzinfo=timezone.utc)
    assert service.store.claim_schedule_occurrence(
        schedule.id,
        schedule.next_fire_at,
        owner="runner-a",
        now=due,
        lease_seconds=60,
    )

    skipped = scheduler.tick(now=due)
    assert skipped["claimedCount"] == 0
    assert skipped["firedCount"] == 0

    service.store.fail_schedule_occurrence(
        schedule.id,
        schedule.next_fire_at,
        owner="runner-a",
        error="runner-a stopped",
        now=due,
    )
    retried = scheduler.tick(now=due)
    assert retried["claimedCount"] == 1
    assert retried["firedCount"] == 1


def test_schedule_refreshes_current_group_members_before_firing(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    original = schedule_request()
    current_members = [
        member.model_dump(mode="json", by_alias=True)
        for member in original.group_members
        if member.id != "agent-research"
    ]
    scheduler = ScenarioScheduler(
        service=service,
        member_resolver=lambda _tenant_id, _group_key: current_members,
        instance_id="member-refresh-runner",
    )
    scheduler.create(original)

    tick = scheduler.tick(
        now=datetime(2026, 8, 16, 1, 1, tzinfo=timezone.utc),
    )
    run = service.store.require_run(str(tick["fired"][0]["runId"]))  # type: ignore[index]
    assert tick["refreshedMemberRuns"] == 1
    assert [participant.member_id for participant in run.participants] == [
        "agent-coordinator",
    ]


def test_schedule_does_not_fall_back_to_stale_members_when_group_is_empty(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    scheduler = ScenarioScheduler(
        service=service,
        member_resolver=lambda _tenant_id, _group_key: [],
        instance_id="empty-member-refresh-runner",
    )
    scheduler.create(schedule_request())

    with pytest.raises(ScenarioBindingError, match="no eligible executable Agent"):
        scheduler.tick(
            now=datetime(2026, 8, 16, 1, 1, tzinfo=timezone.utc),
        )

    assert service.store.list_runs() == []


def test_business_day_schedule_skips_weekend_and_uses_previous_workday(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    scheduler = ScenarioScheduler(service=service)
    schedule = scheduler.create(schedule_request(
        cadence="business_daily",
        window_policy="previous_business_day",
        occurred_at="2026-08-21T10:00:00+08:00",
    ))
    assert schedule.next_fire_at.isoformat() == "2026-08-24T09:00:00+08:00"

    tick = scheduler.tick(
        now=datetime(2026, 8, 24, 1, 1, tzinfo=timezone.utc),
    )
    run = service.store.require_run(str(tick["fired"][0]["runId"]))  # type: ignore[index]
    assert run.parameters.time_window.start.isoformat() == "2026-08-21T00:00:00+08:00"
    assert run.parameters.time_window.end.isoformat() == "2026-08-22T00:00:00+08:00"


def test_weekly_schedule_derives_previous_calendar_week_and_can_pause_resume(
    tmp_path: object,
) -> None:
    service = scenario_service(tmp_path)
    scheduler = ScenarioScheduler(service=service)
    schedule = scheduler.create(schedule_request(
        scenario_type="report.weekly_project_status",
        cadence="weekly",
        window_policy="previous_calendar_week",
        days_of_week=[0],
    ))
    assert schedule.next_fire_at.isoformat() == "2026-08-17T09:00:00+08:00"

    paused = scheduler.control(
        schedule.id,
        ScenarioScheduleControlRequest.model_validate({
            "eventId": "pause-1",
            "actor": schedule.requester.model_dump(mode="json", by_alias=True),
            "action": "pause",
            "expectedRevision": schedule.revision,
            "reason": "本周暂停",
            "occurredAt": "2026-08-16T10:00:00+08:00",
        }),
    )
    assert paused.status == "paused"
    assert scheduler.tick(now=datetime(2026, 8, 17, 2, tzinfo=timezone.utc))["firedCount"] == 0

    resumed = scheduler.control(
        schedule.id,
        ScenarioScheduleControlRequest.model_validate({
            "eventId": "resume-1",
            "actor": schedule.requester.model_dump(mode="json", by_alias=True),
            "action": "resume",
            "expectedRevision": paused.revision,
            "reason": "恢复周报",
            "occurredAt": "2026-08-17T10:00:00+08:00",
        }),
    )
    assert resumed.status == "active"
    assert resumed.next_fire_at.isoformat() == "2026-08-24T09:00:00+08:00"


def test_draft_install_canary_and_rollback_are_scope_bound(tmp_path: object) -> None:
    service = scenario_service(tmp_path)
    install_version(service, version="1.1.0", title="新版项目晨会")

    before_deploy = service.start(start_request())
    assert before_deploy.run.sop_version == "1.0.0"

    binding = service.definition_manager.deploy(
        DeployScenarioDefinitionRequest.model_validate({
            "eventId": "deploy-canary-1",
            "tenantId": "default",
            "groupKey": "group-delivery",
            "scenarioType": "meeting.daily_standup",
            "version": "1.1.0",
            "mode": "canary",
            "canaryPercent": 100,
            "actor": admin_actor(),
            "occurredAt": (BASE_TIME + timedelta(minutes=1)).isoformat(),
        }),
    )
    assert binding.active_version == "1.0.0"
    assert binding.canary_version == "1.1.0"

    canary_request = start_request()
    canary_request.event_id = "evt-canary"
    canary_request.source_message_id = "msg-canary"
    canary = service.start(canary_request)
    assert canary.run.sop_version == "1.1.0"

    rolled_back = service.definition_manager.rollback(
        RollbackScenarioDefinitionRequest.model_validate({
            "eventId": "rollback-1",
            "tenantId": "default",
            "groupKey": "group-delivery",
            "scenarioType": "meeting.daily_standup",
            "targetVersion": "1.0.0",
            "actor": admin_actor(),
            "reason": "灰度回滚",
            "occurredAt": (BASE_TIME + timedelta(minutes=2)).isoformat(),
        }),
    )
    assert rolled_back.active_version == "1.0.0"
    assert rolled_back.canary_version is None

    rollback_request = start_request()
    rollback_request.event_id = "evt-after-rollback"
    rollback_request.source_message_id = "msg-after-rollback"
    after_rollback = service.start(rollback_request)
    assert after_rollback.run.sop_version == "1.0.0"


def test_group_binding_overrides_tenant_binding(tmp_path: object) -> None:
    service = scenario_service(tmp_path)
    install_version(service, version="1.1.0", title="租户晨会")
    install_version(service, version="1.2.0", title="群专属晨会")
    for group_key, version in ((None, "1.1.0"), ("group-special", "1.2.0")):
        service.definition_manager.deploy(
            DeployScenarioDefinitionRequest.model_validate({
                "eventId": f"deploy-{version}",
                "tenantId": "tenant-a",
                "groupKey": group_key,
                "scenarioType": "meeting.daily_standup",
                "version": version,
                "mode": "active",
                "actor": admin_actor(),
                "occurredAt": BASE_TIME.isoformat(),
            }),
        )

    assert service.definition_manager.match(
        "meeting.daily_standup",
        tenant_id="tenant-a",
        group_key="group-special",
        selection_key="one",
    ).version == "1.2.0"
    assert service.definition_manager.match(
        "meeting.daily_standup",
        tenant_id="tenant-a",
        group_key="group-other",
        selection_key="two",
    ).version == "1.1.0"


def test_definition_validation_rejects_unsafe_policy(tmp_path: object) -> None:
    service = scenario_service(tmp_path)
    definition = service.registry.get("meeting.daily_standup", "1.0.0").canonical_payload()
    definition["version"] = "1.1.0"
    definition["policies"]["joinPolicy"] = "all"

    validation = service.definition_manager.validate_definition(definition)
    assert validation["valid"] is False
    assert "joinPolicy=all_settled" in " ".join(validation["issues"])

    with pytest.raises(ScenarioBindingError):
        service.definition_manager.install(InstallScenarioDefinitionRequest.model_validate({
            "definition": definition,
            "actor": admin_actor(),
            "occurredAt": BASE_TIME.isoformat(),
        }))
