from __future__ import annotations

"""Provider schema and exact identity scope for semantic ContextLinks."""

import copy
from typing import Any

from .semantic_identity_schema import typed_id_constraint


def context_link_schema(rich_link: dict[str, Any]) -> dict[str, Any]:
    keys = ("link_type", "link_id", "relation", "confidence")
    properties = {key: copy.deepcopy(rich_link["properties"][key]) for key in keys}
    properties["link_type"]["description"] = (
        "Use session_execution for an exact message_id from session_agent_executions."
    )
    return {
        "type": "object", "additionalProperties": False,
        "required": list(properties), "properties": properties,
    }


def scope_context_links(
    links: dict[str, Any],
    payload: dict[str, Any],
    work_ids: dict[str, list[str]],
) -> None:
    session_ids = [
        str(item.get("message_id")) for item in payload.get("session_agent_executions") or []
        if isinstance(item, dict) and item.get("message_id")
    ]
    ids_by_type = {**work_ids, "session_execution": session_ids}
    available = [kind for kind, ids in ids_by_type.items() if ids]
    all_ids = [item for kind in available for item in ids_by_type[kind]]
    if not all_ids:
        links["maxItems"] = 0
        return
    item = links["items"]
    item["properties"]["link_type"]["enum"] = available
    item["properties"]["link_id"]["enum"] = all_ids
    item["allOf"] = [typed_id_constraint(kind, ids_by_type[kind]) for kind in available]


__all__ = ["context_link_schema", "scope_context_links"]
