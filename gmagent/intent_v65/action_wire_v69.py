from __future__ import annotations

"""Outcome-first V6.9 action wire and deterministic domain projection."""

from copy import deepcopy
from typing import Any

from .action_envelope import ActionDecisionEnvelope, parse_action_envelope_data
from .action_schema_scope import scoped_action_schema
from .contracts import SemanticObservation


_PARTICIPATION_FIELDS = {
    "disposition", "basis", "human_coverage", "silence_risk",
    "interruption_cost", "basis_summary",
}
_READINESS_FIELDS = {
    "source_delta_index", "status", "collaboration_state", "gaps",
}
_INTERACTION_FIELDS = {
    "action", "purpose", "timing_basis", "target_scope",
    "source_delta_indexes", "target_agent_refs", "message_draft", "answer_evidence",
}
_EXECUTION_FIELDS = {
    "action", "source_delta_indexes", "target_agent_refs", "effect_level",
    "instruction",
}


def scoped_sparse_action_schema(
    observation: SemanticObservation,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reuse all V6.8 capability scopes, then remove derived wire fields."""

    schema = scoped_action_schema(observation, payload)
    properties = schema["properties"]
    properties.pop("message_id", None)
    _retain(properties["participation"], _PARTICIPATION_FIELDS)
    properties["participation"]["properties"]["basis_summary"][
        "maxLength"
    ] = 180
    _retain(properties["work_readiness"]["items"], _READINESS_FIELDS)
    interaction = properties["interaction"]
    if "anyOf" in interaction:
        for variant in interaction["anyOf"]:
            if variant.get("type") == "object":
                _retain(variant, _INTERACTION_FIELDS)
    elif interaction.get("type") == "object":
        _retain(interaction, _INTERACTION_FIELDS)
    execution_items = properties["execution"]["items"]
    for container in execution_items.get("anyOf") or [execution_items]:
        _retain(container, _EXECUTION_FIELDS)
    schema["required"] = [key for key in schema["required"] if key != "message_id"]
    return schema


def project_sparse_action(
    raw: dict[str, Any],
    observation: SemanticObservation,
    *, acknowledgement_delta_indexes=frozenset(),
) -> ActionDecisionEnvelope:
    """Expand technical audit mirrors without selecting or changing an action."""

    message_id = observation.message_id
    participation = dict(raw.get("participation") or {})
    participation.update({
        "basis_evidence_message_ids": [message_id],
        "basis_summary": str(participation.get("basis_summary") or ""),
        "confidence": 1.0,
    })
    readiness = [
        {
            **item,
            "evidence_message_ids": [message_id],
            "summary": "",
            "confidence": 1.0,
        }
        for item in raw.get("work_readiness") or []
    ]
    interaction = raw.get("interaction")
    if interaction is not None:
        interaction = {
            **interaction,
            "evidence_message_ids": [message_id],
            "reason_code": str(interaction.get("purpose") or "interaction"),
            "confidence": 1.0,
        }
    execution = [
        {
            **item,
            "proposal_id": (
                f"v69:{message_id}:{index}:{item.get('action') or 'execution'}"
            ),
            "evidence_message_ids": [message_id],
            "reason_code": str(item.get("action") or "execution"),
            "confidence": 1.0,
        }
        for index, item in enumerate(raw.get("execution") or [])
    ]
    return parse_action_envelope_data({
        "message_id": message_id,
        "participation": participation,
        "work_readiness": readiness,
        "interaction": interaction,
        "execution": execution,
    }, acknowledgement_delta_indexes=acknowledgement_delta_indexes)


def _retain(schema: dict[str, Any], allowed: set[str]) -> None:
    properties = schema.get("properties") or {}
    schema["properties"] = {
        key: deepcopy(value) for key, value in properties.items() if key in allowed
    }
    schema["required"] = [
        key for key in schema.get("required") or [] if key in allowed
    ]


__all__ = ["project_sparse_action", "scoped_sparse_action_schema"]
