from __future__ import annotations

"""Version-neutral strict transport schema for a semantic MessageAct."""

from typing import Any, get_args

from ..schema import (
    CanonicalTaskFactField,
    GoalDurability,
    GoalLinkType,
    GoalOperation,
    GoalSemanticKind,
    MessageActType,
    RequestedEffect,
)


def strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def enum_schema(values: Any) -> dict[str, Any]:
    return {"type": "string", "enum": list(get_args(values))}


STRING_ARRAY_SCHEMA = {"type": "array", "items": {"type": "string"}}
MESSAGE_FACT_SCHEMA = strict_object({
    "key": {"type": "string"},
    "value": {"type": "string"},
    "task_field": {
        "anyOf": [enum_schema(CanonicalTaskFactField), {"type": "null"}],
    },
})
MESSAGE_ACT_SCHEMA = strict_object({
    "act_type": enum_schema(MessageActType),
    "semantic_kind": enum_schema(GoalSemanticKind),
    "operation": enum_schema(GoalOperation),
    "link_type": enum_schema(GoalLinkType),
    "link_id": {"type": ["string", "null"]},
    "goal_key": {"type": ["string", "null"]},
    "goal": {"type": ["string", "null"]},
    "fact_updates": {"type": "array", "items": MESSAGE_FACT_SCHEMA},
    "requested_effect": enum_schema(RequestedEffect),
    "durability": enum_schema(GoalDurability),
    "required_capabilities": STRING_ARRAY_SCHEMA,
    "evidence_message_ids": STRING_ARRAY_SCHEMA,
    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
})


__all__ = [
    "MESSAGE_ACT_SCHEMA",
    "MESSAGE_FACT_SCHEMA",
    "STRING_ARRAY_SCHEMA",
    "enum_schema",
    "strict_object",
]
