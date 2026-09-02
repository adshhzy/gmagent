from __future__ import annotations

from typing import Any, Literal, get_args

from pydantic import BaseModel, Field, field_validator, model_validator


MessageRoleType = Literal[
    "new_task",
    "update_task",
    "assign_owner",
    "add_constraint",
    "set_deadline",
    "report_progress",
    "raise_risk",
    "ask_help",
    "decision",
    "cancel_task",
    "approval",
    "irrelevant",
]

MessageActType = Literal[
    "request",
    "question",
    "inform",
    "refine",
    "correct",
    "confirm",
    "cancel",
    "answer",
    "approve",
    "reject",
    "acknowledge",
    "social",
    "safety_signal",
    "decision",
]

GoalSemanticKind = Literal[
    "none",
    "informational_query",
    "realtime_query",
    "business_lookup",
    "diagnostic_request",
    "transformation_request",
    "one_shot_action",
    "scheduled_action",
    "privileged_action",
    "durable_work",
    "task_update",
    "coordination",
    "safety",
]

GoalOperation = Literal[
    "none",
    "open",
    "refine",
    "correct",
    "confirm",
    "cancel",
    "resolve",
    "reference",
]

GoalLinkType = Literal["none", "new_goal", "goal"]
GoalDurability = Literal["immediate", "session", "durable", "scheduled"]
RequestedEffect = Literal[
    "none",
    "read_only",
    "reversible",
    "privileged",
    "destructive",
]
RequestedService = Literal[
    "none",
    "information",
    "agent_recommendation",
    "agent_execution",
    "work_execution",
    "work_change",
    "coordination",
]

ModelExecutionAction = Literal["execute_agent", "skip"]
ModelRequestTarget = Literal["agent", "human_group", "unspecified"]
ModelAddressingBasis = Literal[
    "explicit_agent_mention",
    "agent_vocative",
    "explicit_assistant_request",
    "active_agent_followup",
    "group_human_question",
    "none",
]
ModelExecutionKind = Literal[
    "none",
    "advice",
    "query",
    "one_shot",
    "durable",
    "scheduled",
    "task_update",
]
ModelContextMode = Literal["current_message_only", "full_context"]

TaskEventType = Literal[
    "create",
    "update",
    "merge",
    "split",
    "cancel",
    "block",
    "unblock",
    "assign",
    "deadline_change",
    "priority_change",
    "decision",
    "approval_required",
]

TaskListField = Literal[
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependencies",
    "risks",
]
FieldMutationOperation = Literal["add", "set", "supersede", "remove"]
FactValueMode = Literal["additive", "exclusive"]

CollaborationIntentType = Literal[
    "no_action",
    "remind",
    "ask_clarification",
    "summarize",
    "assign",
    "escalate",
    "private_confirm",
    "group_sync",
    "call_tool",
]

StateDeltaOperation = Literal[
    "none",
    "propose_update",
    "commit_update",
    "require_confirmation",
]

TaskEventOperation = Literal[
    "propose_update",
    "commit_update",
    "require_confirmation",
]

TaskLinkType = Literal["new_intent", "candidate", "task"]
WorkRelation = Literal["same_work", "child_work", "independent_work"]
WorkParentLinkType = Literal["goal", "candidate", "task"]
TaskKind = Literal[
    "general",
    "simple_query",
    "calendar_change",
    "document_generation",
    "data_analysis",
    "research",
    "incident_response",
    "external_publish",
    "access_operation",
    "coordination_project",
    "multi_agent_project",
]
TaskFormationSignal = Literal["none", "task_proposed", "task_confirmed", "task_rejected"]
ExecutionCommitment = Literal[
    "none",
    "request_only",
    "proposer_commitment",
    "approver_confirmation",
    "agent_handoff",
    "cancellation",
]
ContextLinkRelation = Literal["references", "asks_about", "depends_on", "impacts"]

TaskAffectedField = Literal[
    "title",
    "objective",
    "deliverable",
    "owner",
    "participants",
    "deadline",
    "priority",
    "scope",
    "inputs",
    "execution_steps",
    "execution_plan",
    "acceptance_criteria",
    "constraints",
    "dependency",
    "risk",
    "status",
    "approval",
]

# ``StructuredTaskDescription`` uses plural storage names for its collection
# fields, while ``TaskEvent.affected_fields`` uses singular semantic names.
# Keep that protocol boundary centralized so provider repair, engine
# post-processing, and state merging cannot drift apart.
TASK_AFFECTED_FIELD_ALIASES: dict[str, str] = {
    "dependencies": "dependency",
    "risks": "risk",
    "user_execution_plan": "execution_plan",
}
TASK_AFFECTED_FIELDS = frozenset(get_args(TaskAffectedField))


def canonical_task_affected_field(value: Any) -> str | None:
    raw = str(value or "").strip()
    canonical = TASK_AFFECTED_FIELD_ALIASES.get(raw, raw)
    return canonical if canonical in TASK_AFFECTED_FIELDS else None


def canonical_task_affected_fields(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        return []
    normalized: list[str] = []
    for value in values:
        canonical = canonical_task_affected_field(value)
        if canonical and canonical not in normalized:
            normalized.append(canonical)
    return normalized

ReasonCode = Literal[
    "explicit_task_request",
    "explicit_deliverable",
    "explicit_owner",
    "explicit_deadline",
    "explicit_constraint",
    "explicit_risk",
    "explicit_decision",
    "explicit_execution_plan",
    "explicit_cancellation",
    "existing_candidate_match",
    "existing_task_match",
    "proposal_only",
    "authorized_decision",
    "authorized_explicit_agent_handoff",
    "unauthorized_sensitive_change",
    "competing_values",
    "requires_human_confirmation",
    "missing_required_fields",
    "insufficient_evidence",
    "duplicate_or_no_change",
    "acknowledgement_only",
    "risk_or_blocker",
    "consensus_reached",
    "agent_handoff_requested",
    "agent_task_runnable",
    "system_planning_requested",
    "system_planning_defaulted",
    "natural_execution_commitment",
    "group_autonomy_policy",
    "autonomous_suggestion",
    "autonomous_safe_execution",
    "cross_scope_bundle",
    "child_bundle_merge",
    "collaboration_value",
    "recent_intervention_exists",
    "prefilter_only",
    "context_reference",
    "downstream_dependency_impact",
    "explicit_task_formation",
    "explicit_task_confirmation",
    "self_commitment",
    "social_or_non_task",
    "joke_or_banter",
    "harassment_or_threat",
    "mixed_noise_and_task_fact",
    "no_state_change",
]

UserExecutionPlanMode = Literal["user_defined", "user_guided"]
UserPlanAssignmentSource = Literal[
    "explicit_user",
    "inferred_model",
    "system_assignment",
    "unassigned",
]
UserPlanAssignmentPolicy = Literal["hard", "preferred", "auto"]

GmAction = Literal[
    "silence",
    "hold",
    "direct_answer",
    "ask_clarification",
    "private_confirm",
    "group_sync",
    "update_task",
    "create_agent_task",
    "execute_agent",
    "suggest_agent_task",
    "risk_reminder",
    "escalate",
]

ExternalAction = Literal[
    "none",
    "group_message",
    "private_message",
    "dispatch_agent",
    "suggest_agent",
    "escalate",
]

InternalPolicy = Literal[
    "ignore",
    "observe",
    "await_confirmation",
    "commit",
    "clarify",
    "sync",
    "remind",
    "escalate",
    "dispatch_agent",
    "suggest_agent",
]

DecisionStateEffect = Literal[
    "none",
    "new_intent_track",
    "update_intent_track",
    "commit_task",
    "ignore",
]


def split_gm_action(action: str) -> tuple[str, str]:
    mapping = {
        "silence": ("none", "ignore"),
        "hold": ("none", "observe"),
        "direct_answer": ("group_message", "sync"),
        "update_task": ("none", "commit"),
        "ask_clarification": ("group_message", "clarify"),
        "private_confirm": ("private_message", "await_confirmation"),
        "group_sync": ("group_message", "sync"),
        "risk_reminder": ("group_message", "remind"),
        "escalate": ("escalate", "escalate"),
        "create_agent_task": ("dispatch_agent", "dispatch_agent"),
        "execute_agent": ("none", "dispatch_agent"),
        "suggest_agent_task": ("suggest_agent", "suggest_agent"),
    }
    return mapping.get(action, ("none", "ignore"))


_split_action = split_gm_action


class ChatMessage(BaseModel):
    id: str
    group_id: str = Field(default="default", alias="groupId")
    author: str
    author_id: str | None = Field(default=None, alias="authorId")
    author_type: Literal["human", "agent", "system"] = Field(default="human", alias="authorType")
    text: str
    timestamp: str
    mentions: list[str] = Field(default_factory=list)
    reply_to_message_id: str | None = Field(default=None, alias="replyToMessageId")
    thread_id: str | None = Field(default=None, alias="threadId")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {
        "populate_by_name": True,
    }


class ChatMessageIn(BaseModel):
    id: str | None = None
    group_id: str = Field(default="default", alias="groupId")
    author: str = "anonymous"
    author_id: str | None = Field(default=None, alias="authorId")
    author_type: Literal["human", "agent", "system"] = Field(default="human", alias="authorType")
    text: str
    timestamp: str | None = None
    mentions: list[str] = Field(default_factory=list)
    reply_to_message_id: str | None = Field(default=None, alias="replyToMessageId")
    thread_id: str | None = Field(default=None, alias="threadId")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {
        "populate_by_name": True,
    }


CanonicalTaskFactField = Literal[
    "title",
    "objective",
    "deliverable",
    "owner",
    "participants",
    "deadline",
    "priority",
    "scope",
    "inputs",
    "execution_steps",
    "acceptance_criteria",
    "constraints",
    "dependency",
    "risk",
]


class MessageFact(BaseModel):
    key: str
    value: str
    # Optional lossless bridge from a conversational Goal fact into the
    # canonical TaskDelta field vocabulary. ``None`` means useful context that
    # is not itself a task contract field.
    task_field: CanonicalTaskFactField | None = None

    model_config = {"extra": "forbid"}


class MessageAct(BaseModel):
    act_type: MessageActType
    semantic_kind: GoalSemanticKind = "none"
    operation: GoalOperation = "none"
    link_type: GoalLinkType = "none"
    link_id: str | None = None
    goal_key: str | None = None
    goal: str | None = None
    fact_updates: list[MessageFact] = Field(default_factory=list)
    requested_effect: RequestedEffect = "none"
    # Semantic object of an explicit request. This remains evidence; it never
    # authorizes or selects an outward action.
    requested_service: RequestedService = "none"
    durability: GoalDurability = "immediate"
    required_capabilities: list[str] = Field(default_factory=list)
    # V5 may observe a distinct direct Agent target for every speech act in a
    # compound message. It is evidence only; execution policy still validates
    # the reference against the current message and closed group directory.
    addressed_agent_ref: str | None = None
    evidence_message_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def enforce_goal_link(self) -> "MessageAct":
        if self.link_type == "new_goal":
            self.link_id = None
        if self.link_type == "none":
            self.link_id = None
        if self.semantic_kind == "none" and self.act_type not in {
            "social",
            "acknowledge",
        }:
            self.operation = "none"
        if self.act_type in {"social", "acknowledge"}:
            self.semantic_kind = "none"
            self.operation = "none"
            self.link_type = "none"
            self.link_id = None
            self.goal_key = None
        return self


class FieldMutation(BaseModel):
    fact_id: str | None = None
    proposed_by: str | None = None
    source_message_id: str | None = None
    created_at: str | None = None
    field: TaskListField
    operation: FieldMutationOperation = "add"
    semantic_key: str = Field(
        description="事实槽位",
    )
    value_mode: FactValueMode = Field(
        default="additive",
        description="可同时成立=additive；互斥=exclusive",
    )
    conflict_group: str | None = Field(
        default=None,
        description="仅互斥事实共享；顺序步骤等须分槽",
    )
    value: str | None = None
    target_fact_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    evidence_message_ids: list[str] = Field(default_factory=list)


class UserPlanSubtask(BaseModel):
    """A subtask topology explicitly provided by the user in the current conversation."""

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    label: str
    objective: str | None = None
    deliverable: str | None = None
    assigned_agent: str | None = None
    assignment_source: UserPlanAssignmentSource = "unassigned"
    assignment_policy: UserPlanAssignmentPolicy = "auto"
    assignment_evidence_message_ids: list[str] = Field(default_factory=list)
    deps: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_dependencies(self) -> "UserPlanSubtask":
        if self.id in self.deps:
            raise ValueError(f"user plan subtask {self.id} cannot depend on itself")
        self.deps = list(dict.fromkeys(self.deps))
        self.acceptance_criteria = list(dict.fromkeys(self.acceptance_criteria))
        self.required_capabilities = list(dict.fromkeys(self.required_capabilities))
        self.assignment_evidence_message_ids = list(dict.fromkeys(
            self.assignment_evidence_message_ids
        ))
        if not str(self.assigned_agent or "").strip():
            self.assigned_agent = None
            self.assignment_source = "unassigned"
            self.assignment_policy = "auto"
            self.assignment_evidence_message_ids = []
        elif self.assignment_policy == "hard" and self.assignment_source != "explicit_user":
            raise ValueError("hard Agent assignment must come from explicit_user")
        return self


class UserExecutionPlan(BaseModel):
    """An atomic user-authored execution plan that downstream planning must preserve."""

    origin: Literal["user"] = "user"
    mode: UserExecutionPlanMode
    preserve_topology: bool = True
    subtasks: list[UserPlanSubtask] = Field(default_factory=list)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_graph(self) -> "UserExecutionPlan":
        if not self.subtasks:
            raise ValueError("user execution plan must contain at least one subtask")
        ids = [item.id for item in self.subtasks]
        if len(ids) != len(set(ids)):
            raise ValueError("user execution plan subtask ids must be unique")
        known = set(ids)
        for item in self.subtasks:
            missing = [dep for dep in item.deps if dep not in known]
            if missing:
                raise ValueError(
                    f"user plan subtask {item.id} references unknown dependencies: "
                    + ", ".join(missing)
                )
            if item.assigned_agent:
                if "assignment_source" not in item.model_fields_set:
                    item.assignment_source = (
                        "explicit_user" if self.mode == "user_defined" else "inferred_model"
                    )
                if "assignment_policy" not in item.model_fields_set:
                    item.assignment_policy = (
                        "hard" if self.mode == "user_defined" else "preferred"
                    )
            elif self.mode == "user_defined":
                raise ValueError(
                    f"user_defined subtask {item.id} must assign an Agent"
                )
        remaining = {item.id: set(item.deps) for item in self.subtasks}
        completed: set[str] = set()
        while remaining:
            ready = sorted(
                node_id for node_id, deps in remaining.items() if deps.issubset(completed)
            )
            if not ready:
                raise ValueError(
                    "user execution plan contains a cycle involving: "
                    + ", ".join(sorted(remaining))
                )
            completed.update(ready)
            for node_id in ready:
                remaining.pop(node_id)
        if self.mode == "user_defined" and any(
            not str(item.assigned_agent or "").strip() for item in self.subtasks
        ):
            raise ValueError("user_defined plans must assign every subtask to an Agent")
        if self.mode == "user_defined" and any(
            item.assignment_policy != "hard"
            or item.assignment_source != "explicit_user"
            for item in self.subtasks
        ):
            raise ValueError(
                "user_defined plans require explicit_user hard assignments for every subtask"
            )
        return self


class StructuredTaskDescription(BaseModel):
    title: str = "未命名任务"
    objective: str | None = None
    deliverable: str | None = None
    owner: str | None = None
    participants: list[str] = Field(default_factory=list)
    deadline: str | None = None
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    scope: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    execution_steps: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    user_execution_plan: UserExecutionPlan | None = None


class TaskEvent(BaseModel):
    event_type: TaskEventType = "update"
    operation: TaskEventOperation = "propose_update"
    affected_fields: list[TaskAffectedField] = Field(default_factory=list)
    link_type: TaskLinkType = "new_intent"
    link_id: str | None = None
    work_relation: WorkRelation = "same_work"
    parent_link_type: WorkParentLinkType | None = None
    parent_link_id: str | None = None
    # A closed task family selects a typed readiness contract.  It is not a
    # routing decision or an execution authorization: the policy compiler still
    # owns whether the work may be suggested or dispatched.  ``general`` keeps
    # historical v2 events compatible while native v3/v4 traffic is required
    # to state the kind explicitly at the provider boundary.
    task_kind: TaskKind = "general"
    # Exact capability requirements carried from canonical TaskDelta.  The
    # field never authorizes execution or names an assignee.
    required_capabilities: list[str] = Field(default_factory=list)
    formation_signal: TaskFormationSignal = "none"
    # What the speaker committed to is deliberately independent from whether
    # the work specification is mature.  ``task_confirmed`` may mean that the
    # requested work is clear; it does not, by itself, authorize dispatch.
    execution_commitment: ExecutionCommitment = "none"
    task_description: StructuredTaskDescription = Field(default_factory=StructuredTaskDescription)
    field_mutations: list[FieldMutation] = Field(default_factory=list)
    evidence_message_ids: list[str] = Field(default_factory=list)
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    reason_summary: str = ""
    confidence: float = Field(default=0, ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def normalize_affected_field_aliases(cls, value: Any) -> Any:
        """Enforce canonical affected-field names at every validation boundary."""

        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if "affected_fields" in normalized:
            normalized["affected_fields"] = canonical_task_affected_fields(
                normalized.get("affected_fields")
            )
        return normalized

    @model_validator(mode="after")
    def enforce_lifecycle_boundary(self) -> "TaskEvent":
        self.required_capabilities = list(dict.fromkeys(
            str(item).strip()
            for item in self.required_capabilities
            if str(item or "").strip()
        ))
        if self.event_type == "cancel" or self.formation_signal == "task_rejected":
            self.execution_commitment = "cancellation"
        if self.work_relation == "child_work":
            if self.link_type != "new_intent":
                raise ValueError(
                    "child_work is declared only when creating a new work item; "
                    "updates to an existing identity use same_work"
                )
            # Parent existence belongs to WorkIdentityResolver.  Preserve an
            # incomplete child observation here so it can be quarantined and
            # audited instead of turning a referential ambiguity into a whole
            # provider-call failure.
        else:
            self.parent_link_type = None
            self.parent_link_id = None
        if self.link_type == "new_intent":
            self.link_id = None
        if self.link_type in {"new_intent", "candidate"} and self.operation == "commit_update":
            self.operation = "require_confirmation"
            if "requires_human_confirmation" not in self.reason_codes:
                self.reason_codes.append("requires_human_confirmation")
        original_fields = list(self.affected_fields)
        actual_fields: set[str] = set()
        description = self.task_description
        if self.link_type == "new_intent" or "title" in original_fields:
            actual_fields.add("title")
        for field_name in ["objective", "deliverable", "owner", "deadline"]:
            if getattr(description, field_name):
                actual_fields.add(field_name)
        if description.participants:
            actual_fields.add("participants")
        if description.priority != "normal" or self.event_type == "priority_change":
            actual_fields.add("priority")
        for field_name in [
            "scope", "inputs", "execution_steps", "acceptance_criteria", "constraints",
        ]:
            if getattr(description, field_name):
                actual_fields.add(field_name)
        if description.dependencies:
            actual_fields.add("dependency")
        if description.risks:
            actual_fields.add("risk")
        if description.user_execution_plan is not None:
            actual_fields.add("execution_plan")
        for mutation in self.field_mutations:
            affected_field = canonical_task_affected_field(mutation.field)
            if affected_field:
                actual_fields.add(affected_field)
        if self.event_type in {"cancel", "block", "unblock"}:
            actual_fields.add("status")
        if self.event_type == "approval_required":
            actual_fields.add("approval")
        self.affected_fields = [field for field in original_fields if field in actual_fields]
        canonical_order = [
            "title", "objective", "deliverable", "owner", "participants", "deadline",
            "priority", "scope", "inputs", "execution_steps", "acceptance_criteria",
            "execution_plan", "constraints", "dependency", "risk", "status", "approval",
        ]
        for field in canonical_order:
            if field not in actual_fields:
                continue
            if field not in self.affected_fields:
                self.affected_fields.append(field)  # type: ignore[arg-type]
        return self

    @property
    def task_title(self) -> str:
        return self.task_description.title

    @property
    def task_ref_id(self) -> str | None:
        return self.link_id

    @property
    def owner(self) -> str | None:
        return self.task_description.owner

    @property
    def participants(self) -> list[str]:
        return self.task_description.participants

    @property
    def deadline(self) -> str | None:
        return self.task_description.deadline

    @property
    def constraints(self) -> list[str]:
        return self.task_description.constraints

    @property
    def dependencies(self) -> list[str]:
        return self.task_description.dependencies

    @property
    def risks(self) -> list[str]:
        return self.task_description.risks


class CollaborationIntent(BaseModel):
    intent_type: CollaborationIntentType = "no_action"
    target_user: str | None = None
    target_scope: Literal["group", "private", "agent_only"] = "agent_only"
    reason: str = ""
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    urgency: Literal["low", "medium", "high"] = "low"
    confidence: float = Field(default=0, ge=0, le=1)


class ContextLink(BaseModel):
    link_type: Literal["goal", "candidate", "task", "session_execution"]
    link_id: str
    task_title: str
    relation: ContextLinkRelation = "references"
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)


class StateDelta(BaseModel):
    operation: StateDeltaOperation = "none"
    affected_fields: list[
        Literal[
            "owner",
            "deadline",
            "scope",
            "risk",
            "dependency",
            "priority",
            "status",
            "approval",
            "participants",
            "constraints",
        ]
    ] = Field(default_factory=list)
    reason: str = ""
    confidence: float = Field(default=0, ge=0, le=1)


class GmAgentDecision(BaseModel):
    action: GmAction = "silence"
    external_action: ExternalAction = "none"
    internal_policy: InternalPolicy = "ignore"
    state_effect: DecisionStateEffect = "none"
    target_scope: Literal["group", "private", "agent_only"] = "agent_only"
    message_draft: str | None = None
    reason: str = ""
    reason_codes: list[ReasonCode] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)

    @model_validator(mode="after")
    def infer_split_fields(self) -> "GmAgentDecision":
        external, policy = _split_action(self.action)
        if self.external_action == "none" and external != "none":
            self.external_action = external
        if self.internal_policy == "ignore" and policy != "ignore":
            self.internal_policy = policy
        return self


class ModelExecutionDecision(BaseModel):
    """The model's verdict about direct execution requested by the message.

    This deliberately does not encode group autonomy.  Task events describe
    work state, ``GmAgentDecision`` describes GM behavior, and a deterministic
    backend policy may separately authorize low-risk proactive execution.
    """

    action: ModelExecutionAction = "skip"
    request_target: ModelRequestTarget = "unspecified"
    addressing_basis: ModelAddressingBasis = "none"
    kind: ModelExecutionKind = "none"
    context_mode: ModelContextMode = "current_message_only"
    retrieval_scope: Literal["current_scope", "cross_channel"] = "current_scope"
    retrieval_query: str = ""
    reason_codes: list[str] = Field(default_factory=list)
    reason: str = ""
    confidence: float = Field(default=0, ge=0, le=1)

    model_config = {"extra": "forbid"}

    @field_validator("retrieval_scope", mode="before")
    @classmethod
    def normalize_retrieval_scope(cls, value: Any) -> Any:
        return "current_scope" if value is None else value

    @field_validator("retrieval_query", mode="before")
    @classmethod
    def normalize_retrieval_query(cls, value: Any) -> Any:
        return "" if value is None else value

    @model_validator(mode="after")
    def enforce_action_shape(self) -> "ModelExecutionDecision":
        if self.action == "execute_agent" and self.kind == "advice":
            raise ValueError("execution advice is a control-plane request, not Agent execution")
        if self.action == "execute_agent" and self.kind == "none":
            raise ValueError("execute_agent requires a non-none execution kind")
        if self.action == "execute_agent" and self.request_target != "agent":
            raise ValueError("execute_agent requires request_target agent")
        if self.action == "execute_agent" and self.addressing_basis not in {
            "explicit_agent_mention",
            "agent_vocative",
            "explicit_assistant_request",
            "active_agent_followup",
        }:
            raise ValueError(
                "execute_agent requires concrete evidence that the request targets an Agent"
            )
        if self.action == "skip" and self.kind not in {"none", "advice"}:
            raise ValueError("skip requires execution kind none or advice")
        if self.kind == "advice" and (
            self.request_target != "agent"
            or self.addressing_basis not in {
                "explicit_agent_mention",
                "agent_vocative",
                "explicit_assistant_request",
                "active_agent_followup",
            }
        ):
            raise ValueError(
                "execution advice requires concrete evidence that the request targets an Agent"
            )
        if self.addressing_basis == "group_human_question" and (
            self.action != "skip" or self.request_target != "human_group"
        ):
            raise ValueError(
                "group_human_question requires skip and request_target human_group"
            )
        return self


class IntentResult(BaseModel):
    schema_version: Literal["2.0"] = "2.0"
    is_task_related: bool = False
    message_role_in_task: MessageRoleType = "irrelevant"
    message_acts: list[MessageAct] = Field(default_factory=list)
    task_events: list[TaskEvent] = Field(default_factory=list)
    context_links: list[ContextLink] = Field(default_factory=list)
    collaboration_intents: list[CollaborationIntent] = Field(default_factory=list)
    state_delta: StateDelta = Field(default_factory=StateDelta, exclude=True)
    should_gm_agent_speak: bool = False
    gm_agent_decision: GmAgentDecision = Field(default_factory=GmAgentDecision)
    # Parsed from the model's strict output and copied into pipeline metadata
    # before legacy state-normalization runs. Excluding it from normal dumps
    # avoids changing historical snapshots and state persistence contracts.
    execution_decision: ModelExecutionDecision = Field(
        default_factory=ModelExecutionDecision,
        exclude=True,
    )
    # Canonical TaskDelta v3 shadow value.  It is excluded from historical
    # snapshots while the reducer migration is in progress, but prevents a
    # v3-only operation from being silently lost in the v2 compatibility view.
    canonical_task_deltas: list[dict[str, Any]] = Field(
        default_factory=list,
        exclude=True,
    )
    canonical_collaboration_signal: dict[str, Any] = Field(
        default_factory=dict,
        exclude=True,
    )
    canonical_context_links: list[dict[str, Any]] = Field(
        default_factory=list,
        exclude=True,
    )

    @model_validator(mode="after")
    def derive_compatibility_state_delta(self) -> "IntentResult":
        operations = {event.operation for event in self.task_events}
        if not operations:
            operation: StateDeltaOperation = "none"
        elif operations == {"commit_update"}:
            operation = "commit_update"
        elif "require_confirmation" in operations or len(operations) > 1:
            operation = "require_confirmation"
        else:
            operation = "propose_update"
        affected_fields = []
        legacy_field_map = {
            "title": "scope",
            "objective": "scope",
            "deliverable": "scope",
            "scope": "scope",
            "inputs": "constraints",
            "execution_steps": "constraints",
            "execution_plan": "constraints",
            "acceptance_criteria": "constraints",
        }
        allowed_legacy_fields = {
            "owner", "deadline", "scope", "risk", "dependency", "priority",
            "status", "approval", "participants", "constraints",
        }
        for event in self.task_events:
            for field in event.affected_fields:
                legacy_field = legacy_field_map.get(field, field)
                if legacy_field not in affected_fields:
                    affected_fields.append(legacy_field)
        self.state_delta = StateDelta(
            operation=operation,
            affected_fields=[field for field in affected_fields if field in allowed_legacy_fields],
            reason="derived from per-event operations",
            confidence=max((event.confidence for event in self.task_events), default=1),
        )
        return self


class DemoRequest(BaseModel):
    force_mock: bool = Field(default=False, alias="forceMock")
    preset_id: str | None = Field(default=None, alias="presetId")
    preset_source: Literal["regular", "golden"] = Field(default="regular", alias="presetSource")

    model_config = {
        "populate_by_name": True,
    }


class ModelSelectionRequest(BaseModel):
    model: str


class CandidateActionRequest(BaseModel):
    actor: str = "human"
    reason: str | None = None


class GoldenHumanActionRequest(BaseModel):
    preset_id: str = Field(alias="presetId")
    after_message_id: str = Field(alias="afterMessageId")

    model_config = {
        "populate_by_name": True,
    }


class ScenarioContextRequest(BaseModel):
    group_members: list[dict[str, Any]] | None = Field(default=None, alias="groupMembers")
    reset: bool = False
    preset_id: str | None = Field(default=None, alias="presetId")
    preset_source: Literal["regular", "golden"] | None = Field(
        default=None,
        alias="presetSource",
    )
    preset_title: str | None = Field(default=None, alias="presetTitle")
    preset_description: str | None = Field(default=None, alias="presetDescription")
    preset_tags: list[str] = Field(default_factory=list, alias="presetTags")

    model_config = {
        "populate_by_name": True,
    }


class BatchEvaluationRequest(BaseModel):
    model: str
    difficulties: list[Literal["easy", "medium", "hard", "extreme"]] = Field(
        default_factory=lambda: ["easy", "medium", "hard", "extreme"]
    )
    case_ids: list[str] = Field(default_factory=list, alias="caseIds")
    repeats: int = Field(default=1, ge=1, le=5)
    force_mock: bool = Field(default=False, alias="forceMock")

    model_config = {
        "populate_by_name": True,
    }


class TaskGraphBatchEvaluationRequest(BaseModel):
    model: str
    difficulties: list[Literal["easy", "medium", "hard", "extreme"]] = Field(
        default_factory=lambda: ["easy", "medium", "hard", "extreme"]
    )
    dataset_splits: list[Literal["regression", "dev", "held_out"]] = Field(
        default_factory=lambda: ["regression", "dev", "held_out"],
        alias="datasetSplits",
    )
    case_ids: list[str] = Field(default_factory=list, alias="caseIds")
    repeats: int = Field(default=3, ge=1, le=5)
    force_mock: bool = Field(default=False, alias="forceMock")

    model_config = {
        "populate_by_name": True,
    }


INTENT_OUTPUT_SCHEMA_V1: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "is_task_related",
        "message_role_in_task",
        "task_events",
        "collaboration_intents",
        "state_delta",
        "should_gm_agent_speak",
        "gm_agent_decision",
    ],
    "properties": {
        "is_task_related": {"type": "boolean"},
        "message_role_in_task": {
            "type": "string",
            "enum": [
                "new_task",
                "update_task",
                "assign_owner",
                "add_constraint",
                "set_deadline",
                "report_progress",
                "raise_risk",
                "ask_help",
                "decision",
                "cancel_task",
                "approval",
                "irrelevant",
            ],
        },
        "task_events": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "event_type",
                    "task_title",
                    "task_ref_id",
                    "owner",
                    "participants",
                    "deadline",
                    "constraints",
                    "dependencies",
                    "risks",
                    "field_mutations",
                    "evidence_message_ids",
                    "confidence",
                ],
                "properties": {
                    "event_type": {
                        "type": "string",
                        "enum": [
                            "create",
                            "update",
                            "merge",
                            "split",
                            "cancel",
                            "block",
                            "unblock",
                            "assign",
                            "deadline_change",
                            "priority_change",
                            "decision",
                            "approval_required",
                        ],
                    },
                    "task_title": {"type": "string"},
                    "task_ref_id": {"type": ["string", "null"]},
                    "owner": {"type": ["string", "null"]},
                    "participants": {"type": "array", "items": {"type": "string"}},
                    "deadline": {"type": ["string", "null"]},
                    "constraints": {"type": "array", "items": {"type": "string"}},
                    "dependencies": {"type": "array", "items": {"type": "string"}},
                    "risks": {"type": "array", "items": {"type": "string"}},
                    "field_mutations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "fact_id",
                                "proposed_by",
                                "source_message_id",
                                "created_at",
                                "field",
                                "operation",
                                "semantic_key",
                                "value",
                                "target_fact_ids",
                                "reason",
                                "evidence_message_ids",
                            ],
                            "properties": {
                                "fact_id": {"type": ["string", "null"]},
                                "proposed_by": {"type": ["string", "null"]},
                                "source_message_id": {"type": ["string", "null"]},
                                "created_at": {"type": ["string", "null"]},
                                "field": {
                                    "type": "string",
                                    "enum": ["constraints", "dependencies", "risks"],
                                },
                                "operation": {
                                    "type": "string",
                                    "enum": ["add", "set", "supersede", "remove"],
                                },
                                "semantic_key": {"type": "string"},
                                "value": {"type": ["string", "null"]},
                                "target_fact_ids": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "reason": {"type": "string"},
                                "evidence_message_ids": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                            },
                        },
                    },
                    "evidence_message_ids": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        },
        "collaboration_intents": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "intent_type",
                    "target_user",
                    "target_scope",
                    "reason",
                    "urgency",
                    "confidence",
                ],
                "properties": {
                    "intent_type": {
                        "type": "string",
                        "enum": [
                            "no_action",
                            "remind",
                            "ask_clarification",
                            "summarize",
                            "assign",
                            "escalate",
                            "private_confirm",
                            "group_sync",
                            "call_tool",
                        ],
                    },
                    "target_user": {"type": ["string", "null"]},
                    "target_scope": {"type": "string", "enum": ["group", "private", "agent_only"]},
                    "reason": {"type": "string"},
                    "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        },
        "state_delta": {
            "type": "object",
            "additionalProperties": False,
            "required": ["operation", "affected_fields", "reason", "confidence"],
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["none", "propose_update", "commit_update", "require_confirmation"],
                },
                "affected_fields": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "owner",
                            "deadline",
                            "scope",
                            "risk",
                            "dependency",
                            "priority",
                            "status",
                            "approval",
                            "participants",
                            "constraints",
                        ],
                    },
                },
                "reason": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
        "should_gm_agent_speak": {"type": "boolean"},
        "gm_agent_decision": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "action",
                "external_action",
                "internal_policy",
                "state_effect",
                "target_scope",
                "message_draft",
                "reason",
                "confidence",
            ],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "silence",
                        "hold",
                        "ask_clarification",
                        "private_confirm",
                        "group_sync",
                        "update_task",
                        "create_agent_task",
                        "suggest_agent_task",
                        "risk_reminder",
                        "escalate",
                    ],
                },
                "external_action": {
                    "type": "string",
                    "enum": [
                        "none",
                        "group_message",
                        "private_message",
                        "dispatch_agent",
                        "suggest_agent",
                        "escalate",
                    ],
                },
                "internal_policy": {
                    "type": "string",
                    "enum": [
                        "ignore",
                        "observe",
                        "await_confirmation",
                        "commit",
                        "clarify",
                        "sync",
                        "remind",
                        "escalate",
                        "dispatch_agent",
                        "suggest_agent",
                    ],
                },
                "state_effect": {
                    "type": "string",
                    "enum": [
                        "none",
                        "new_intent_track",
                        "update_intent_track",
                        "commit_task",
                        "ignore",
                    ],
                },
                "target_scope": {"type": "string", "enum": ["group", "private", "agent_only"]},
                "message_draft": {"type": ["string", "null"]},
                "reason": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
    },
}


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _string_array() -> dict[str, Any]:
    return {"$ref": "#/$defs/string_array"}


def _enum_schema(literal_type: Any) -> dict[str, Any]:
    return {"type": "string", "enum": list(get_args(literal_type))}


def _reason_codes_array() -> dict[str, Any]:
    return {"type": "array", "items": {"$ref": "#/$defs/reason_code"}}


USER_PLAN_SUBTASK_SCHEMA = _strict_object(
    {
        "id": {
            "type": "string",
            "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]*$",
        },
        "label": {"type": "string"},
        "objective": {"type": ["string", "null"]},
        "deliverable": {"type": ["string", "null"]},
        "assigned_agent": {"type": ["string", "null"]},
        "deps": _string_array(),
        "acceptance_criteria": _string_array(),
        "required_capabilities": _string_array(),
    }
)

USER_EXECUTION_PLAN_SCHEMA = _strict_object(
    {
        "origin": {"type": "string", "enum": ["user"]},
        "mode": {
            "type": "string",
            "enum": ["user_defined", "user_guided"],
        },
        "preserve_topology": {"type": "boolean"},
        "subtasks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": USER_PLAN_SUBTASK_SCHEMA,
        },
    }
)

TASK_DESCRIPTION_SCHEMA = _strict_object(
    {
        "title": {"type": "string"},
        "objective": {"type": ["string", "null"]},
        "deliverable": {"type": ["string", "null"]},
        "owner": {"type": ["string", "null"]},
        "participants": _string_array(),
        "deadline": {"type": ["string", "null"]},
        "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
        "scope": _string_array(),
        "inputs": _string_array(),
        "execution_steps": _string_array(),
        "acceptance_criteria": _string_array(),
        "constraints": _string_array(),
        "dependencies": _string_array(),
        "risks": _string_array(),
        "user_execution_plan": {
            "anyOf": [USER_EXECUTION_PLAN_SCHEMA, {"type": "null"}],
        },
    }
)

FIELD_MUTATION_SCHEMA = _strict_object(
    {
        "field": _enum_schema(TaskListField),
        "operation": _enum_schema(FieldMutationOperation),
        "semantic_key": {
            "type": "string",
        },
        "value_mode": {
            **_enum_schema(FactValueMode),
            "description": "可同时成立",
        },
        "conflict_group": {
            "type": ["string", "null"],
            "description": "顺序步骤",
        },
        "value": {"type": ["string", "null"]},
        "target_fact_ids": _string_array(),
        "reason": {"type": "string"},
        "evidence_message_ids": _string_array(),
    }
)

TASK_EVENT_SCHEMA_V2 = _strict_object(
    {
        "event_type": _enum_schema(TaskEventType),
        "operation": _enum_schema(TaskEventOperation),
        "affected_fields": {"type": "array", "items": _enum_schema(TaskAffectedField)},
        "link_type": _enum_schema(TaskLinkType),
        "link_id": {"type": ["string", "null"]},
        "formation_signal": _enum_schema(TaskFormationSignal),
        "task_description": TASK_DESCRIPTION_SCHEMA,
        "field_mutations": {"type": "array", "items": FIELD_MUTATION_SCHEMA},
        "evidence_message_ids": _string_array(),
        "reason_codes": _reason_codes_array(),
        "reason_summary": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }
)

COLLABORATION_INTENT_SCHEMA_V2 = _strict_object(
    {
        "intent_type": _enum_schema(CollaborationIntentType),
        "target_user": {"type": ["string", "null"]},
        "target_scope": {"type": "string", "enum": ["group", "private", "agent_only"]},
        "reason": {"type": "string"},
        "reason_codes": _reason_codes_array(),
        "urgency": {"type": "string", "enum": ["low", "medium", "high"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }
)

CONTEXT_LINK_SCHEMA_V2 = _strict_object(
    {
        "link_type": {"type": "string", "enum": ["candidate", "task"]},
        "link_id": {"type": "string"},
        "task_title": {"type": "string"},
        "relation": _enum_schema(ContextLinkRelation),
        "reason_codes": _reason_codes_array(),
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }
)

GM_DECISION_SCHEMA_V2 = _strict_object(
    {
        # ``execute_agent`` is a V6 effective-outcome projection, not a
        # model-authored action in the legacy V2 provider contract.
        "action": {
            "type": "string",
            "enum": [
                "silence", "hold", "direct_answer", "ask_clarification",
                "private_confirm", "group_sync", "update_task",
                "create_agent_task", "suggest_agent_task",
                "risk_reminder", "escalate",
            ],
        },
        "external_action": _enum_schema(ExternalAction),
        "internal_policy": _enum_schema(InternalPolicy),
        "state_effect": _enum_schema(DecisionStateEffect),
        "target_scope": {"type": "string", "enum": ["group", "private", "agent_only"]},
        "message_draft": {"type": ["string", "null"]},
        "reason": {"type": "string"},
        "reason_codes": _reason_codes_array(),
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }
)

MODEL_EXECUTION_DECISION_SCHEMA_V2 = _strict_object(
    {
        "action": _enum_schema(ModelExecutionAction),
        "request_target": _enum_schema(ModelRequestTarget),
        "addressing_basis": _enum_schema(ModelAddressingBasis),
        "kind": _enum_schema(ModelExecutionKind),
        "context_mode": _enum_schema(ModelContextMode),
        "retrieval_scope": {
            "type": "string",
            "enum": ["current_scope", "cross_channel"],
        },
        "retrieval_query": {"type": "string"},
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }
)

INTENT_OUTPUT_SCHEMA: dict[str, Any] = _strict_object(
    {
        "schema_version": {"type": "string", "enum": ["2.0"]},
        "is_task_related": {"type": "boolean"},
        "message_role_in_task": _enum_schema(MessageRoleType),
        "task_events": {"type": "array", "items": TASK_EVENT_SCHEMA_V2},
        "context_links": {"type": "array", "items": CONTEXT_LINK_SCHEMA_V2},
        "collaboration_intents": {
            "type": "array",
            "items": COLLABORATION_INTENT_SCHEMA_V2,
            "maxItems": 1,
        },
        "should_gm_agent_speak": {"type": "boolean"},
        "gm_agent_decision": GM_DECISION_SCHEMA_V2,
        "execution_decision": MODEL_EXECUTION_DECISION_SCHEMA_V2,
    }
)
INTENT_OUTPUT_SCHEMA["$defs"] = {
    "string_array": {"type": "array", "items": {"type": "string"}},
    "reason_code": _enum_schema(ReasonCode),
}


def empty_intent_result(reason: str = "no task signal") -> IntentResult:
    return IntentResult(
        is_task_related=False,
        message_role_in_task="irrelevant",
        task_events=[],
        collaboration_intents=[
            CollaborationIntent(
                intent_type="no_action",
                target_user=None,
                target_scope="agent_only",
                reason=reason,
                reason_codes=["insufficient_evidence"],
                urgency="low",
                confidence=1,
            )
        ],
        state_delta=StateDelta(
            operation="none",
            affected_fields=[],
            reason=reason,
            reason_codes=["insufficient_evidence"],
            confidence=1,
        ),
        should_gm_agent_speak=False,
        gm_agent_decision=GmAgentDecision(
            action="silence",
            external_action="none",
            internal_policy="ignore",
            state_effect="none",
            target_scope="agent_only",
            message_draft=None,
            reason=reason,
            confidence=1,
        ),
        execution_decision=ModelExecutionDecision(
            action="skip",
            kind="none",
            context_mode="current_message_only",
            reason_codes=["insufficient_evidence"],
            reason=reason,
            confidence=1,
        ),
    )
