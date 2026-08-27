from __future__ import annotations

"""V6 provider wire schemas and batch envelope compatibility exports."""

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    EffectLevel,
    ExecutionProposal,
    InteractionProposal,
    InteractionTimingBasis,
    ObservedTaskDelta,
    ParticipationAssessment,
    SemanticObservation,
    StateProposal,
    WorkReadinessAssessment,
)
from ..intent_shared.message_act_contract import MESSAGE_ACT_SCHEMA
from ..task_delta_contract import INTENT_DELTA_OUTPUT_SCHEMA
from .action_provider_schema import (
    ACTION_ENVELOPE_SCHEMA,
    ACTION_PROPOSAL_SET_SCHEMA,
    PARTICIPATION_ASSESSMENT_SCHEMA,
)
from .provider_schema import inline_local_schema_refs


class UnifiedIntentBatchV65(BaseModel):
    """V6.5 provider result containing facts and no action proposals."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["6.5"] = "6.5"
    message_results: list[SemanticObservation]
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


def build_v65_output_schema() -> dict[str, Any]:
    """Create the fact-only provider schema."""

    schema_version = "6.5"

    delta_root = copy.deepcopy(INTENT_DELTA_OUTPUT_SCHEMA)
    delta_properties = delta_root["properties"]
    task_delta = copy.deepcopy(delta_properties["task_deltas"])
    task_delta["description"] = (
        "Only durable state transitions. Empty for a chat-only answer, plan, "
        "comparison, Agent service result, or refinement of that result. A "
        "future real calendar request is durable even when scheduling fields "
        "are incomplete; preserve it as a proposed calendar_change delta."
    )
    task_delta["items"]["properties"]["intent_key"] = {
        "type": "string", "minLength": 1, "maxLength": 80,
    }
    task_delta["items"]["properties"]["link_type"] = {
        "type": "string",
        "enum": ["new_intent", "candidate", "task"],
        "description": (
            "Identity discriminator. new_intent has no existing object and "
            "uses create with a title; candidate/task requires the exact ID "
            "from work_items and cannot use create."
        ),
    }
    task_delta["items"]["properties"]["event_type"]["description"] = (
        "Lifecycle event, never normalized. new_intent uses create; existing "
        "work uses update/block/unblock/cancel/complete/decision. block means "
        "the same plan will resume after a dependency; a concrete plan "
        "rejected, replaced, forbidden, or marked obsolete uses cancel."
    )
    task_delta["items"]["properties"]["formation_signal"]["description"] = (
        "task_confirmed only when the current author explicitly requests, "
        "commits, or approves trackable work now. A stated need, desired final "
        "output, deadline, or specification alone is task_proposed/session; "
        "a named Agent is not required."
    )
    task_delta["items"]["properties"]["execution_commitment"][
        "description"
    ] = (
        "Speech commitment only, never authorization. proposer_commitment "
        "means the author personally promises to do the work (I will/I own), "
        "not 'give me' or a command to others. A decision authority finalizing "
        "or starting others' work is approver_confirmation."
    )
    task_delta["items"]["properties"]["user_execution_plan"]["description"] = (
        "user_defined only after the complete graph, ordering and final "
        "deliverable have been stated. A phase-by-phase graph still being "
        "assembled is user_guided; preserve all supplied topology."
    )
    evidence_property = "commitment_evidence"
    evidence_values = [
        "none", "explicit_agent_handoff", "explicit_start_request",
        "explicit_continue_request", "explicit_no_wait_request",
        "actual_reschedule_request", "deadline_only", "approval_only",
    ]
    task_delta["items"]["properties"][evidence_property] = {
        "type": "array", "minItems": 1, "maxItems": 4,
        "uniqueItems": True,
        "items": {"type": "string", "enum": evidence_values},
        "description": (
            "Speech evidence only, never an execution decision. An explicit "
            "Agent handoff is a current imperative/final graph handoff, not a "
            "phase assignment while the graph is still being described. "
            "explicit_start_request requires a present execution imperative "
            "or handoff. A bare need, desired output/deadline, incident priority "
            "classification, human assignment, cancellation or scope approval "
            "is non-start evidence unless a separate imperative is explicit."
        ),
    }
    operation_item = copy.deepcopy(
        task_delta["items"]["properties"]["field_ops"]["items"]
    )
    scalar_operation = copy.deepcopy(operation_item)
    scalar_operation["properties"]["field"]["enum"] = [
        "title", "objective", "deliverable", "owner", "accountable_owner",
        "execution_owner", "deadline", "priority",
    ]
    scalar_operation["properties"]["operation"]["enum"] = [
        "set", "supersede", "remove",
    ]
    collection_operation = copy.deepcopy(operation_item)
    collection_operation["properties"]["field"]["enum"] = [
        "participants", "reviewers", "approvers", "delivery_recipients",
        "scope", "inputs", "execution_steps",
        "acceptance_criteria", "constraints", "dependency", "risk",
    ]
    task_delta["items"]["properties"]["field_ops"]["items"] = {
        "anyOf": [scalar_operation, collection_operation],
    }
    task_delta["items"]["required"].append("intent_key")
    task_delta["items"]["required"].append(evidence_property)

    # Keep only the semantic fields needed by V6. ``durability`` describes the
    # current speech/service horizon. TaskDelta independently owns durable
    # state projection, so mixed incident reports do not need duplicate labels.
    message_act = _strict_object({
        "act_type": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["act_type"]
        ),
        "semantic_kind": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["semantic_kind"]
        ),
        "requested_service": {
            "type": "string",
            "enum": [
                "none", "information", "agent_recommendation",
                "agent_execution", "work_execution", "work_change", "coordination",
            ],
            "description": (
                "Explicit requested service as a speech fact, never an action: "
                "agent_recommendation asks which Agent could help; "
                "agent_execution addresses a named Agent for a current result; "
                "work_execution asks GM/a capability-role Agent to start or continue durable work, including a timed incident step."
            ),
        },
        "durability": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["durability"]
        ),
        "evidence_message_ids": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["evidence_message_ids"]
        ),
        "confidence": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["confidence"]
        ),
    })
    message_act["properties"]["semantic_kind"]["description"] = (
        "one_shot_action=chat result; durable_work/task_update=persisted work."
    )
    message_act["properties"]["durability"] = {
        "type": "string",
        "oneOf": [
            {"const": "immediate", "description": (
                "Current-chat Agent answer, plan, report, summary, comparison, or draft."
            )},
            {"const": "session", "description": (
                "Agent roles/rules and later refinements, or facts/preferences for a later reply."
            )},
            {"const": "durable", "description": (
                "Separate tracked delivery or future acceptance; never complexity alone."
            )},
            {"const": "scheduled", "description": (
                "Actual calendar create/update/cancel; a draft schedule is immediate."
            )},
        ],
    }

    observation = _strict_object({
        "message_id": {"type": "string", "minLength": 1},
        "message_acts": _array(message_act, max_items=6),
        "task_deltas": task_delta,
        "context_links": copy.deepcopy(delta_properties["context_links"]),
    })
    schema = _strict_object({
        "schema_version": {"type": "string", "enum": [schema_version]},
        "message_results": {
            "type": "array", "minItems": 1, "maxItems": 12,
            "items": observation,
        },
    })
    # Ark rejects unresolved refs and has shown fragile support for
    # local definitions under concurrency, so publish a self-contained schema.
    return inline_local_schema_refs(
        schema, copy.deepcopy(delta_root.get("$defs") or {}),
    )

V65_INTENT_OUTPUT_SCHEMA = build_v65_output_schema()
__all__ = [
    "ActionDecision",
    "ActionProposalSet",
    "ACTION_ENVELOPE_SCHEMA",
    "ACTION_PROPOSAL_SET_SCHEMA",
    "EffectLevel",
    "ExecutionProposal",
    "InteractionProposal",
    "InteractionTimingBasis",
    "ObservedTaskDelta",
    "ParticipationAssessment",
    "SemanticObservation",
    "PARTICIPATION_ASSESSMENT_SCHEMA",
    "StateProposal",
    "UnifiedIntentBatchV65",
    "V65_INTENT_OUTPUT_SCHEMA",
    "WorkReadinessAssessment",
]
