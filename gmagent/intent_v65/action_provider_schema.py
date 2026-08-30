from __future__ import annotations

"""Data-only provider schemas for the V6 action wire contract."""

import copy
from typing import Any

from .action_interaction_schema import constrain_interaction_purposes
from .action_timing_schema import (
    collaboration_state_schema,
    interaction_purpose_schema,
)
from .participation_window_schema import participation_window_fields


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False,
        "required": list(properties), "properties": properties,
    }


def _array(item: dict[str, Any], *, max_items: int = 12) -> dict[str, Any]:
    return {"type": "array", "maxItems": max_items, "items": item}


def _common(actions: list[str]) -> dict[str, Any]:
    return {
        "proposal_id": {"type": "string", "minLength": 1, "maxLength": 96},
        "action": {"type": "string", "enum": actions},
        "source_delta_indexes": _array({"type": "integer", "minimum": 0}),
        "target_agent_refs": {
            **_array({"type": "string"}),
            "description": (
                "Exact Agent IDs only. Empty for direct answers, clarification, "
                "authorization requests, coordination and risk reminders."
            ),
        },
        "evidence_message_ids": _array({"type": "string"}),
        "reason_code": {"type": "string", "minLength": 1, "maxLength": 256},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    }


def build_action_proposal_set_schema() -> dict[str, Any]:
    interaction = _strict_object({
        "action": {"type": "string", "enum": [
            "direct_answer", "ask_clarification", "request_authorization",
            "notify_coordination", "risk_reminder", "suggest_agent_task",
            "propose_execution_plan",
        ]},
        "purpose": interaction_purpose_schema(),
        "timing_basis": {"type": "string", "enum": [
            "explicit_user_question", "blocking_clarification", "urgent_risk",
            "explicit_agent_recommendation_request",
            "explicit_agent_handoff_confirmation", "mature_unowned_work",
        ]},
        "target_scope": {"type": "string", "enum": ["group", "private"]},
        "source_delta_indexes": _array({"type": "integer", "minimum": 0}),
        "target_agent_refs": _array({"type": "string"}),
        "evidence_message_ids": _array({"type": "string"}),
        "reason_code": {"type": "string", "minLength": 1, "maxLength": 256},
        "message_draft": {"type": ["string", "null"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })
    constrain_interaction_purposes(interaction)
    invoke = _common(["invoke_agent"])
    invoke["source_delta_indexes"] = _array(
        {"type": "integer", "minimum": 0}, max_items=0,
    )
    invoke["target_agent_refs"]["minItems"] = 1
    invoke.update({
        "effect_level": {"type": "string", "enum": ["read_only"]},
        "instruction": {"type": "string", "minLength": 1},
    })
    durable = _common([
        "dispatch_agent", "decompose_task",
        "dispatch_execution_graph", "request_approval", "stop_execution",
    ])
    durable.update({
        "effect_level": {"type": "string", "enum": [
            "none", "read_only", "internal_reversible",
            "external_reversible", "privileged", "destructive",
        ]},
        "instruction": {"type": "null"},
    })
    return _strict_object({
        "interaction": {"anyOf": [interaction, {"type": "null"}]},
        "execution": _array({
            "anyOf": [_strict_object(invoke), _strict_object(durable)],
        }),
    })


PARTICIPATION_ASSESSMENT_SCHEMA = _strict_object({
    "disposition": {
        "type": "string",
        "enum": ["act_now", "defer", "wait_human", "silent"],
        "description": (
            "Single collaboration timing decision. act_now requires a concrete "
            "interaction or execution; defer/wait_human/silent have no action."
        ),
    },
    "basis": {"type": "string", "enum": [
        "explicit_request", "answerable_question", "blocking_ambiguity",
        "cross_role_blocker", "handoff_ready", "urgent_risk", "no_added_value",
    ]},
    "human_coverage": {
        "type": "string",
        "enum": [
            "none", "in_progress", "covered_by_human", "not_applicable",
        ],
        "description": (
            "Whether a human already supplies the response or performs the "
            "needed next action. covered_by_human forbids an action now; it "
            "does not mean that discussion or planning is merely complete."
        ),
    },
    **participation_window_fields(),
    "silence_risk": {"type": "string", "enum": [
        "high", "medium", "low", "none",
    ]},
    "interruption_cost": {"type": "string", "enum": [
        "high", "medium", "low",
    ]},
    "basis_evidence_message_ids": _array({"type": "string"}),
    "basis_summary": {"type": "string", "maxLength": 720},
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
})
ACTION_PROPOSAL_SET_SCHEMA = build_action_proposal_set_schema()


def build_action_envelope_schema() -> dict[str, Any]:
    proposals = ACTION_PROPOSAL_SET_SCHEMA["properties"]
    return _strict_object({
        "message_id": {"type": "string", "minLength": 1},
        "participation": copy.deepcopy(PARTICIPATION_ASSESSMENT_SCHEMA),
        "work_readiness": _array(_strict_object({
            "source_delta_index": {"type": "integer", "minimum": 0},
            "status": {"type": "string", "enum": [
                "ready", "needs_information", "needs_authorization",
                "human_covered", "blocked", "not_applicable",
            ]},
            "collaboration_state": collaboration_state_schema(),
            "gaps": _array({"type": "string"}, max_items=8),
            "evidence_message_ids": _array({"type": "string"}),
            "summary": {"type": "string", "maxLength": 720},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        })),
        "interaction": copy.deepcopy(proposals["interaction"]),
        "execution": copy.deepcopy(proposals["execution"]),
    })
ACTION_ENVELOPE_SCHEMA = build_action_envelope_schema()


__all__ = [
    "ACTION_ENVELOPE_SCHEMA", "ACTION_PROPOSAL_SET_SCHEMA",
    "PARTICIPATION_ASSESSMENT_SCHEMA", "build_action_envelope_schema",
    "build_action_proposal_set_schema",
]
