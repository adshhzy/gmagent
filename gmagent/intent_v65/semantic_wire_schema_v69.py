from __future__ import annotations

"""Provider-portable sparse schema for the V6.9 semantic wire."""

import copy
from typing import Any

from .contracts import V65_INTENT_OUTPUT_SCHEMA
from .provider_schema import inline_local_schema_refs
from .semantic_identity_schema import runtime_work_ids, typed_id_constraint


_SCALAR_FIELDS = [
    "title", "objective", "deliverable", "owner", "accountable_owner",
    "execution_owner", "deadline", "priority",
]
_COLLECTION_FIELDS = [
    "participants", "reviewers", "approvers", "delivery_recipients",
    "scope", "inputs", "execution_steps", "acceptance_criteria",
    "constraints", "dependency", "risk",
]


def object_schema(
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties) if required is None else required,
        "properties": properties,
    }


def array_schema(item: dict[str, Any], *, max_items: int = 12) -> dict[str, Any]:
    return {"type": "array", "maxItems": max_items, "items": item}


def build_sparse_semantic_schema(payload: dict[str, Any]) -> dict[str, Any]:
    """Build a compact schema without repeated derived metadata."""

    rich = copy.deepcopy(V65_INTENT_OUTPUT_SCHEMA)
    observation = rich["properties"]["message_results"]["items"]
    rich_delta = observation["properties"]["task_deltas"]["items"]
    parent = object_schema({
        "link_type": copy.deepcopy(rich_delta["properties"]["parent_link_type"]),
        "link_id": {"type": "string", "minLength": 1},
    })
    delta = object_schema({
        "event_type": copy.deepcopy(rich_delta["properties"]["event_type"]),
        "link_type": copy.deepcopy(rich_delta["properties"]["link_type"]),
        "link_id": copy.deepcopy(rich_delta["properties"]["link_id"]),
        "parent": {"anyOf": [parent, {"type": "null"}]},
        "task_kind": copy.deepcopy(rich_delta["properties"]["task_kind"]),
        "required_capabilities": copy.deepcopy(rich_delta["properties"]["required_capabilities"]),
        "formation_signal": copy.deepcopy(rich_delta["properties"]["formation_signal"]),
        "execution_commitment": copy.deepcopy(rich_delta["properties"]["execution_commitment"]),
        "commitment_evidence": copy.deepcopy(rich_delta["properties"]["commitment_evidence"]),
        "field_ops": array_schema(_field_operation_schema(), max_items=24),
        "user_execution_plan": copy.deepcopy(rich_delta["properties"]["user_execution_plan"]),
        "prior_evidence_message_ids": array_schema({"type": "string"}, max_items=12),
        "confidence": copy.deepcopy(rich_delta["properties"]["confidence"]),
        "intent_key": copy.deepcopy(rich_delta["properties"]["intent_key"]),
    })
    sparse_observation = object_schema({
        "message_id": {"type": "string", "minLength": 1},
        "message_acts": array_schema(_message_act_schema(observation), max_items=6),
        "task_deltas": array_schema(delta, max_items=6),
        "context_links": array_schema(_context_link_schema(observation), max_items=12),
    })
    message_count = max(1, min(len(payload.get("messages") or []), 12))
    schema = object_schema({
        "schema_version": {"type": "string", "enum": ["6.9"]},
        "message_results": {
            "type": "array",
            "minItems": message_count,
            "maxItems": message_count,
            "items": sparse_observation,
        },
    })
    schema = inline_local_schema_refs(schema, copy.deepcopy(rich.get("$defs") or {}))
    _scope_sparse_identity(schema, payload)
    return schema


def _field_operation_schema() -> dict[str, Any]:
    # One shape is more reliable than nested scalar/collection anyOf on
    # DeepSeek's strict tool path. Derived evidence/conflict keys stay out.
    result = object_schema({
        "field": {"type": "string", "enum": [*_SCALAR_FIELDS, *_COLLECTION_FIELDS]},
        "operation": {"type": "string", "enum": ["add", "set", "supersede", "remove"]},
        "value": {"type": ["string", "null"]},
        "semantic_key": {"type": "string"},
        "target_fact_ids": array_schema({"type": "string"}, max_items=12),
    })
    result["allOf"] = [{
        "if": {"properties": {"field": {"enum": _SCALAR_FIELDS}}, "required": ["field"]},
        "then": {"properties": {"operation": {"enum": ["set", "supersede", "remove"]}}},
    }]
    return result


def _message_act_schema(observation: dict[str, Any]) -> dict[str, Any]:
    rich_act = observation["properties"]["message_acts"]["items"]
    keys = ("act_type", "semantic_kind", "requested_service", "durability")
    return object_schema({key: copy.deepcopy(rich_act["properties"][key]) for key in keys})


def _context_link_schema(observation: dict[str, Any]) -> dict[str, Any]:
    rich_link = observation["properties"]["context_links"]["items"]
    keys = ("link_type", "link_id", "relation", "confidence")
    return object_schema({key: copy.deepcopy(rich_link["properties"][key]) for key in keys})


def _scope_sparse_identity(schema: dict[str, Any], payload: dict[str, Any]) -> None:
    observation = schema["properties"]["message_results"]["items"]
    delta = observation["properties"]["task_deltas"]["items"]
    links = observation["properties"]["context_links"]
    work_ids = runtime_work_ids(payload)
    existing_ids = [*work_ids["candidate"], *work_ids["task"]]
    properties = delta["properties"]
    if not existing_ids:
        properties["link_type"]["enum"] = ["new_intent"]
        properties["link_id"]["enum"] = [None]
        properties["event_type"]["enum"] = ["create"]
    else:
        properties["link_type"]["enum"] = [
            "new_intent",
            *(["candidate"] if work_ids["candidate"] else []),
            *(["task"] if work_ids["task"] else []),
        ]
        properties["link_id"]["enum"] = [None, *existing_ids]
        delta["allOf"] = [
            typed_id_constraint("new_intent", [None], create=True),
            *([typed_id_constraint("candidate", work_ids["candidate"])] if work_ids["candidate"] else []),
            *([typed_id_constraint("task", work_ids["task"])] if work_ids["task"] else []),
        ]
    all_ids = [*work_ids["goal"], *work_ids["candidate"], *work_ids["task"]]
    if not all_ids:
        links["maxItems"] = 0
        return
    link_item = links["items"]
    available = [kind for kind in ("goal", "candidate", "task") if work_ids[kind]]
    link_item["properties"]["link_type"]["enum"] = available
    link_item["properties"]["link_id"]["enum"] = all_ids
    link_item["allOf"] = [typed_id_constraint(kind, work_ids[kind]) for kind in available]


__all__ = ["array_schema", "build_sparse_semantic_schema", "object_schema"]
