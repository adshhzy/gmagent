from __future__ import annotations

"""The single provider-owned semantic observation contract.

This contract intentionally contains *observations*, never a merged state or
an outward GM decision.  MessageAct and TaskDelta remain useful domain views,
but they are emitted in one response from one evidence set; there is no second
model result to reconcile or retry against.
"""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...message_act_skill import MESSAGE_ACT_SCHEMA
from ...schema import (
    ExecutionCommitment,
    MessageAct,
    MessageRoleType,
    ModelExecutionDecision,
)
from ...task_delta_contract import (
    CollaborationSignal,
    INTENT_DELTA_OUTPUT_SCHEMA,
    IntentContextLink,
    IntentDeltaResult,
    TaskDelta,
    intent_delta_to_legacy,
)


class UnifiedTaskDelta(TaskDelta):
    """A TaskDelta with its same-batch identity carried in the object itself.

    V5.0 asked the model to emit a parallel ``event_intent_keys`` array.  That
    made a perfectly usable delta invalid whenever the two array lengths
    differed.  Keeping the key on the delta makes the relationship valid by
    construction while the legacy batch projector can continue to bind later
    messages to an earlier same-batch work item.
    """

    intent_key: str = Field(min_length=1, max_length=80)
    execution_commitment: ExecutionCommitment

    @model_validator(mode="after")
    def require_new_work_display_identity(self) -> "UnifiedTaskDelta":
        if (
            self.link_type == "new_intent"
            and self.event_type == "create"
            and not any(
                operation.field == "title"
                and operation.operation in {"set", "supersede"}
                and str(operation.value or "").strip()
                for operation in self.field_ops
            )
        ):
            raise ValueError("new_intent create requires a non-empty title operation")
        if self.work_relation == "child_work" and not (
            self.parent_link_type and str(self.parent_link_id or "").strip()
        ):
            raise ValueError(
                "child_work requires an exact parent_link_type and parent_link_id"
            )
        return self

    def to_task_delta(self) -> TaskDelta:
        return TaskDelta.model_validate(
            self.model_dump(exclude={"intent_key"})
        )


class UnifiedMessageObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    message_acts: list[MessageAct] = Field(default_factory=list)
    addressed_agent_ref: str | None = None
    task_deltas: list[UnifiedTaskDelta] = Field(default_factory=list)
    context_links: list[IntentContextLink] = Field(default_factory=list)
    collaboration_signal: CollaborationSignal

    @property
    def event_intent_keys(self) -> list[str]:
        return [item.intent_key for item in self.task_deltas]

    @property
    def is_task_related(self) -> bool:
        return bool(self.task_deltas or self.context_links)

    @property
    def message_role_in_task(self) -> MessageRoleType:
        return _derive_message_role(self)

    @property
    def execution_decision(self) -> ModelExecutionDecision:
        return _derive_execution_observation(self)

    def to_legacy_intent_result(self):
        task_deltas = [item.to_task_delta() for item in self.task_deltas]
        delta = IntentDeltaResult(
            is_task_related=self.is_task_related,
            message_role_in_task=self.message_role_in_task,
            task_deltas=task_deltas,
            context_links=copy.deepcopy(self.context_links),
            collaboration_signal=copy.deepcopy(self.collaboration_signal),
        )
        result = intent_delta_to_legacy(delta)
        result.message_acts = copy.deepcopy(self.message_acts)
        result.execution_decision = copy.deepcopy(self.execution_decision)
        return result


class UnifiedIntentBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["5.2"] = "5.2"
    message_results: list[UnifiedMessageObservation]
    invalid_message_results: list[dict[str, Any]] = Field(
        default_factory=list,
        exclude=True,
    )


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def build_unified_output_schema() -> dict[str, Any]:
    """Build one strict provider schema from the two retained domain views."""

    delta = copy.deepcopy(INTENT_DELTA_OUTPUT_SCHEMA)
    delta_properties = delta["properties"]
    message_act_schema = copy.deepcopy(MESSAGE_ACT_SCHEMA)
    for redundant in (
        "operation", "link_type", "link_id", "goal_key", "goal",
        "fact_updates",
    ):
        message_act_schema["properties"].pop(redundant, None)
        if redundant in message_act_schema.get("required", []):
            message_act_schema["required"].remove(redundant)
    message_act_schema["properties"]["addressed_agent_ref"] = {
        "type": ["string", "null"],
        "description": (
            "Exact group_directory agent id/name directly addressed by this "
            "speech act; otherwise null."
        ),
    }
    message_act_schema["required"].append("addressed_agent_ref")
    message_act_schema["properties"]["semantic_kind"]["description"] = (
        "Speech-act semantic category, never a task_kind. For research or "
        "document work use transformation_request/durable_work; for a "
        "calendar command use one_shot_action or scheduled_action."
    )
    task_delta_schema = copy.deepcopy(delta_properties["task_deltas"])
    task_delta_schema["items"]["properties"]["intent_key"] = {
        "type": "string",
        "minLength": 1,
        "maxLength": 80,
        "description": (
            "Stable key for this work inside the current micro-batch. Reuse "
            "the same key only when a later input message updates the exact "
            "same work; otherwise use a distinct key."
        ),
    }
    task_delta_schema["items"]["required"].append("intent_key")
    task_delta_schema["items"]["properties"]["task_kind"]["description"] = (
        "Closed work-family category. This value belongs only to TaskDelta "
        "and must never be copied into MessageAct.semantic_kind."
    )
    task_delta_schema["items"]["properties"]["required_capabilities"][
        "description"
    ] = (
        "Minimal exact capability ids required by this work, selected only "
        "from group_directory capability_ids. This is not an Agent name or "
        "assignment; use an empty array when no exact requirement is known."
    )
    task_delta_schema["items"]["properties"]["execution_commitment"][
        "description"
    ] = (
        "Observed speech commitment only, never permission. request_only is "
        "a deliverable/requirement request without an explicit go-ahead; "
        "proposer_commitment means the speaker personally undertakes it; "
        "approver_confirmation explicitly adopts prior work and says proceed; "
        "agent_handoff directly assigns or asks an Agent to execute; "
        "cancellation explicitly stops the work; none is facts/questions/ideas."
    )
    field_operation_schema = task_delta_schema["items"]["properties"][
        "field_ops"
    ]["items"]
    field_operation_schema["allOf"] = [{
        "if": {
            "properties": {"field": {"const": "priority"}},
            "required": ["field"],
        },
        "then": {
            "properties": {
                "value": {
                    "type": "string",
                    "enum": ["low", "normal", "high", "urgent"],
                },
            },
        },
    }]
    task_delta_schema["items"]["allOf"] = [{
        "oneOf": [
            {
                "required": ["link_type", "link_id", "work_relation"],
                "properties": {
                    "link_type": {"const": "new_intent"},
                    "link_id": {"type": "null"},
                    "work_relation": {
                        "type": "string",
                        "enum": ["independent_work", "child_work"],
                    },
                },
            },
            {
                "required": ["link_type", "link_id", "work_relation"],
                "properties": {
                    "link_type": {
                        "type": "string",
                        "enum": ["goal", "candidate", "task"],
                    },
                    "link_id": {"type": "string", "minLength": 1},
                    "work_relation": {"const": "same_work"},
                },
            },
        ],
    }, {
        "if": {
            "properties": {"work_relation": {"const": "child_work"}},
            "required": ["work_relation"],
        },
        "then": {
            "required": ["parent_link_type", "parent_link_id"],
            "properties": {
                "parent_link_type": {
                    "type": "string",
                    "enum": ["goal", "candidate", "task"],
                },
                "parent_link_id": {"type": "string", "minLength": 1},
            },
        },
    }, {
        "if": {
            "properties": {
                "link_type": {"const": "new_intent"},
                "event_type": {"const": "create"},
            },
            "required": ["link_type", "event_type"],
        },
        "then": {
            "properties": {
                "field_ops": {
                    "contains": {
                        "properties": {
                            "field": {"const": "title"},
                            "operation": {
                                "type": "string",
                                "enum": ["set", "supersede"],
                            },
                            "value": {"type": "string", "minLength": 1},
                        },
                        "required": ["field", "operation", "value"],
                    },
                    "minContains": 1,
                },
            },
        },
    }]
    item = _strict_object({
        "message_id": {"type": "string", "minLength": 1},
        "message_acts": {
            "type": "array",
            "maxItems": 6,
            "items": message_act_schema,
        },
        "addressed_agent_ref": {
            "type": ["string", "null"],
            "description": (
                "Exact group_directory agent id/name directly addressed by "
                "this message; otherwise null."
            ),
        },
        "task_deltas": task_delta_schema,
        "context_links": copy.deepcopy(delta_properties["context_links"]),
        "collaboration_signal": copy.deepcopy(
            delta_properties["collaboration_signal"]
        ),
    })
    schema = _strict_object({
        "schema_version": {"type": "string", "enum": ["5.2"]},
        "message_results": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": item,
        },
    })
    if delta.get("$defs"):
        schema["$defs"] = copy.deepcopy(delta["$defs"])
    return schema


def _derive_message_role(
    observation: UnifiedMessageObservation,
) -> MessageRoleType:
    if observation.task_deltas:
        delta = observation.task_deltas[0]
        if delta.event_type == "cancel":
            return "cancel_task"
        if delta.event_type == "assign":
            return "assign_owner"
        if delta.event_type == "deadline_change":
            return "set_deadline"
        if delta.event_type in {"block", "approval_required"}:
            return "raise_risk" if delta.event_type == "block" else "approval"
        if delta.event_type == "decision":
            return "decision"
        if delta.link_type == "new_intent" and delta.event_type == "create":
            return "new_task"
        return "update_task"
    if any(item.act_type == "question" for item in observation.message_acts):
        return "ask_help"
    return "irrelevant"


def _derive_execution_observation(
    observation: UnifiedMessageObservation,
) -> ModelExecutionDecision:
    """Project direct Agent addressing without asking the model for policy.

    The only execution authority observed at this layer is an exact Agent
    reference from the supplied group directory.  Unaddressed work remains a
    normal TaskDelta and can still be autonomously formed by FormationPolicy;
    it is not mislabeled as a direct user-to-Agent command.
    """

    act_targets = [
        str(item.addressed_agent_ref or "").strip()
        for item in observation.message_acts
        if str(item.addressed_agent_ref or "").strip()
    ]
    if not str(observation.addressed_agent_ref or "").strip() and not act_targets:
        human_question = bool(
            observation.message_acts
            and all(item.act_type == "question" for item in observation.message_acts)
        )
        return ModelExecutionDecision(
            action="skip",
            request_target="human_group" if human_question else "unspecified",
            addressing_basis=("group_human_question" if human_question else "none"),
            kind="none",
            reason_codes=["derived_from_unified_observation"],
            reason="未观察到对群内具体 Agent 的直接寻址。",
            confidence=1.0,
        )
    semantic_kinds = {item.semantic_kind for item in observation.message_acts}
    task_kinds = {item.task_kind for item in observation.task_deltas}
    if semantic_kinds.intersection({"informational_query", "realtime_query", "business_lookup"}) or "simple_query" in task_kinds:
        kind = "query"
    elif "scheduled_action" in semantic_kinds or "calendar_change" in task_kinds:
        kind = "scheduled"
    elif "one_shot_action" in semantic_kinds:
        kind = "one_shot"
    elif "task_update" in semantic_kinds or any(
        item.link_type != "new_intent" for item in observation.task_deltas
    ):
        kind = "task_update"
    else:
        kind = "durable"
    return ModelExecutionDecision(
        action="execute_agent",
        request_target="agent",
        addressing_basis="explicit_agent_mention",
        kind=kind,
        reason_codes=["explicit_agent_mention", "derived_from_unified_observation"],
        reason="消息明确指向群目录中的具体 Agent。",
        confidence=1.0,
    )


UNIFIED_INTENT_OUTPUT_SCHEMA = build_unified_output_schema()


__all__ = [
    "UNIFIED_INTENT_OUTPUT_SCHEMA",
    "UnifiedIntentBatch",
    "UnifiedMessageObservation",
    "UnifiedTaskDelta",
]
