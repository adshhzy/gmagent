from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator


ScenarioAction = Literal[
    "start",
    "cancel",
    "extend_deadline",
    "status_query",
]
ScenarioRunStatus = Literal[
    "collecting",
    "synthesizing",
    "awaiting_approval",
    "publishing",
    "completed",
    "partial_completed",
    "blocked",
    "failed",
    "cancelled",
    "rejected",
]
ScenarioExecutionStatus = Literal[
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "blocked",
]
ParticipantStatus = Literal[
    "pending",
    "reported",
    "no_activity",
    "failed",
    "timed_out",
    "skipped",
]
PresentationMode = Literal[
    "individual_then_summary",
    "summary_only",
]
ApprovalMode = Literal["none", "before_publish"]
ParticipantScope = Literal[
    "all_active_group_agents",
    "project_agents",
    "selected_agents",
    "role_filtered_agents",
]
ScenarioType = Literal[
    "meeting.daily_standup",
    "report.daily_project_status",
    "report.weekly_project_status",
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalized_strings(values: list[str]) -> list[str]:
    return list(dict.fromkeys(
        str(value).strip()
        for value in values
        if str(value).strip()
    ))


class ScenarioActor(BaseModel):
    id: str = Field(min_length=1)
    display_name: str = Field(min_length=1, alias="displayName")
    actor_type: Literal["human", "agent", "system"] = Field(
        default="human",
        alias="actorType",
    )
    roles: list[str] = Field(default_factory=list)
    decision_authority: bool = Field(default=False, alias="decisionAuthority")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("roles")
    @classmethod
    def unique_roles(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class ScenarioGroupMember(BaseModel):
    id: str = Field(min_length=1)
    display_name: str = Field(min_length=1, alias="displayName")
    actor_type: Literal["human", "agent", "system"] = Field(
        default="human",
        alias="actorType",
    )
    roles: list[str] = Field(default_factory=list)
    enabled: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "allow"}


class ProjectReference(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    raw: str | None = None

    model_config = {"extra": "forbid"}


class ScenarioTimeWindow(BaseModel):
    start: datetime
    end: datetime
    timezone_name: str = Field(alias="timezone")
    raw: str | None = None

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_window(self) -> "ScenarioTimeWindow":
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("time window start/end must be timezone-aware")
        if self.end <= self.start:
            raise ValueError("time window end must be after start")
        try:
            ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {self.timezone_name}") from exc
        return self


class DailyStandupParameters(BaseModel):
    project: ProjectReference
    time_window: ScenarioTimeWindow = Field(alias="timeWindow")
    participant_scope: ParticipantScope = Field(
        default="all_active_group_agents",
        alias="participantScope",
    )
    participant_ids: list[str] = Field(
        default_factory=list,
        alias="participantIds",
    )
    participant_roles: list[str] = Field(
        default_factory=list,
        alias="participantRoles",
    )
    excluded_participant_ids: list[str] = Field(
        default_factory=list,
        alias="excludedParticipantIds",
    )
    report_deadline: datetime | None = Field(default=None, alias="reportDeadline")
    report_timeout_seconds: int = Field(
        default=300,
        ge=30,
        le=86_400,
        alias="reportTimeoutSeconds",
    )
    minimum_success_ratio: float = Field(
        default=0.6,
        ge=0,
        le=1,
        alias="minimumSuccessRatio",
    )
    presentation_mode: PresentationMode = Field(
        default="individual_then_summary",
        alias="presentationMode",
    )
    report_min_chars: int = Field(
        default=60,
        ge=1,
        le=2_000,
        alias="reportMinChars",
    )
    report_max_chars: int = Field(
        default=300,
        ge=20,
        le=2_000,
        alias="reportMaxChars",
    )
    coordinator_agent_id: str | None = Field(
        default=None,
        alias="coordinatorAgentId",
    )
    publish_summary: bool = Field(default=True, alias="publishSummary")
    approval_mode: ApprovalMode = Field(default="none", alias="approvalMode")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("report_deadline")
    @classmethod
    def validate_report_deadline(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("report deadline must be timezone-aware")
        return value

    @model_validator(mode="after")
    def validate_report_length_range(self) -> "DailyStandupParameters":
        if self.report_min_chars > self.report_max_chars:
            raise ValueError("reportMinChars cannot exceed reportMaxChars")
        self.participant_ids = _normalized_strings(self.participant_ids)
        self.participant_roles = _normalized_strings(self.participant_roles)
        self.excluded_participant_ids = _normalized_strings(
            self.excluded_participant_ids,
        )
        if self.participant_scope == "selected_agents" and not self.participant_ids:
            raise ValueError("selected_agents requires participantIds")
        if (
            self.participant_scope == "role_filtered_agents"
            and not self.participant_roles
        ):
            raise ValueError("role_filtered_agents requires participantRoles")
        overlap = set(self.participant_ids).intersection(self.excluded_participant_ids)
        if overlap:
            raise ValueError(
                "participantIds and excludedParticipantIds overlap: "
                + ", ".join(sorted(overlap)),
            )
        return self


class StartScenarioRunRequest(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(min_length=1, alias="eventId")
    tenant_id: str = Field(default="default", min_length=1, alias="tenantId")
    group_key: str = Field(min_length=1, alias="groupKey")
    source_message_id: str = Field(min_length=1, alias="sourceMessageId")
    requester: ScenarioActor
    scenario_type: ScenarioType = Field(alias="scenarioType")
    action: Literal["start"] = "start"
    parameters: DailyStandupParameters
    group_members: list[ScenarioGroupMember] = Field(alias="groupMembers")
    idempotency_key: str | None = Field(default=None, alias="idempotencyKey")
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")
    trigger_source: Literal["human", "schedule"] = Field(
        default="human",
        alias="triggerSource",
    )
    schedule_id: str | None = Field(default=None, alias="scheduleId")
    scheduled_for: datetime | None = Field(default=None, alias="scheduledFor")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("occurred_at")
    @classmethod
    def validate_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurredAt must be timezone-aware")
        return value

    @model_validator(mode="after")
    def validate_trigger_source(self) -> "StartScenarioRunRequest":
        if self.trigger_source == "schedule":
            if not self.schedule_id or self.scheduled_for is None:
                raise ValueError("scheduled triggers require scheduleId and scheduledFor")
        elif self.schedule_id is not None or self.scheduled_for is not None:
            raise ValueError("human triggers cannot carry schedule fields")
        if self.scheduled_for is not None and self.scheduled_for.tzinfo is None:
            raise ValueError("scheduledFor must be timezone-aware")
        return self


class ParticipantExclusion(BaseModel):
    member_id: str = Field(alias="memberId")
    display_name: str = Field(alias="displayName")
    reason: str

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioParticipant(BaseModel):
    member_id: str = Field(alias="memberId")
    display_name: str = Field(alias="displayName")
    roles: list[str] = Field(default_factory=list)
    execution: dict[str, Any]
    status: ParticipantStatus = "pending"
    report: dict[str, Any] | None = None
    error: str | None = None
    responded_at: datetime | None = Field(default=None, alias="respondedAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class StandupReport(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    no_activity: bool = Field(default=False, alias="noActivity")
    completed: list[str] = Field(default_factory=list)
    in_progress: list[str] = Field(default_factory=list, alias="inProgress")
    next_actions: list[str] = Field(default_factory=list, alias="nextActions")
    blockers: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    decisions_needed: list[str] = Field(default_factory=list, alias="decisionsNeeded")
    metrics: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list, alias="evidenceRefs")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def enforce_no_activity_shape(self) -> "StandupReport":
        activity = [
            *self.completed,
            *self.in_progress,
            *self.next_actions,
            *self.blockers,
            *self.risks,
            *self.decisions_needed,
            *self.metrics,
        ]
        if self.no_activity and activity:
            raise ValueError("noActivity reports cannot contain activity items")
        if not self.no_activity and not activity:
            raise ValueError("report must contain activity or set noActivity=true")
        return self


class ParticipantResultRequest(BaseModel):
    command_id: str = Field(min_length=1, alias="commandId")
    participant_id: str = Field(min_length=1, alias="participantId")
    status: Literal["reported", "no_activity", "failed"]
    report: StandupReport | None = None
    error: str | None = None
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_result(self) -> "ParticipantResultRequest":
        if self.status == "failed":
            if not self.error:
                raise ValueError("failed participant results require error")
            if self.report is not None:
                raise ValueError("failed participant results cannot include report")
        else:
            if self.report is None:
                raise ValueError("successful participant results require report")
            if self.status == "no_activity" and not self.report.no_activity:
                raise ValueError("no_activity status requires report.noActivity=true")
            if self.status == "reported" and self.report.no_activity:
                raise ValueError("reported status cannot use report.noActivity=true")
        return self


class SynthesisResultRequest(BaseModel):
    command_id: str = Field(min_length=1, alias="commandId")
    summary_markdown: str = Field(min_length=1, alias="summaryMarkdown")
    followup_suggestions: list[str] = Field(
        default_factory=list,
        alias="followupSuggestions",
    )
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class PublishResultRequest(BaseModel):
    command_id: str = Field(min_length=1, alias="commandId")
    success: bool
    external_message_ids: list[str] = Field(
        default_factory=list,
        alias="externalMessageIds",
    )
    error: str | None = None
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_publish_result(self) -> "PublishResultRequest":
        if not self.success and not self.error:
            raise ValueError("failed publish results require error")
        return self


class CancelScenarioRunRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    actor: ScenarioActor
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ExtendScenarioDeadlineRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    actor: ScenarioActor
    report_deadline: datetime = Field(alias="reportDeadline")
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_deadline(self) -> "ExtendScenarioDeadlineRequest":
        if self.report_deadline.tzinfo is None:
            raise ValueError("reportDeadline must be timezone-aware")
        if self.occurred_at.tzinfo is None:
            raise ValueError("occurredAt must be timezone-aware")
        if self.report_deadline <= self.occurred_at:
            raise ValueError("reportDeadline must be after occurredAt")
        return self


class AmendScenarioRunRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    actor: ScenarioActor
    expected_revision: int = Field(ge=1, alias="expectedRevision")
    minimum_success_ratio: float | None = Field(
        default=None,
        ge=0,
        le=1,
        alias="minimumSuccessRatio",
    )
    presentation_mode: PresentationMode | None = Field(
        default=None,
        alias="presentationMode",
    )
    publish_summary: bool | None = Field(default=None, alias="publishSummary")
    approval_mode: ApprovalMode | None = Field(default=None, alias="approvalMode")
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_patch(self) -> "AmendScenarioRunRequest":
        mutable = {
            "minimum_success_ratio",
            "presentation_mode",
            "publish_summary",
            "approval_mode",
        }
        if not mutable.intersection(self.model_fields_set):
            raise ValueError("amendment must change at least one mutable field")
        if self.occurred_at.tzinfo is None:
            raise ValueError("occurredAt must be timezone-aware")
        return self


class ApprovalDecisionRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    command_id: str = Field(min_length=1, alias="commandId")
    actor: ScenarioActor
    decision: Literal["approve", "reject"]
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class SweepScenarioRunRequest(BaseModel):
    now: datetime = Field(default_factory=utc_now)
    force: bool = False

    model_config = {"extra": "forbid"}

    @field_validator("now")
    @classmethod
    def validate_now(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return value


class ScenarioPlan(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    id: str
    scenario_run_id: str = Field(alias="scenarioRunId")
    scenario_type: str = Field(alias="scenarioType")
    sop_id: str = Field(alias="sopId")
    sop_version: str = Field(alias="sopVersion")
    sop_sha256: str = Field(alias="sopSha256")
    graph: dict[str, Any]
    graph_sha256: str = Field(alias="graphSha256")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioExecutionEventRequest(BaseModel):
    """Idempotent projection of one persistent execution snapshot."""

    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(min_length=1, alias="eventId")
    group: dict[str, Any] = Field(default_factory=dict)
    scenario_run_id: str = Field(min_length=1, alias="scenarioRunId")
    execution_id: str = Field(min_length=1, alias="executionId")
    status: ScenarioExecutionStatus
    progress: float | None = Field(default=None, ge=0, le=1)
    result: dict[str, Any] | None = None
    node_results: dict[str, Any] = Field(default_factory=dict, alias="nodeResults")
    error: str | None = None
    actor: str = "task-execution-dispatcher"
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("occurred_at")
    @classmethod
    def validate_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurredAt must be timezone-aware")
        return value


class ScenarioRun(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    id: str
    idempotency_key: str = Field(alias="idempotencyKey")
    request_sha256: str = Field(alias="requestSha256")
    event_id: str = Field(alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    group_key: str = Field(alias="groupKey")
    source_message_id: str = Field(alias="sourceMessageId")
    requester: ScenarioActor
    scenario_type: str = Field(alias="scenarioType")
    sop_id: str = Field(alias="sopId")
    sop_version: str = Field(alias="sopVersion")
    sop_sha256: str = Field(alias="sopSha256")
    status: ScenarioRunStatus
    parameters: DailyStandupParameters
    participants: list[ScenarioParticipant]
    excluded_members: list[ParticipantExclusion] = Field(
        default_factory=list,
        alias="excludedMembers",
    )
    coordinator_agent_id: str = Field(alias="coordinatorAgentId")
    report_deadline: datetime = Field(alias="reportDeadline")
    minimum_success_ratio: float = Field(alias="minimumSuccessRatio")
    approval_mode: ApprovalMode = Field(default="none", alias="approvalMode")
    approval_decision: Literal["approve", "reject"] | None = Field(
        default=None,
        alias="approvalDecision",
    )
    approved_by: str | None = Field(default=None, alias="approvedBy")
    approval_reason: str | None = Field(default=None, alias="approvalReason")
    trigger_source: Literal["human", "schedule"] = Field(
        default="human",
        alias="triggerSource",
    )
    schedule_id: str | None = Field(default=None, alias="scheduleId")
    scheduled_for: datetime | None = Field(default=None, alias="scheduledFor")
    completion_mode: Literal["full", "partial"] | None = Field(
        default=None,
        alias="completionMode",
    )
    plan: ScenarioPlan
    summary_markdown: str | None = Field(default=None, alias="summaryMarkdown")
    followup_suggestions: list[str] = Field(
        default_factory=list,
        alias="followupSuggestions",
    )
    external_message_ids: list[str] = Field(
        default_factory=list,
        alias="externalMessageIds",
    )
    publication_outbox_ids: list[str] = Field(
        default_factory=list,
        alias="publicationOutboxIds",
    )
    blocking_reason: str | None = Field(default=None, alias="blockingReason")
    execution_id: str | None = Field(default=None, alias="executionId")
    superseded_execution_ids: list[str] = Field(
        default_factory=list,
        alias="supersededExecutionIds",
    )
    execution_status: ScenarioExecutionStatus | None = Field(
        default=None,
        alias="executionStatus",
    )
    execution_progress: float | None = Field(
        default=None,
        ge=0,
        le=1,
        alias="executionProgress",
    )
    execution_dispatch_id: str | None = Field(
        default=None,
        alias="executionDispatchId",
    )
    execution_started_at: datetime | None = Field(
        default=None,
        alias="executionStartedAt",
    )
    execution_completed_at: datetime | None = Field(
        default=None,
        alias="executionCompletedAt",
    )
    last_execution_event_id: str | None = Field(
        default=None,
        alias="lastExecutionEventId",
    )
    last_execution_event_at: datetime | None = Field(
        default=None,
        alias="lastExecutionEventAt",
    )
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    revision: int = Field(default=1, ge=1)

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioOutboxCommand(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    id: str
    run_id: str = Field(alias="runId")
    event_type: str = Field(alias="eventType")
    dedupe_key: str = Field(alias="dedupeKey")
    payload: dict[str, Any]
    status: Literal["pending", "acknowledged"] = "pending"
    created_at: datetime = Field(default_factory=utc_now, alias="createdAt")
    acknowledged_at: datetime | None = Field(default=None, alias="acknowledgedAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class StartScenarioRunResponse(BaseModel):
    duplicate: bool = False
    run: ScenarioRun
    emitted_command_ids: list[str] = Field(alias="emittedCommandIds")
    execution_dispatch_outbox_id: str | None = Field(
        default=None,
        alias="executionDispatchOutboxId",
    )
    execution_plan: ScenarioPlan | None = Field(
        default=None,
        alias="executionPlan",
    )

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScheduledStatusParameters(BaseModel):
    project: ProjectReference
    participant_scope: ParticipantScope = Field(
        default="all_active_group_agents",
        alias="participantScope",
    )
    participant_ids: list[str] = Field(
        default_factory=list,
        alias="participantIds",
    )
    participant_roles: list[str] = Field(
        default_factory=list,
        alias="participantRoles",
    )
    excluded_participant_ids: list[str] = Field(
        default_factory=list,
        alias="excludedParticipantIds",
    )
    report_timeout_seconds: int = Field(
        default=300,
        ge=30,
        le=86_400,
        alias="reportTimeoutSeconds",
    )
    minimum_success_ratio: float = Field(
        default=0.6,
        ge=0,
        le=1,
        alias="minimumSuccessRatio",
    )
    presentation_mode: PresentationMode = Field(
        default="summary_only",
        alias="presentationMode",
    )
    report_min_chars: int = Field(
        default=60,
        ge=1,
        le=2_000,
        alias="reportMinChars",
    )
    report_max_chars: int = Field(
        default=300,
        ge=20,
        le=2_000,
        alias="reportMaxChars",
    )
    coordinator_agent_id: str | None = Field(
        default=None,
        alias="coordinatorAgentId",
    )
    publish_summary: bool = Field(default=True, alias="publishSummary")
    approval_mode: ApprovalMode = Field(default="none", alias="approvalMode")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_report_length_range(self) -> "ScheduledStatusParameters":
        if self.report_min_chars > self.report_max_chars:
            raise ValueError("reportMinChars cannot exceed reportMaxChars")
        self.participant_ids = _normalized_strings(self.participant_ids)
        self.participant_roles = _normalized_strings(self.participant_roles)
        self.excluded_participant_ids = _normalized_strings(
            self.excluded_participant_ids,
        )
        if self.participant_scope == "selected_agents" and not self.participant_ids:
            raise ValueError("selected_agents requires participantIds")
        if (
            self.participant_scope == "role_filtered_agents"
            and not self.participant_roles
        ):
            raise ValueError("role_filtered_agents requires participantRoles")
        overlap = set(self.participant_ids).intersection(self.excluded_participant_ids)
        if overlap:
            raise ValueError(
                "participantIds and excludedParticipantIds overlap: "
                + ", ".join(sorted(overlap)),
            )
        return self


class ScenarioRecurrence(BaseModel):
    cadence: Literal["daily", "business_daily", "weekly"]
    local_time: str = Field(alias="localTime", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timezone_name: str = Field(alias="timezone")
    days_of_week: list[int] = Field(default_factory=list, alias="daysOfWeek")
    window_policy: Literal[
        "previous_calendar_day",
        "previous_business_day",
        "previous_calendar_week",
    ] = Field(alias="windowPolicy")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_recurrence(self) -> "ScenarioRecurrence":
        try:
            ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {self.timezone_name}") from exc
        self.days_of_week = sorted(set(self.days_of_week))
        if any(day < 0 or day > 6 for day in self.days_of_week):
            raise ValueError("daysOfWeek values must be between 0 and 6")
        if self.cadence in {"daily", "business_daily"} and self.days_of_week:
            raise ValueError("daily recurrence cannot set daysOfWeek")
        if self.cadence == "weekly" and not self.days_of_week:
            raise ValueError("weekly recurrence requires daysOfWeek")
        return self


class CreateScenarioScheduleRequest(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(min_length=1, alias="eventId")
    tenant_id: str = Field(default="default", min_length=1, alias="tenantId")
    group_key: str = Field(min_length=1, alias="groupKey")
    requester: ScenarioActor
    scenario_type: ScenarioType = Field(alias="scenarioType")
    parameters: ScheduledStatusParameters
    recurrence: ScenarioRecurrence
    group_members: list[ScenarioGroupMember] = Field(alias="groupMembers")
    idempotency_key: str | None = Field(default=None, alias="idempotencyKey")
    starts_at: datetime | None = Field(default=None, alias="startsAt")
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_schedule(self) -> "CreateScenarioScheduleRequest":
        for value, name in (
            (self.starts_at, "startsAt"),
            (self.ends_at, "endsAt"),
            (self.occurred_at, "occurredAt"),
        ):
            if value is not None and value.tzinfo is None:
                raise ValueError(f"{name} must be timezone-aware")
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("endsAt must be after startsAt")
        if self.scenario_type == "report.weekly_project_status":
            if self.recurrence.cadence != "weekly":
                raise ValueError("weekly project status requires weekly recurrence")
            if self.recurrence.window_policy != "previous_calendar_week":
                raise ValueError("weekly project status requires previous_calendar_week")
        if self.scenario_type != "report.weekly_project_status":
            if self.recurrence.cadence not in {"daily", "business_daily"}:
                raise ValueError("daily scenarios require daily recurrence")
            expected_window = (
                "previous_business_day"
                if self.recurrence.cadence == "business_daily"
                else "previous_calendar_day"
            )
            if self.recurrence.window_policy != expected_window:
                raise ValueError(
                    f"{self.recurrence.cadence} scenarios require {expected_window}",
                )
        return self


class ScenarioSchedule(BaseModel):
    schema_version: Literal["1.0"] = Field(default="1.0", alias="schemaVersion")
    id: str
    idempotency_key: str = Field(alias="idempotencyKey")
    request_sha256: str = Field(alias="requestSha256")
    tenant_id: str = Field(alias="tenantId")
    group_key: str = Field(alias="groupKey")
    requester: ScenarioActor
    scenario_type: ScenarioType = Field(alias="scenarioType")
    parameters: ScheduledStatusParameters
    recurrence: ScenarioRecurrence
    group_members: list[ScenarioGroupMember] = Field(alias="groupMembers")
    status: Literal["active", "paused", "cancelled", "expired"] = "active"
    next_fire_at: datetime | None = Field(alias="nextFireAt")
    last_fire_at: datetime | None = Field(default=None, alias="lastFireAt")
    last_run_id: str | None = Field(default=None, alias="lastRunId")
    starts_at: datetime | None = Field(default=None, alias="startsAt")
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    revision: int = Field(default=1, ge=1)

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioScheduleControlRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    actor: ScenarioActor
    action: Literal["pause", "resume", "cancel"]
    expected_revision: int = Field(ge=1, alias="expectedRevision")
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioSchedulerTickRequest(BaseModel):
    now: datetime = Field(default_factory=utc_now)
    limit: int = Field(default=100, ge=1, le=500)

    model_config = {"extra": "forbid"}


class ScenarioDefinitionValidationRequest(BaseModel):
    definition: dict[str, Any]

    model_config = {"extra": "forbid"}


class InstallScenarioDefinitionRequest(BaseModel):
    definition: dict[str, Any]
    actor: ScenarioActor
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class DeployScenarioDefinitionRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    group_key: str | None = Field(default=None, alias="groupKey")
    scenario_type: ScenarioType = Field(alias="scenarioType")
    version: str = Field(min_length=1)
    mode: Literal["active", "canary"]
    canary_percent: int = Field(default=0, ge=0, le=100, alias="canaryPercent")
    actor: ScenarioActor
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def validate_deployment(self) -> "DeployScenarioDefinitionRequest":
        if self.mode == "canary" and not 1 <= self.canary_percent <= 100:
            raise ValueError("canary mode requires canaryPercent between 1 and 100")
        if self.mode == "active" and self.canary_percent != 0:
            raise ValueError("active mode cannot set canaryPercent")
        return self


class RollbackScenarioDefinitionRequest(BaseModel):
    event_id: str = Field(min_length=1, alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    group_key: str | None = Field(default=None, alias="groupKey")
    scenario_type: ScenarioType = Field(alias="scenarioType")
    target_version: str = Field(min_length=1, alias="targetVersion")
    actor: ScenarioActor
    reason: str = Field(min_length=1)
    occurred_at: datetime = Field(default_factory=utc_now, alias="occurredAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioDefinitionRecord(BaseModel):
    scenario_type: str = Field(alias="scenarioType")
    version: str
    sha256: str
    deployment_status: Literal["draft", "canary", "active", "retired"] = Field(
        default="draft",
        alias="deploymentStatus",
    )
    definition: dict[str, Any]
    installed_by: str = Field(alias="installedBy")
    installed_at: datetime = Field(alias="installedAt")

    model_config = {"populate_by_name": True, "extra": "forbid"}


class ScenarioScopeBinding(BaseModel):
    id: str
    tenant_id: str = Field(alias="tenantId")
    group_key: str | None = Field(default=None, alias="groupKey")
    scenario_type: str = Field(alias="scenarioType")
    active_version: str = Field(alias="activeVersion")
    canary_version: str | None = Field(default=None, alias="canaryVersion")
    canary_percent: int = Field(default=0, ge=0, le=100, alias="canaryPercent")
    previous_active_version: str | None = Field(
        default=None,
        alias="previousActiveVersion",
    )
    updated_by: str = Field(alias="updatedBy")
    updated_at: datetime = Field(alias="updatedAt")
    revision: int = Field(default=1, ge=1)

    model_config = {"populate_by_name": True, "extra": "forbid"}
