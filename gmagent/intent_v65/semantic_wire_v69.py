from __future__ import annotations

"""V6.9 sparse semantic wire façade and partial batch parser.

The model owns natural-language judgments. Projection only restores request
identifiers, evidence defaults and compatibility diagnostics.
"""

import json
from typing import Any

from pydantic import ValidationError

from ..domain_contracts import SemanticObservation
from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from ..structured_output_normalizer import repair_common_structured_json_syntax
from ..protocol_compat import normalize_protocol_output, protocol_compat_enabled
from .contracts import UnifiedIntentBatchV65
from .observation_evidence import validate_observation_evidence
from .schema_validation import validate_schema_data
from .semantic_wire_projection_v69 import project_sparse_observation
from .semantic_wire_schema_v69 import build_sparse_semantic_schema


def parse_sparse_semantic_output(
    raw: str,
    payload: dict[str, Any],
    output_schema: dict[str, Any],
) -> UnifiedIntentBatchV65:
    """Parse messages independently so one invalid item can retry alone."""

    try:
        if protocol_compat_enabled():
            data = normalize_protocol_output(raw, kind="observation").data
        else:
            try:
                text = normalize_json_output(raw)
            except (json.JSONDecodeError, ValueError):
                text = repair_common_structured_json_syntax(raw, repair_missing_property_separators=True)
            data = json.loads(text)
    except ValueError as exc:
        raise StructuredOutputError(f"invalid V6.9 JSON: {exc}", category="invalid_json",
            response_meta={}, output_text=raw, error_position=getattr(exc, "pos", None)) from exc
    if not isinstance(data, dict):
        raise _schema_error("expected object", raw)
    raw_items = data.get("message_results")
    if not isinstance(raw_items, list):
        raise _schema_error("message_results must be an array", raw)

    item_schema = output_schema["properties"]["message_results"]["items"]
    expected = _expected_message_ids(payload)
    valid: list[SemanticObservation] = []
    invalid: list[dict[str, Any]] = []
    seen: set[int] = set()
    for index, source_item in enumerate(raw_items):
        message_index = (
            source_item.get("message_index")
            if isinstance(source_item, dict) else None
        )
        message_id = ""
        if isinstance(message_index, int) and 0 <= message_index < len(expected):
            message_id = expected[message_index]
        raw_item = source_item
        try:
            if not isinstance(raw_item, dict):
                raise ValueError("message observation must be an object")
            if not protocol_compat_enabled():
                raw_item = _normalize_transport_item(raw_item)
            validate_schema_data(
                raw_item,
                item_schema,
                error_prefix="semantic_v69_provider_schema_mismatch",
            )
            if not isinstance(message_index, int) or not 0 <= message_index < len(expected):
                raise ValueError(f"unknown_message_index:{message_index}")
            if message_index in seen:
                raise ValueError(f"duplicate_message_index:{message_index}")
            observation = project_sparse_observation(raw_item, payload)
            validate_observation_evidence(payload, observation)
        except (ValidationError, ValueError) as exc:
            invalid.append({
                "message_id": message_id,
                "item_index": index,
                "category": "message_schema_validation",
                "error": str(exc),
                "invalid_observation": raw_item,
            })
            continue
        seen.add(message_index)
        valid.append(observation)
    return UnifiedIntentBatchV65(
        message_results=valid,
        invalid_message_results=invalid,
    )


def _normalize_transport_item(raw_item: dict[str, Any]) -> dict[str, Any]:
    # Missing sidecar equals an empty one; invalid empty links carry no
    # semantics. This is transport normalization, not decision rewriting.
    normalized = {**raw_item}
    normalized.setdefault("context_links", [])
    normalized["context_links"] = [
        item for item in normalized["context_links"]
        if isinstance(item, dict) and item.get("link_id")
    ]
    return normalized


def _expected_message_ids(payload: dict[str, Any]) -> list[str]:
    return [
        str(item.get("message_id") or "")
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    ]


def _schema_error(message: str, raw: str) -> StructuredOutputError:
    return StructuredOutputError(
        f"invalid V6.9 schema: {message}",
        category="schema_validation_failed",
        response_meta={},
        output_text=raw,
    )


__all__ = [
    "build_sparse_semantic_schema",
    "parse_sparse_semantic_output",
    "project_sparse_observation",
]
