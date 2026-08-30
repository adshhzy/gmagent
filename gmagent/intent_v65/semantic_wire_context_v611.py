from __future__ import annotations

"""Typed context identity for the V6.11 Semantic Observer wire."""

import copy
from typing import Any


def build_context_link_schema(
    rich_link: dict[str, Any],
    payload: dict[str, Any],
    exact_refs: list[str],
) -> tuple[dict[str, Any], int]:
    refs = [
        *exact_refs,
        *(
            f"session_execution:{item.get('message_id')}"
            for item in payload.get("session_agent_executions") or []
            if item.get("message_id")
        ),
    ]
    properties = rich_link["properties"]
    return ({
        "type": "object",
        "additionalProperties": False,
        "required": ["work_ref", "relation", "confidence"],
        "properties": {
            "work_ref": {
                "type": "string", "enum": refs or ["__no_context__"],
            },
            "relation": copy.deepcopy(properties["relation"]),
            "confidence": copy.deepcopy(properties["confidence"]),
        },
    }, 12 if refs else 0)


def project_context_link(item: dict[str, Any]) -> dict[str, Any]:
    link_type, separator, link_id = str(item["work_ref"]).partition(":")
    if (
        not separator
        or link_type not in {"candidate", "task", "session_execution"}
        or not link_id
    ):
        raise ValueError(f"invalid_context_work_ref:{item['work_ref']}")
    return {
        "link_type": link_type, "link_id": link_id,
        "relation": item["relation"], "confidence": item["confidence"],
    }


__all__ = ["build_context_link_schema", "project_context_link"]
