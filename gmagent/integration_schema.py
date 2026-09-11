from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ActorRef(BaseModel):
    id: str
    display_name: str = Field(alias="displayName")
    actor_type: Literal["human", "agent", "system"] = Field(
        default="human",
        alias="actorType",
    )
    roles: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class ConversationRef(BaseModel):
    id: str
    name: str | None = None
    conversation_type: Literal["group", "thread"] = Field(
        default="group",
        alias="conversationType",
    )
    thread_id: str | None = Field(default=None, alias="threadId")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class IMMessageContent(BaseModel):
    content_type: Literal["text", "markdown"] = Field(default="text", alias="contentType")
    text: str = ""
    mentions: list[str] = Field(default_factory=list)
    reply_to_message_id: str | None = Field(default=None, alias="replyToMessageId")
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class IMMessageEvent(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(alias="eventId")
    event_type: Literal[
        "message.created",
        "message.edited",
        "message.recalled",
    ] = Field(default="message.created", alias="eventType")
    tenant_id: str = Field(default="default", alias="tenantId")
    platform: str = "generic"
    conversation: ConversationRef
    message_id: str = Field(alias="messageId")
    sender: ActorRef
    content: IMMessageContent
    timestamp: str = Field(default_factory=utc_now_iso)
    members: list[ActorRef] = Field(default_factory=list)
    trace_id: str | None = Field(default=None, alias="traceId")
    sequence: int | None = Field(default=None, ge=0)
    message_version: int = Field(default=1, ge=1, alias="messageVersion")
    previous_message_version: int | None = Field(
        default=None,
        ge=1,
        alias="previousMessageVersion",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)
    force_mock: bool = Field(default=False, alias="forceMock")

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_identity(self) -> "IMMessageEvent":
        for label, value in (
            ("eventId", self.event_id),
            ("messageId", self.message_id),
            ("conversation.id", self.conversation.id),
            ("sender.id", self.sender.id),
        ):
            if not value.strip():
                raise ValueError(f"{label} must not be empty")
        if (
            self.event_type != "message.recalled"
            and not self.content.text.strip()
            and not self.content.attachments
        ):
            raise ValueError("content.text or attachments must not be empty")
        if (
            self.previous_message_version is not None
            and self.previous_message_version >= self.message_version
        ):
            raise ValueError("previousMessageVersion must be lower than messageVersion")
        return self


class AsyncEventReceipt(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    receipt_id: str = Field(alias="receiptId")
    event_id: str = Field(alias="eventId")
    group_key: str = Field(alias="groupKey")
    message_id: str = Field(alias="messageId")
    message_version: int = Field(alias="messageVersion")
    event_type: str = Field(alias="eventType")
    status: Literal[
        "queued",
        "processing",
        "completed",
        "failed",
        "superseded",
        "cancelled",
    ]
    duplicate: bool = False
    result: dict[str, Any] | None = None
    error: str | None = None
    attempts: int = 0
    job_id: str | None = Field(default=None, alias="jobId")
    worker_id: str | None = Field(default=None, alias="workerId")
    available_at: str | None = Field(default=None, alias="availableAt")
    started_at: str | None = Field(default=None, alias="startedAt")
    completed_at: str | None = Field(default=None, alias="completedAt")
    lease_until: str | None = Field(default=None, alias="leaseUntil")
    batch_id: str | None = Field(default=None, alias="batchId")
    analysis_mode: str | None = Field(default=None, alias="analysisMode")
    batch_size: int | None = Field(default=None, alias="batchSize")
    batch_index: int | None = Field(default=None, alias="batchIndex")
    fallback_reason: str | None = Field(default=None, alias="fallbackReason")
    accepted_at: str = Field(alias="acceptedAt")
    updated_at: str = Field(alias="updatedAt")

    model_config = {"populate_by_name": True}


class ContextBundle(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    context_version: str = Field(default="0", alias="contextVersion")
    recent_messages: list[dict[str, Any]] = Field(default_factory=list, alias="recentMessages")
    conversation_summary: str | None = Field(default=None, alias="conversationSummary")
    long_term_memories: list[dict[str, Any]] = Field(default_factory=list, alias="longTermMemories")
    member_profiles: list[dict[str, Any]] = Field(default_factory=list, alias="memberProfiles")
    active_task_references: list[dict[str, Any]] = Field(
        default_factory=list,
        alias="activeTaskReferences",
    )
    generated_at: str = Field(default_factory=utc_now_iso, alias="generatedAt")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class GroupMembersUpdate(BaseModel):
    members: list[ActorRef]


class GroupCreateRequest(BaseModel):
    tenant_id: str = Field(default="default", alias="tenantId")
    platform: str = "generic"
    group_id: str = Field(alias="groupId")
    display_name: str | None = Field(default=None, alias="displayName")
    members: list[ActorRef] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class GroupProfile(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    display_name: str = Field(alias="displayName")
    description: str = ""
    tenant_id: str = Field(default="web", alias="tenantId")
    platform: str = "gm-simulator"
    group_id: str = Field(alias="groupId")
    members: list[ActorRef] = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_members(self) -> "GroupProfile":
        member_ids = [member.id for member in self.members]
        if len(member_ids) != len(set(member_ids)):
            raise ValueError("group profile member ids must be unique")
        return self


class GroupProfileActivationRequest(BaseModel):
    reset: bool = True


class CandidateReviewRequest(BaseModel):
    actor: str = "human"
    reason: str | None = None


class OutboxAckRequest(BaseModel):
    consumer: str
    delivery_id: str | None = Field(default=None, alias="deliveryId")

    model_config = {"populate_by_name": True}


class OutboxClaimRequest(BaseModel):
    consumer: str = Field(min_length=1, max_length=200)
    channel: Literal["im", "memory", "task"] = "im"
    group_key: str | None = Field(default=None, alias="groupKey", max_length=200)
    limit: int = Field(default=10, ge=1, le=100)
    lease_seconds: int = Field(default=30, ge=5, le=300, alias="leaseSeconds")
    event_types: list[str] = Field(
        default_factory=list,
        alias="eventTypes",
    )

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def normalize_event_types(self) -> "OutboxClaimRequest":
        self.event_types = list(
            dict.fromkeys(
                value.strip()
                for value in self.event_types
                if value.strip()
            )
        )
        return self


class OutboxLeaseRenewRequest(BaseModel):
    consumer: str = Field(min_length=1, max_length=200)
    lease_seconds: int = Field(default=30, ge=5, le=300, alias="leaseSeconds")

    model_config = {"populate_by_name": True}


class OutboxFailRequest(BaseModel):
    consumer: str = Field(min_length=1, max_length=200)
    error: str = Field(min_length=1, max_length=2000)
    retryable: bool = True
    retry_after_seconds: float | None = Field(
        default=None,
        ge=0,
        le=86400,
        alias="retryAfterSeconds",
    )

    model_config = {"populate_by_name": True}


class OutboxReplayRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)
    reset_attempts: bool = Field(default=True, alias="resetAttempts")

    model_config = {"populate_by_name": True}


TaskExecutionStatus = Literal[
    "accepted",
    "queued",
    "running",
    "blocked",
    "completed",
    "failed",
    "cancelled",
]


AgentTaskPlanStatus = Literal["planned", "blocked"]


class AgentTaskPlanEvent(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(alias="eventId")
    group_key: str | None = Field(default=None, alias="groupKey")
    agent_task_id: str = Field(alias="agentTaskId")
    status: AgentTaskPlanStatus
    plan_id: str | None = Field(default=None, alias="planId")
    plan_version: int | None = Field(default=None, ge=1, alias="planVersion")
    graph_id: str | None = Field(default=None, alias="graphId")
    graph_sha256: str | None = Field(default=None, alias="graphSha256")
    graph_uri: str | None = Field(default=None, alias="graphUri")
    planning_mode: str | None = Field(default=None, alias="planningMode")
    planning_strategy: str | None = Field(
        default=None,
        alias="planningStrategy",
    )
    validation: dict[str, Any] = Field(default_factory=dict)
    dispatch_ready: bool = Field(default=False, alias="dispatchReady")
    error: str | None = None
    actor: str = "task-execution-dispatcher"
    occurred_at: str = Field(default_factory=utc_now_iso, alias="occurredAt")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_plan(self) -> "AgentTaskPlanEvent":
        if self.status == "planned":
            if not self.graph_id or not self.graph_sha256:
                raise ValueError(
                    "planned events require graphId and graphSha256"
                )
        elif self.dispatch_ready:
            raise ValueError("blocked plans cannot be dispatchReady")
        return self


class TaskExecutionEvent(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    platform: str = "generic"
    group_key: str | None = Field(default=None, alias="groupKey")
    group_id: str | None = Field(default=None, alias="groupId")
    task_id: str | None = Field(default=None, alias="taskId")
    agent_task_id: str | None = Field(default=None, alias="agentTaskId")
    execution_id: str = Field(alias="executionId")
    status: TaskExecutionStatus
    progress: float | None = Field(default=None, ge=0, le=1)
    result: dict[str, Any] | None = None
    error: str | None = None
    actor: str = "task-execution-engine"
    occurred_at: str = Field(default_factory=utc_now_iso, alias="occurredAt")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_target(self) -> "TaskExecutionEvent":
        if not self.group_key and not self.group_id:
            raise ValueError("groupKey or groupId is required")
        if not self.task_id and not self.agent_task_id:
            raise ValueError("taskId or agentTaskId is required")
        return self


class GoalExecutionEvent(BaseModel):
    schema_version: str = Field(default="1.0", alias="schemaVersion")
    event_id: str = Field(alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    platform: str = "generic"
    group_key: str | None = Field(default=None, alias="groupKey")
    group_id: str | None = Field(default=None, alias="groupId")
    goal_id: str = Field(alias="goalId")
    command_id: str = Field(alias="commandId")
    execution_id: str = Field(alias="executionId")
    status: TaskExecutionStatus
    progress: float | None = Field(default=None, ge=0, le=1)
    result: dict[str, Any] | None = None
    error: str | None = None
    actor: str = "goal-execution-handler"
    occurred_at: str = Field(default_factory=utc_now_iso, alias="occurredAt")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_group_target(self) -> "GoalExecutionEvent":
        if not self.group_key and not self.group_id:
            raise ValueError("groupKey or groupId is required")
        return self


class TaskDecompositionRequest(BaseModel):
    agent_task_id: str | None = Field(default=None, alias="agentTaskId")
    task: dict[str, Any] | None = None
    source_task_id: str | None = Field(default=None, alias="sourceTaskId")
    model: str | None = None
    force_mock: bool = Field(default=False, alias="forceMock")
    persist: bool = True
    validate_remote: bool | None = Field(default=None, alias="validateRemote")
    reasoning_effort: str | None = Field(default=None, alias="reasoningEffort")
    timeout_seconds: float | None = Field(
        default=None,
        gt=0,
        alias="timeoutSeconds",
    )

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_source(self) -> "TaskDecompositionRequest":
        if not self.agent_task_id and not self.task:
            raise ValueError("agentTaskId or task is required")
        return self
