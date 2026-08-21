from __future__ import annotations

"""V6 provider wire schemas and batch envelope compatibility exports."""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts import (
    ActionProposalSet,
    EffectLevel,
    ExecutionProposal,
    InteractionProposal,
    InteractionTimingBasis,
    ObservedTaskDelta,
    ParticipationAssessment,
    StateProposal,
    UnifiedMessageObservation,
    UnifiedMessageObservationV6,
)
from ..intent_shared.message_act_contract import MESSAGE_ACT_SCHEMA
from ..task_delta_contract import INTENT_DELTA_OUTPUT_SCHEMA
from .provider_schema import inline_local_schema_refs


class UnifiedIntentBatchV6(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["6.0"] = "6.0"
    message_results: list[UnifiedMessageObservationV6]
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


def _array(item: dict[str, Any], *, max_items: int = 12) -> dict[str, Any]:
    return {"type": "array", "maxItems": max_items, "items": item}


def _nullable_string() -> dict[str, Any]:
    return {"type": ["string", "null"]}


def _proposal_common(action_values: list[str]) -> dict[str, Any]:
    return {
        "proposal_id": {"type": "string", "minLength": 1, "maxLength": 96},
        "action": {"type": "string", "enum": action_values},
        "source_delta_indexes": _array({"type": "integer", "minimum": 0}),
        "target_agent_refs": _array({"type": "string"}),
        "evidence_message_ids": _array({"type": "string"}),
        "reason_code": {"type": "string", "minLength": 1, "maxLength": 96},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }


def build_action_proposal_set_schema() -> dict[str, Any]:
    """Provider contract for the dedicated action-decision call."""

    interaction = _strict_object({
        "action": {
            "type": "string",
            "enum": [
                "direct_answer", "ask_clarification",
                "notify_coordination", "risk_reminder", "suggest_agent_task",
            ],
        },
        "timing_basis": {
            "type": "string",
            "enum": [
                "explicit_user_question", "blocking_clarification",
                "urgent_risk", "explicit_agent_recommendation_request",
                "explicit_agent_handoff_confirmation",
                "mature_unowned_work",
            ],
        },
        "target_scope": {
            "type": "string", "enum": ["group", "private"],
        },
        "source_delta_indexes": _array({"type": "integer", "minimum": 0}),
        # Always present in the provider contract.  It is non-empty only for
        # suggest_agent_task and empty for every other interaction.  The
        # previous omission forced post-parse identity autofill or an
        # avoidable retry, because Pydantic correctly requires a suggestion
        # target while the JSON Schema never asked the provider to emit one.
        "target_agent_refs": _array({"type": "string"}),
        "evidence_message_ids": _array({"type": "string"}),
        "reason_code": {"type": "string", "minLength": 1, "maxLength": 96},
        "message_draft": _nullable_string(),
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })
    execution_properties = _proposal_common([
        "invoke_agent", "dispatch_agent", "decompose_task",
        "dispatch_execution_graph", "request_approval", "stop_execution",
    ])
    execution_properties.update({
        "target_agent_refs": _array({"type": "string"}),
        "effect_level": {
            "type": "string",
            "enum": [
                "none", "read_only", "internal_reversible",
                "external_reversible", "privileged", "destructive",
            ],
        },
        "instruction": _nullable_string(),
    })
    return _strict_object({
        "interaction": {"anyOf": [interaction, {"type": "null"}]},
        "state": {
            "type": "array",
            "maxItems": 0,
            # Some strict providers reject an object schema without declared
            # properties even when maxItems=0.  A string item keeps the empty
            # array contract portable; Pydantic still enforces state=().
            "items": {"type": "string"},
        },
        "execution": _array(_strict_object(execution_properties)),
    })


ACTION_PROPOSAL_SET_SCHEMA = build_action_proposal_set_schema()


PARTICIPATION_ASSESSMENT_SCHEMA = _strict_object({
    "disposition": {
        "type": "string",
        "enum": ["act_now", "defer", "wait_human", "silent"],
        "description": (
            "Single collaboration timing decision. act_now requires a concrete "
            "interaction or execution; defer/wait_human/silent have no action."
        ),
    },
    "basis": {
        "type": "string",
        "enum": [
            "explicit_request", "answerable_question", "blocking_ambiguity",
            "cross_role_blocker", "handoff_ready", "urgent_risk",
            "no_added_value",
        ],
    },
    "human_coverage": {
        "type": "string",
        "enum": ["none", "in_progress", "resolved", "not_applicable"],
    },
    "silence_risk": {
        "type": "string", "enum": ["high", "medium", "low", "none"],
    },
    "interruption_cost": {
        "type": "string", "enum": ["high", "medium", "low"],
    },
    "basis_evidence_message_ids": _array({"type": "string"}),
    "basis_summary": {"type": "string", "maxLength": 720},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
})


def build_action_envelope_schema() -> dict[str, Any]:
    """Flat provider wire shape; domain nesting is reconstructed mechanically."""

    proposal_properties = ACTION_PROPOSAL_SET_SCHEMA["properties"]
    return _strict_object({
        "message_id": {"type": "string", "minLength": 1},
        "participation": copy.deepcopy(PARTICIPATION_ASSESSMENT_SCHEMA),
        "interaction": copy.deepcopy(proposal_properties["interaction"]),
        "execution": copy.deepcopy(proposal_properties["execution"]),
    })


ACTION_ENVELOPE_SCHEMA = build_action_envelope_schema()
def build_v6_output_schema() -> dict[str, Any]:
    """Create the provider schema without importing any legacy intent package."""

    delta_root = copy.deepcopy(INTENT_DELTA_OUTPUT_SCHEMA)
    delta_properties = delta_root["properties"]
    task_delta = copy.deepcopy(delta_properties["task_deltas"])
    task_delta["items"]["properties"]["intent_key"] = {
        "type": "string", "minLength": 1, "maxLength": 80,
    }
    task_delta["items"]["properties"]["link_type"] = {
        "type": "string",
        "enum": ["new_intent", "candidate", "task"],
        "description": (
            "Use new_intent for first mention/no exact ID; candidate/task only "
            "when work_items contains that exact ID."
        ),
    }
    task_delta["items"]["properties"]["formation_signal"]["description"] = (
        "Semantic lifecycle decision. task_confirmed for a clear durable "
        "request, approval, or assignment ready to register now, even without "
        "a named Agent; task_proposed only when whether/what to do is still "
        "being discussed."
    )
    task_delta["items"]["properties"]["execution_commitment"][
        "description"
    ] = (
        "Speech commitment only, never authorization: agent_handoff, "
        "proposer_commitment, approver_confirmation, request_only, "
        "cancellation, or none."
    )
    task_delta["items"]["properties"]["execution_triggers"] = {
        "type": "array", "minItems": 1, "maxItems": 4,
        "uniqueItems": True,
        "items": {"type": "string", "enum": [
            "none", "explicit_agent_handoff", "explicit_start",
            "explicit_continue", "explicit_no_wait", "actual_reschedule",
            "deadline_only", "approval_only",
        ]},
        "description": (
            "All observed execution-timing evidence. Do not discard an "
            "explicit start/no-wait merely because the same message has a "
            "deadline. The system selects the strongest trigger."
        ),
    }
    operation_item = copy.deepcopy(
        task_delta["items"]["properties"]["field_ops"]["items"]
    )
    scalar_operation = copy.deepcopy(operation_item)
    scalar_operation["properties"]["field"]["enum"] = [
        "title", "objective", "deliverable", "owner", "deadline", "priority",
    ]
    scalar_operation["properties"]["operation"]["enum"] = [
        "set", "supersede", "remove",
    ]
    collection_operation = copy.deepcopy(operation_item)
    collection_operation["properties"]["field"]["enum"] = [
        "participants", "scope", "inputs", "execution_steps",
        "acceptance_criteria", "constraints", "dependency", "risk",
    ]
    task_delta["items"]["properties"]["field_ops"]["items"] = {
        "anyOf": [scalar_operation, collection_operation],
    }
    task_delta["items"]["required"].append("intent_key")
    task_delta["items"]["required"].append("execution_triggers")

    # Keep one semantic_kind for no-task requests across the V6 boundary;
    # do not restore the legacy goal/operation/link/durability state machine.
    message_act = _strict_object({
        "act_type": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["act_type"]
        ),
        "semantic_kind": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["semantic_kind"]
        ),
        "evidence_message_ids": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["evidence_message_ids"]
        ),
        "confidence": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["confidence"]
        ),
    })

    observation = _strict_object({
        "message_id": {"type": "string", "minLength": 1},
        "message_acts": _array(message_act, max_items=6),
        "task_deltas": task_delta,
        "context_links": copy.deepcopy(delta_properties["context_links"]),
    })
    schema = _strict_object({
        "schema_version": {"type": "string", "enum": ["6.0"]},
        "message_results": {
            "type": "array", "minItems": 1, "maxItems": 12,
            "items": observation,
        },
    })
    # ``task_delta`` contains references inherited from the shared intent
    # schema. Ark rejects unresolved refs and has shown fragile support for
    # local definitions under concurrency, so publish a self-contained schema.
    return inline_local_schema_refs(
        schema, copy.deepcopy(delta_root.get("$defs") or {}),
    )

V6_INTENT_OUTPUT_SCHEMA = build_v6_output_schema()
__all__ = [
    "ActionProposalSet",
    "ACTION_ENVELOPE_SCHEMA",
    "ACTION_PROPOSAL_SET_SCHEMA",
    "EffectLevel",
    "ExecutionProposal",
    "InteractionProposal",
    "InteractionTimingBasis",
    "ObservedTaskDelta",
    "ParticipationAssessment",
    "PARTICIPATION_ASSESSMENT_SCHEMA",
    "StateProposal",
    "UnifiedIntentBatchV6",
    "UnifiedMessageObservation",
    "UnifiedMessageObservationV6",
    "V6_INTENT_OUTPUT_SCHEMA",
]
