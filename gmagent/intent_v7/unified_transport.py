from __future__ import annotations

"""Transport-only decoding/defaults for V7.3 provider output."""

import json
from copy import deepcopy
from typing import Any

from ..openai_compatible_chat import StructuredOutputError, normalize_json_output
from ..structured_output_normalizer import repair_common_structured_json_syntax


def decode_unified_json(raw: str) -> tuple[dict[str, Any], list[str]]:
    repairs: list[str] = []
    try:
        text = normalize_json_output(raw)
    except (json.JSONDecodeError, ValueError):
        text = repair_common_structured_json_syntax(
            raw, repair_missing_property_separators=True,
        )
        repairs.append("repaired_transport_json_punctuation")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise StructuredOutputError(
            f"invalid V7.3 JSON: {exc}",
            category="invalid_json", response_meta={}, output_text=raw,
            error_position=getattr(exc, "pos", None),
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("message_results"), list):
        raise StructuredOutputError(
            "invalid V7.3 schema: message_results must be an array",
            category="schema_validation_failed", response_meta={},
            output_text=raw,
        )
    return data, repairs


def normalize_empty_channels(
    source: dict[str, Any],
    item_schema: dict[str, Any],
    repairs: list[str],
    item_index: int,
) -> dict[str, Any]:
    """Default only schema-declared empty transport containers, never facts."""
    result = deepcopy(source)
    properties = item_schema.get("properties") or {}
    _lift_event_output_channels(result, repairs, item_index)
    for key in (
        "ephemeral_events", "new_work_events", "existing_work_events",
        "context_links",
    ):
        if key in properties and key not in result:
            result[key] = []
            repairs.append(f"defaulted_empty_channel:{item_index}:{key}")
        elif key not in properties and result.get(key) == []:
            result.pop(key)
            repairs.append(f"removed_unavailable_empty_channel:{item_index}:{key}")
    if "execution_followup" in properties and "execution_followup" not in result:
        result["execution_followup"] = "none"
        repairs.append(f"defaulted_control_default:{item_index}:execution_followup")
    return result


def _lift_event_output_channels(
    result: dict[str, Any], repairs: list[str], item_index: int,
) -> None:
    lifted: list[Any] = []
    nested_controls: dict[str, list[Any]] = {
        "reference_resolution": [], "human_followup_state": [],
        "execution_followup": [],
    }
    for event_key in ("new_work_events", "existing_work_events"):
        for event in result.get(event_key) or []:
            if not isinstance(event, dict):
                continue
            if event_key == "existing_work_events" and event.get("parent_work_ref", ...) is None:
                event.pop("parent_work_ref")
                repairs.append(
                    f"removed_null_inapplicable_field:{item_index}:parent_work_ref"
                )
            nested = event.pop("context_links", None)
            if isinstance(nested, list):
                lifted.extend(nested)
            for key in nested_controls:
                if key in event:
                    nested_controls[key].append(event[key])
    if lifted:
        result.setdefault("context_links", []).extend(lifted)
        repairs.append(f"lifted_output_channel:{item_index}:context_links")
    for key, values in nested_controls.items():
        distinct = list(dict.fromkeys(values))
        top_matches = key in result and distinct == [result[key]]
        if len(distinct) == 1 and (key not in result or top_matches):
            result.setdefault(key, distinct[0])
            for event_key in ("new_work_events", "existing_work_events"):
                for event in result.get(event_key) or []:
                    if isinstance(event, dict):
                        event.pop(key, None)
            operation = "removed_duplicate_channel" if top_matches else "lifted_output_channel"
            repairs.append(f"{operation}:{item_index}:{key}")


__all__ = ["decode_unified_json", "normalize_empty_channels"]
