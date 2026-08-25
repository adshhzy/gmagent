from __future__ import annotations

"""Strict parsing and evidence validation for V6 provider output.

Only JSON transport syntax may be repaired. Unknown root fields are ignored
because they cannot enter state; nested observations remain fail-closed.
"""

import json
from typing import Any, Callable

from pydantic import ValidationError

from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .contracts import (
    SemanticObservation,
    UnifiedIntentBatchV65,
)


def parse_v65_output(raw: str, payload: dict[str, Any]) -> UnifiedIntentBatchV65:
    result = parse_partial_v65_output(raw, payload)
    if result.invalid_message_results:
        raise StructuredOutputError(
            "invalid V6.5 message observations: "
            + "; ".join(
                str(item.get("error") or "")
                for item in result.invalid_message_results
            ),
            category="schema_validation_failed",
            response_meta={},
            output_text=raw,
        )
    validate_v65_result(payload, result)
    return result


def parse_partial_v65_output(
    raw: str,
    payload: dict[str, Any],
    *,
    item_validator: Callable[[dict[str, Any]], None] | None = None,
) -> UnifiedIntentBatchV65:
    return _parse_partial_output(
        raw,
        payload,
        schema_version="6.5",
        observation_type=SemanticObservation,
        batch_type=UnifiedIntentBatchV65,
        item_validator=item_validator,
    )


def _parse_partial_output(
    raw: str,
    payload: dict[str, Any],
    *,
    schema_version: str,
    observation_type: Any,
    batch_type: Any,
    item_validator: Callable[[dict[str, Any]], None] | None = None,
) -> Any:
    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        # This is transport repair only: restore a missing JSON property
        # separator sometimes emitted inside strict named-tool arguments.
        # Pydantic and evidence validation below still decide the semantics.
        text = repair_common_structured_json_syntax(
            raw,
            repair_missing_property_separators=True,
        )
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StructuredOutputError(
            f"invalid V6 JSON: {exc}",
            category="invalid_json",
            response_meta={},
            output_text=raw,
            error_position=exc.pos,
        ) from exc
    if not isinstance(data, dict):
        raise _schema_error("root must be an object", raw)

    data = {
        key: data[key]
        for key in ("schema_version", "message_results")
        if key in data
    }
    if data.get("schema_version") != schema_version or not isinstance(
        data.get("message_results"), list
    ):
        raise _schema_error(
            f"expected schema_version {schema_version} and message_results array",
            raw,
        )

    expected_ids = _expected_message_ids(payload)
    positions = {message_id: index for index, message_id in enumerate(expected_ids)}
    valid: list[Any] = []
    invalid: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw_item in enumerate(data["message_results"]):
        message_id = (
            str(raw_item.get("message_id") or "")
            if isinstance(raw_item, dict)
            else ""
        )
        try:
            if item_validator is not None and isinstance(raw_item, dict):
                item_validator(raw_item)
            observation = observation_type.model_validate(raw_item)
            if observation.message_id not in positions:
                raise ValueError(f"unknown_message_id:{observation.message_id}")
            if observation.message_id in seen:
                raise ValueError(f"duplicate_message_id:{observation.message_id}")
            _validate_observation_evidence(
                payload,
                observation,
                current_position=positions[observation.message_id],
                positions=positions,
            )
        except (ValidationError, ValueError) as exc:
            invalid.append({
                "message_id": message_id,
                "item_index": index,
                "category": "message_schema_validation",
                "error": str(exc),
                # Keep the rejected item only as bounded repair evidence.  It
                # never enters domain state, but lets the retry edit the
                # broken contract field instead of regenerating the complete
                # observation from scratch.
                "invalid_observation": raw_item,
            })
            continue
        seen.add(observation.message_id)
        valid.append(observation)
    return batch_type(
        message_results=valid,
        invalid_message_results=invalid,
    )


def validate_v65_result(
    payload: dict[str, Any],
    result: Any,
) -> None:
    expected = _expected_message_ids(payload)
    actual = [item.message_id for item in result.message_results]
    if actual != expected:
        raise ValueError(
            f"v65_message_coverage_or_order_mismatch:{expected!r}!={actual!r}"
        )


def _validate_observation_evidence(
    payload: dict[str, Any],
    observation: SemanticObservation,
    *,
    current_position: int,
    positions: dict[str, int],
) -> None:
    historical = {
        str(item.get("id") or "")
        for item in [
            *(payload.get("recent_messages") or []),
            *(payload.get("formation_history") or []),
        ]
        if isinstance(item, dict)
    }
    allowed_evidence = {
        *historical,
        *[
            message_id
            for message_id, position in positions.items()
            if position <= current_position
        ],
    }
    proposals = getattr(observation, "proposals", None)
    interaction = getattr(proposals, "interaction", None)
    execution = getattr(proposals, "execution", ())
    evidence_sets = [
        *[item.evidence_message_ids for item in observation.message_acts],
        *[item.evidence_message_ids for item in observation.task_deltas],
        *(
            [interaction.evidence_message_ids]
            if interaction is not None
            else []
        ),
        *[item.evidence_message_ids for item in execution],
    ]
    for evidence in evidence_sets:
        if observation.message_id not in evidence:
            raise ValueError(
                f"current_message_missing_from_evidence:{observation.message_id}"
            )
        unknown = set(evidence).difference(allowed_evidence)
        if unknown:
            raise ValueError("unknown_or_future_evidence:" + ",".join(sorted(unknown)))


def _expected_message_ids(payload: dict[str, Any]) -> list[str]:
    return [
        str(item.get("message_id") or "")
        for item in payload.get("messages") or []
        if isinstance(item, dict)
    ]


def _schema_error(message: str, raw: str) -> StructuredOutputError:
    return StructuredOutputError(
        f"invalid V6 schema: {message}",
        category="schema_validation_failed",
        response_meta={},
        output_text=raw,
    )


__all__ = [
    "parse_partial_v65_output",
    "parse_v65_output",
    "validate_v65_result",
]
