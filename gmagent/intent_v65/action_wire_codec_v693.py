from __future__ import annotations

"""Lossless V6.9.3 aliases for the Action Arbiter provider wire."""

from copy import deepcopy
from typing import Any

from .compact_wire_schema import decode_object_keys, rename_object_keys
from .action_approval_schema import constrain_approval_schema


ROOT_KEYS = {
    "participation": "p", "work_readiness": "w",
    "interaction": "i", "execution": "e",
}
PARTICIPATION_KEYS = {
    "disposition": "d", "basis": "b", "human_coverage": "h",
    "silence_risk": "s", "interruption_cost": "c", "basis_summary": "r",
}
READINESS_KEYS = {
    "source_delta_index": "i", "status": "s",
    "collaboration_state": "c", "gaps": "g",
}
INTERACTION_KEYS = {
    "action": "a", "purpose": "p", "timing_basis": "t",
    "target_scope": "s", "source_delta_indexes": "d",
    "target_agent_refs": "g", "message_draft": "m",
    "answer_evidence": "b",
}
EXECUTION_KEYS = {
    "action": "a", "source_delta_indexes": "d",
    "target_agent_refs": "g", "effect_level": "l", "instruction": "i",
}


def compact_action_schema(domain_schema: dict[str, Any]) -> dict[str, Any]:
    schema = deepcopy(domain_schema)
    properties = schema["properties"]
    rename_object_keys(properties["participation"], PARTICIPATION_KEYS)
    rename_object_keys(properties["work_readiness"]["items"], READINESS_KEYS)
    for variant in _object_variants(properties["interaction"]):
        rename_object_keys(variant, INTERACTION_KEYS)
    for variant in _object_variants(properties["execution"]["items"]):
        rename_object_keys(variant, EXECUTION_KEYS)
    rename_object_keys(schema, ROOT_KEYS)
    constrain_approval_schema(schema, compact=True)
    return schema


def decode_compact_action_output(value: Any) -> Any:
    result = decode_object_keys(value, ROOT_KEYS)
    if not isinstance(result, dict):
        return result
    result["participation"] = decode_object_keys(
        result.get("participation"), PARTICIPATION_KEYS,
    )
    if isinstance(result.get("work_readiness"), list):
        result["work_readiness"] = [
            decode_object_keys(item, READINESS_KEYS)
            for item in result["work_readiness"]
        ]
    result["interaction"] = decode_object_keys(
        result.get("interaction"), INTERACTION_KEYS,
    )
    if isinstance(result.get("execution"), list):
        result["execution"] = [
            decode_object_keys(item, EXECUTION_KEYS)
            for item in result["execution"]
        ]
    return result


def _object_variants(schema: dict[str, Any]) -> list[dict[str, Any]]:
    if schema.get("type") == "object":
        return [schema]
    return [
        item for item in schema.get("anyOf") or []
        if item.get("type") == "object"
    ]


__all__ = ["compact_action_schema", "decode_compact_action_output"]
