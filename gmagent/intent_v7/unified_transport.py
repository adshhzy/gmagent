from __future__ import annotations

"""Transport-only decoding/defaults for V7.2 provider output."""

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
            f"invalid V7.2 JSON: {exc}",
            category="invalid_json", response_meta={}, output_text=raw,
            error_position=getattr(exc, "pos", None),
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("message_results"), list):
        raise StructuredOutputError(
            "invalid V7.2 schema: message_results must be an array",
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
    _lift_event_context_links(result, repairs, item_index)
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
    for event_key in ("new_work_events", "existing_work_events"):
        for event_index, event in enumerate(result.get(event_key) or []):
            delta = event.get("delta") if isinstance(event, dict) else None
            contract = delta.get("native_contract") if isinstance(delta, dict) else None
            if not isinstance(contract, dict):
                continue
            for key in (
                "facts", "requirements", "prerequisites", "risks",
                "supersede_facts", "remove_facts",
            ):
                if key not in contract:
                    contract[key] = []
                    repairs.append(
                        f"defaulted_contract_channel:{item_index}:{event_key}:"
                        f"{event_index}:{key}"
                    )
    return result


def _lift_event_context_links(
    result: dict[str, Any], repairs: list[str], item_index: int,
) -> None:
    lifted: list[Any] = []
    for event_key in ("new_work_events", "existing_work_events"):
        for event in result.get(event_key) or []:
            if not isinstance(event, dict):
                continue
            nested = event.pop("context_links", None)
            if isinstance(nested, list):
                lifted.extend(nested)
    if lifted:
        result.setdefault("context_links", []).extend(lifted)
        repairs.append(f"lifted_output_channel:{item_index}:context_links")


__all__ = ["decode_unified_json", "normalize_empty_channels"]
