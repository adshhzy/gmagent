from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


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

TaskListField = Literal["constraints", "dependencies", "risks"]
FieldMutationOperation = Literal["add", "set", "supersede", "remove"]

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

GmAction = Literal[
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
        "update_task": ("none", "commit"),
        "ask_clarification": ("group_message", "clarify"),
        "private_confirm": ("private_message", "await_confirmation"),
        "group_sync": ("group_message", "sync"),
        "risk_reminder": ("group_message", "remind"),
        "escalate": ("escalate", "escalate"),
        "create_agent_task": ("dispatch_agent", "dispatch_agent"),
        "suggest_agent_task": ("suggest_agent", "suggest_agent"),
    }
    return mapping.get(action, ("none", "ignore"))


_split_action = split_gm_action


class ChatMessage(BaseModel):
    id: str
    group_id: str = Field(default="default", alias="groupId")
    author: str
    text: str
    timestamp: str

    model_config = {
        "populate_by_name": True,
    }


class ChatMessageIn(BaseModel):
    id: str | None = None
    group_id: str = Field(default="default", alias="groupId")
    author: str = "anonymous"
    text: str
    timestamp: str | None = None

    model_config = {
        "populate_by_name": True,
    }


class FieldMutation(BaseModel):
    fact_id: str | None = None
    proposed_by: str | None = None
    source_message_id: str | None = None
    created_at: str | None = None
    field: TaskListField
    operation: FieldMutationOperation = "add"
    semantic_key: str
    value: str | None = None
    target_fact_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    evidence_message_ids: list[str] = Field(default_factory=list)


class TaskEvent(BaseModel):
    event_type: TaskEventType = "update"
    task_title: str = "未命名任务"
    task_ref_id: str | None = None
    owner: str | None = None
    participants: list[str] = Field(default_factory=list)
    deadline: str | None = None
    constraints: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    field_mutations: list[FieldMutation] = Field(default_factory=list)
    evidence_message_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0, ge=0, le=1)


class CollaborationIntent(BaseModel):
    intent_type: CollaborationIntentType = "no_action"
    target_user: str | None = None
    target_scope: Literal["group", "private", "agent_only"] = "agent_only"
    reason: str = ""
    urgency: Literal["low", "medium", "high"] = "low"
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
    confidence: float = Field(default=0, ge=0, le=1)

    @model_validator(mode="after")
    def infer_split_fields(self) -> "GmAgentDecision":
        external, policy = _split_action(self.action)
        if self.external_action == "none" and external != "none":
            self.external_action = external
        if self.internal_policy == "ignore" and policy != "ignore":
            self.internal_policy = policy
        return self


class IntentResult(BaseModel):
    is_task_related: bool = False
    message_role_in_task: MessageRoleType = "irrelevant"
    task_events: list[TaskEvent] = Field(default_factory=list)
    collaboration_intents: list[CollaborationIntent] = Field(default_factory=list)
    state_delta: StateDelta = Field(default_factory=StateDelta)
    should_gm_agent_speak: bool = False
    gm_agent_decision: GmAgentDecision = Field(default_factory=GmAgentDecision)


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


class ScenarioContextRequest(BaseModel):
    group_members: list[dict[str, Any]] = Field(default_factory=list, alias="groupMembers")

    model_config = {
        "populate_by_name": True,
    }


INTENT_OUTPUT_SCHEMA: dict[str, Any] = {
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
                urgency="low",
                confidence=1,
            )
        ],
        state_delta=StateDelta(
            operation="none",
            affected_fields=[],
            reason=reason,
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
    )
