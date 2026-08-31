from __future__ import annotations

"""V6.11 typed semantic boundary with lossless V6.5 domain projection.

The provider cannot attach a TaskDelta to an ephemeral event.  New work and
existing-work mutations also have different object shapes, so identity and
lifecycle combinations are valid by construction instead of being repaired
after generation.
"""

import copy
import json
from typing import Any

from pydantic import ValidationError

from ..domain_contracts import SemanticObservation
from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .contracts import UnifiedIntentBatchV65, V65_INTENT_OUTPUT_SCHEMA
from .observation_evidence import validate_observation_evidence
from .provider_schema import inline_local_schema_refs
from .schema_validation import validate_schema_data
from .semantic_candidate_scope import provider_work_ids
from .semantic_scenario_scope import execution_followup_applicable, execution_followup_schema
from .semantic_wire_context_v611 import build_context_link_schema, project_context_link
from .semantic_wire_operations_v611 import (
    fact_operation_schema,
)
from .semantic_wire_projection_v69 import project_sparse_observation


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _array(item: dict[str, Any], *, max_items: int = 12) -> dict[str, Any]:
    return {"type": "array", "maxItems": max_items, "items": item}


def build_typed_semantic_schema(payload: dict[str, Any]) -> dict[str, Any]:
    rich = copy.deepcopy(V65_INTENT_OUTPUT_SCHEMA)
    rich_observation = rich["properties"]["message_results"]["items"]
    rich_delta = rich_observation["properties"]["task_deltas"]["items"]
    act = _act_schema(rich_observation)
    ephemeral_act = copy.deepcopy(act)
    ephemeral_act["properties"]["durability"] = {
        "type": "string", "enum": ["immediate", "session"],
    }
    durable_act = copy.deepcopy(act)
    durable_act["properties"]["durability"] = {
        "type": "string", "enum": ["durable", "scheduled"],
    }
    delta = _delta_body_schema(rich_delta)
    existing_events = copy.deepcopy(rich_delta["properties"]["event_type"])
    existing_events["enum"] = [
        value for value in existing_events.get("enum") or [] if value != "create"
    ]
    work_ids = provider_work_ids(payload)
    exact_refs = [
        f"{kind}:{work_id}"
        for kind in ("candidate", "task")
        for work_id in work_ids[kind]
    ]
    new_event = _object({
        "act": durable_act,
        "parent_work_ref": {
            "type": ["string", "null"],
            "enum": [None, *exact_refs],
        },
        "delta": delta,
    })
    existing_event = _object({
        "act": durable_act,
        "work_ref": {
            "type": "string",
            "enum": exact_refs or ["__no_existing_work__"],
        },
        "event_type": existing_events,
        "delta": delta,
    })
    context_item, context_max = build_context_link_schema(
        rich_observation["properties"]["context_links"]["items"],
        payload, exact_refs,
    )
    observation_properties = {
        "message_index": {
            "type": "integer", "minimum": 0,
            "maximum": max(0, len(payload.get("messages") or []) - 1),
        },
        "ephemeral_events": _array(_object({"act": ephemeral_act}), max_items=6),
        "new_work_events": _array(new_event, max_items=6),
    }
    # Impossible channels are absent from the provider contract.  Keeping an
    # empty array in the schema still asks the model to reason about a channel
    # that has no valid member and proved unreliable across providers.
    if exact_refs:
        observation_properties["existing_work_events"] = _array(
            existing_event, max_items=6,
        )
    if context_max:
        observation_properties["context_links"] = _array(
            context_item, max_items=context_max,
        )
    if execution_followup_applicable(payload):
        observation_properties["execution_followup"] = execution_followup_schema()
    count = max(1, min(len(payload.get("messages") or []), 12))
    schema = _object({
        "message_results": {
            "type": "array", "minItems": count, "maxItems": count,
            "items": _object(observation_properties),
        },
    })
    return inline_local_schema_refs(
        schema, copy.deepcopy(rich.get("$defs") or {}),
    )


def parse_typed_semantic_output(
    raw: str,
    payload: dict[str, Any],
    output_schema: dict[str, Any],
) -> UnifiedIntentBatchV65:
    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        text = repair_common_structured_json_syntax(
            raw, repair_missing_property_separators=True,
        )
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"invalid V6.11 JSON: {exc}",
            category="invalid_json",
            response_meta={},
            output_text=raw,
            error_position=exc.pos,
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("message_results"), list):
        raise _schema_error("message_results must be an array", raw)

    item_schema = output_schema["properties"]["message_results"]["items"]
    valid: list[SemanticObservation] = []
    invalid: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item_index, source in enumerate(data["message_results"]):
        message_index = source.get("message_index") if isinstance(source, dict) else None
        message_id = _message_id(payload, message_index)
        try:
            if not isinstance(source, dict):
                raise ValueError("message observation must be an object")
            validate_schema_data(
                source, item_schema,
                error_prefix="semantic_v611_provider_schema_mismatch",
            )
            normalized = _normalize_item(source)
            if not isinstance(message_index, int):
                raise ValueError(f"unknown_message_index:{message_index}")
            if message_index in seen:
                raise ValueError(f"duplicate_message_index:{message_index}")
            sparse = _project_to_sparse(normalized)
            observation = project_sparse_observation(sparse, payload)
            validate_observation_evidence(payload, observation)
        except (ValidationError, ValueError) as exc:
            invalid.append({
                "message_id": message_id,
                "item_index": item_index,
                "category": "message_schema_validation",
                "error": str(exc),
                "invalid_observation": source,
            })
            continue
        seen.add(message_index)
        valid.append(observation)
    return UnifiedIntentBatchV65(
        message_results=valid,
        invalid_message_results=invalid,
    )


def _act_schema(observation: dict[str, Any]) -> dict[str, Any]:
    rich = observation["properties"]["message_acts"]["items"]
    keys = ("act_type", "semantic_kind", "requested_service", "durability")
    return _object({key: copy.deepcopy(rich["properties"][key]) for key in keys})


def _delta_body_schema(rich: dict[str, Any]) -> dict[str, Any]:
    properties = rich["properties"]
    return _object({
        "task_kind": copy.deepcopy(properties["task_kind"]),
        "required_capabilities": copy.deepcopy(properties["required_capabilities"]),
        "formation_signal": copy.deepcopy(properties["formation_signal"]),
        "execution_commitment": copy.deepcopy(properties["execution_commitment"]),
        "commitment_evidence": copy.deepcopy(properties["commitment_evidence"]),
        "delivery_coverage": {
            "type": "string",
            "enum": [
                "not_applicable", "uncovered", "partially_covered",
                "integration_uncovered", "fully_covered",
            ],
        },
        "fact_ops": _array(fact_operation_schema(_object), max_items=30),
        "user_execution_plan": copy.deepcopy(properties["user_execution_plan"]),
        # Long commercial discussions can legitimately establish a work item
        # across more than twelve turns before the explicit handoff arrives.
        "prior_evidence_message_ids": _array({"type": "string"}, max_items=48),
        "confidence": copy.deepcopy(properties["confidence"]),
        "intent_key": copy.deepcopy(properties["intent_key"]),
    })


def _normalize_item(source: dict[str, Any]) -> dict[str, Any]:
    result = dict(source)
    result.setdefault("ephemeral_events", [])
    result.setdefault("new_work_events", [])
    result.setdefault("existing_work_events", [])
    result.setdefault("context_links", [])
    return result


def _project_to_sparse(source: dict[str, Any]) -> dict[str, Any]:
    acts: list[dict[str, Any]] = []
    deltas: list[dict[str, Any]] = []
    for event in source.get("ephemeral_events") or []:
        _append_unique(acts, event["act"])
    for event in source.get("new_work_events") or []:
        _append_unique(acts, event["act"])
        parent = _split_ref(event.get("parent_work_ref"))
        deltas.append(_delta(
            event["delta"],
            event_type="create",
            link_type="new_intent",
            link_id=None,
            parent=parent,
        ))
    for event in source.get("existing_work_events") or []:
        _append_unique(acts, event["act"])
        link_type, link_id = _required_ref(event["work_ref"])
        deltas.append(_delta(
            event["delta"],
            event_type=event["event_type"],
            link_type=link_type,
            link_id=link_id,
            parent=None,
        ))
    result = {
        "message_index": source["message_index"],
        "message_acts": acts,
        "task_deltas": deltas,
        "context_links": [
            project_context_link(item)
            for item in source.get("context_links") or []
        ],
    }
    if "execution_followup" in source:
        result["execution_followup"] = source["execution_followup"]
    return result


def _delta(
    body: dict[str, Any],
    *,
    event_type: str,
    link_type: str,
    link_id: str | None,
    parent: dict[str, str] | None,
) -> dict[str, Any]:
    return {
        "event_type": event_type,
        "link_type": link_type,
        "link_id": link_id,
        "parent": parent,
        "task_kind": body["task_kind"],
        "required_capabilities": body.get("required_capabilities") or [],
        "formation_signal": body["formation_signal"],
        "execution_commitment": body["execution_commitment"],
        "commitment_evidence": body.get("commitment_evidence") or [],
        "delivery_coverage": body.get("delivery_coverage") or "not_applicable",
        "field_ops": [
            *(body.get("fact_ops") or []),
        ],
        "user_execution_plan": body.get("user_execution_plan"),
        "prior_evidence_message_ids": body.get("prior_evidence_message_ids") or [],
        "confidence": body["confidence"],
        "intent_key": body["intent_key"],
    }


def _append_unique(values: list[dict[str, Any]], item: dict[str, Any]) -> None:
    if item not in values:
        values.append(item)


def _split_ref(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    link_type, separator, link_id = str(value).partition(":")
    if not separator or link_type not in {"candidate", "task"} or not link_id:
        raise ValueError(f"invalid_work_ref:{value}")
    return {"link_type": link_type, "link_id": link_id}


def _required_ref(value: Any) -> tuple[str, str]:
    parsed = _split_ref(value)
    if parsed is None:
        raise ValueError("existing_work_event_requires_work_ref")
    return parsed["link_type"], parsed["link_id"]


def _message_id(payload: dict[str, Any], index: Any) -> str:
    messages = payload.get("messages") or []
    if not isinstance(index, int) or index < 0 or index >= len(messages):
        return ""
    item = messages[index]
    return str(item.get("message_id") or "") if isinstance(item, dict) else ""


def _schema_error(message: str, raw: str) -> StructuredOutputError:
    return StructuredOutputError(
        f"invalid V6.11 schema: {message}",
        category="schema_validation_failed",
        response_meta={},
        output_text=raw,
    )


__all__ = ["build_typed_semantic_schema", "parse_typed_semantic_output"]
