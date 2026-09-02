from __future__ import annotations

"""Provider schema for one V7.3 identity-and-native-fact observation."""

import copy
from typing import Any

from ..intent_shared.message_act_contract import MESSAGE_ACT_SCHEMA
from ..task_delta_contract import INTENT_DELTA_OUTPUT_SCHEMA
from .unified_contract import UnifiedNativeContractBodyV73
from .unified_commitment import LifecycleCommitmentV73
from .unified_context import directory_refs, native_fact_index, visible_evidence_ids
from .unified_schema_scope import scope_directory_values


def build_unified_native_schema(payload: dict[str, Any]) -> dict[str, Any]:
    rich = copy.deepcopy(INTENT_DELTA_OUTPUT_SCHEMA)
    delta = rich["properties"]["task_deltas"]["items"]
    act = _act_schema()
    ephemeral_act = copy.deepcopy(act)
    ephemeral_act["properties"]["durability"] = {
        "type": "string", "enum": ["immediate", "session"],
    }
    durable_act = copy.deepcopy(act)
    durable_act["properties"]["durability"] = {
        "type": "string", "enum": ["durable", "scheduled"],
    }

    contract_root = UnifiedNativeContractBodyV73.model_json_schema()
    definitions = {
        **copy.deepcopy(rich.get("$defs") or {}),
        **copy.deepcopy(contract_root.get("$defs") or {}),
    }
    contract = {
        key: copy.deepcopy(value)
        for key, value in contract_root.items() if key != "$defs"
    }
    definitions["UnifiedNativeContractBodyV73"] = contract
    # Sparse absence is exactly an empty channel; forcing every empty array
    # caused valid DeepSeek observations to fail and increased output tokens.
    contract["required"] = []
    fact_ids, _ = native_fact_index(payload)
    if not fact_ids:
        contract["properties"]["remove_fact_ids"]["maxItems"] = 0
    else:
        contract["properties"]["remove_fact_ids"]["items"] = {
            "type": "string", "enum": sorted(fact_ids),
        }
    evidence_ids = visible_evidence_ids(payload)
    scope_directory_values(definitions, directory_refs(payload))

    body = _delta_body_schema(delta)
    body["properties"]["prior_evidence_message_ids"]["items"] = {
        "type": "string",
        "enum": sorted(evidence_ids) or ["__no_evidence__"],
    }
    body["properties"]["native_contract"] = {
        "$ref": "#/$defs/UnifiedNativeContractBodyV73",
    }
    body["required"].append("native_contract")
    exact_refs = _work_refs(payload)
    new_event = _object({
        "act": durable_act,
        "parent_work_ref": {
            "type": ["string", "null"], "enum": [None, *exact_refs],
        },
        "delta": body,
    })
    existing_events = copy.deepcopy(delta["properties"]["event_type"])
    existing_events["enum"] = [
        item for item in existing_events.get("enum") or [] if item != "create"
    ]
    existing_event = _object({
        "act": durable_act,
        "work_ref": {
            "type": "string", "enum": exact_refs or ["__no_existing_work__"],
        },
        "event_type": existing_events,
        "delta": copy.deepcopy(body),
    })
    context_refs = [
        *exact_refs,
        *(
            f"session_execution:{item.get('message_id')}"
            for item in payload.get("session_agent_executions") or []
            if isinstance(item, dict) and item.get("message_id")
        ),
    ]
    relation = rich["properties"]["context_links"]["items"]["properties"]
    observation_properties: dict[str, Any] = {
        "message_index": {
            "type": "integer", "minimum": 0,
            "maximum": max(0, len(payload.get("messages") or []) - 1),
        },
        "reference_resolution": {
            "type": "string",
            "enum": ["not_applicable", "unique", "ambiguous", "unresolved"],
        },
        "human_followup_state": {
            "type": "string",
            "enum": ["none", "promised", "in_progress", "waiting", "abandoned"],
        },
    }
    if _execution_followup_applicable(payload):
        observation_properties["execution_followup"] = {
            "type": "string",
            "enum": [
                "none", "status_query", "result_query", "failure_query",
                "retry", "cancel", "reassign", "compatible_update",
                "destructive_change", "followup_work",
            ],
        }
    observation_properties["ephemeral_events"] = _array(
        _object({"act": ephemeral_act}), 6,
    )
    observation_properties["new_work_events"] = _array(new_event, 6)
    if exact_refs:
        observation_properties["existing_work_events"] = _array(
            existing_event, 6,
        )
    if context_refs:
        observation_properties["context_links"] = _array(_object({
            "work_ref": {"type": "string", "enum": context_refs},
            "relation": copy.deepcopy(relation["relation"]),
            "confidence": copy.deepcopy(relation["confidence"]),
        }), 12)
    count = max(1, min(len(payload.get("messages") or []), 12))
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["message_results"],
        "properties": {
            "message_results": {
                "type": "array", "minItems": count, "maxItems": count,
                "items": _object(observation_properties),
            },
        },
        "$defs": definitions,
    }


def _act_schema() -> dict[str, Any]:
    requested_service = {
        "type": "string",
        "enum": [
            "none", "information", "agent_recommendation",
            "agent_execution", "work_execution", "work_change", "coordination",
        ],
    }
    return _object({
        "act_type": copy.deepcopy(MESSAGE_ACT_SCHEMA["properties"]["act_type"]),
        "semantic_kind": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["semantic_kind"]
        ),
        "requested_service": requested_service,
        "durability": copy.deepcopy(
            MESSAGE_ACT_SCHEMA["properties"]["durability"]
        ),
    })


def _delta_body_schema(rich: dict[str, Any]) -> dict[str, Any]:
    properties = rich["properties"]
    schema = _object({
        "task_kind": copy.deepcopy(properties["task_kind"]),
        "required_capabilities": copy.deepcopy(properties["required_capabilities"]),
        "lifecycle_commitment": {
            "type": "string",
            "enum": list(LifecycleCommitmentV73.__args__),
        },
        "delivery_coverage": {
            "type": "string",
            "enum": [
                "not_applicable", "uncovered", "partially_covered",
                "integration_uncovered", "fully_covered",
            ],
        },
        "user_execution_plan": copy.deepcopy(properties["user_execution_plan"]),
        "prior_evidence_message_ids": _array({"type": "string"}, 48),
        "confidence": copy.deepcopy(properties["confidence"]),
        "intent_key": {"type": "string", "minLength": 1, "maxLength": 80},
    })
    return schema


def _work_refs(payload: dict[str, Any]) -> list[str]:
    available = {
        f"{item.get('type')}:{item.get('id')}"
        for collection in ("work_items", "active_work_index")
        for item in payload.get(collection) or []
        if isinstance(item, dict) and item.get("type") in {"candidate", "task"}
        and item.get("id")
    }
    recalled = [
        str(ref)
        for message in payload.get("messages") or []
        if isinstance(message, dict)
        for ref in message.get("candidate_work_refs") or []
        if str(ref) in available
    ]
    return list(dict.fromkeys(recalled or sorted(available)))


def _execution_followup_applicable(payload: dict[str, Any]) -> bool:
    return any(
        isinstance(item, dict) and item.get("type") == "task"
        for collection in ("work_items", "active_work_index")
        for item in payload.get(collection) or []
    )


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False,
        "required": list(properties), "properties": properties,
    }


def _array(item: dict[str, Any], max_items: int) -> dict[str, Any]:
    return {"type": "array", "maxItems": max_items, "items": item}


__all__ = ["build_unified_native_schema"]
