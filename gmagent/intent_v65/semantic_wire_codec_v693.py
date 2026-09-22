from __future__ import annotations

"""Lossless V6.9.3 aliases for the semantic provider wire."""

import json
from copy import deepcopy
from typing import Any

from .compact_wire_schema import decode_object_keys, rename_object_keys
from .contracts import UnifiedIntentBatchV65
from .semantic_wire_v69 import parse_sparse_semantic_output
from .semantic_work_ref_v693 import (
    combine_work_reference_fields,
    expand_context_work_reference,
    expand_delta_work_reference,
)
from .wire_json import load_wire_json


ROOT_KEYS = {"message_results": "r"}
RESULT_KEYS = {
    "message_index": "i", "message_acts": "a",
    "execution_followup": "e", "task_deltas": "d", "context_links": "l",
}
ACT_KEYS = {
    "act_type": "t", "semantic_kind": "k",
    "requested_service": "s", "durability": "u",
}
DELTA_KEYS = {
    "current_instruction": "ci",
    "event_type": "ev", "work_ref": "w",
    "parent": "p", "task_kind": "k", "required_capabilities": "c",
    "formation_signal": "f", "execution_commitment": "x",
    "commitment_evidence": "q", "delivery_coverage": "h", "field_ops": "o",
    "user_execution_plan": "g", "prior_evidence_message_ids": "r",
    "confidence": "n", "intent_key": "y",
}
PARENT_KEYS = {"link_type": "lt", "link_id": "id"}
FIELD_OPERATION_KEYS = {"field": "f", "operation": "o", "value": "v"}
CONTEXT_LINK_KEYS = {
    "work_ref": "w", "relation": "r", "confidence": "n",
}


def compact_semantic_schema(domain_schema: dict[str, Any]) -> dict[str, Any]:
    schema = deepcopy(domain_schema)
    combine_work_reference_fields(schema)
    result = schema["properties"]["message_results"]["items"]
    act = result["properties"]["message_acts"]["items"]
    delta = result["properties"]["task_deltas"]["items"]
    from ..lifecycle_contract.instruction_wire import compact_constraints
    compact_constraints(domain_schema["properties"]["message_results"]["items"]["properties"]["task_deltas"]["items"], delta)
    parent = _object_variant(delta["properties"]["parent"])
    field_op = delta["properties"]["field_ops"]["items"]
    context_link = result["properties"]["context_links"]["items"]
    rename_object_keys(act, ACT_KEYS)
    rename_object_keys(parent, PARENT_KEYS)
    for operation_shape in field_op.get("anyOf", [field_op]):
        rename_object_keys(operation_shape, FIELD_OPERATION_KEYS)
    rename_object_keys(delta, DELTA_KEYS)
    rename_object_keys(context_link, CONTEXT_LINK_KEYS)
    rename_object_keys(result, RESULT_KEYS)
    rename_object_keys(schema, ROOT_KEYS)
    return schema


def decode_compact_semantic_output(value: Any) -> Any:
    root = decode_object_keys(value, ROOT_KEYS)
    if not isinstance(root, dict):
        return root
    results = root.get("message_results")
    if isinstance(results, list):
        root["message_results"] = [_decode_result(item) for item in results]
    return root


def parse_compact_semantic_output(
    raw: str,
    payload: dict[str, Any],
    domain_schema: dict[str, Any],
) -> UnifiedIntentBatchV65:
    data = load_wire_json(
        raw, version="V6.9.3", repair_missing_property_separators=True,
    )
    expanded = decode_compact_semantic_output(data)
    return parse_sparse_semantic_output(
        json.dumps(expanded, ensure_ascii=False, separators=(",", ":")),
        payload,
        domain_schema,
    )


def _decode_result(value: Any) -> Any:
    result = decode_object_keys(value, RESULT_KEYS)
    if not isinstance(result, dict):
        return result
    if isinstance(result.get("message_acts"), list):
        result["message_acts"] = [
            decode_object_keys(item, ACT_KEYS)
            for item in result["message_acts"]
        ]
    if isinstance(result.get("task_deltas"), list):
        result["task_deltas"] = [
            _decode_delta(item) for item in result["task_deltas"]
        ]
    if isinstance(result.get("context_links"), list):
        result["context_links"] = [
            expand_context_work_reference(
                decode_object_keys(item, CONTEXT_LINK_KEYS)
            )
            for item in result["context_links"]
        ]
    return result


def _decode_delta(value: Any) -> Any:
    delta = decode_object_keys(value, DELTA_KEYS)
    if not isinstance(delta, dict):
        return delta
    delta = expand_delta_work_reference(delta)
    delta["parent"] = decode_object_keys(delta.get("parent"), PARENT_KEYS)
    if isinstance(delta.get("field_ops"), list):
        delta["field_ops"] = [
            decode_object_keys(item, FIELD_OPERATION_KEYS)
            for item in delta["field_ops"]
        ]
    return delta


def _object_variant(schema: dict[str, Any]) -> dict[str, Any]:
    if schema.get("type") == "object":
        return schema
    return next(
        item for item in schema.get("anyOf") or []
        if item.get("type") == "object"
    )


__all__ = [
    "compact_semantic_schema",
    "decode_compact_semantic_output",
    "parse_compact_semantic_output",
]
