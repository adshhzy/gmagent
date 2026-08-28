from __future__ import annotations

"""Cross-object consistency for an exact ephemeral execution reference."""

from typing import Any


def constrain_linked_session_execution(schema: dict[str, Any]) -> None:
    agent_execution = {
        "properties": {"requested_service": {"const": "agent_execution"}},
        "required": ["requested_service"],
    }
    session_link = {
        "properties": {"link_type": {"const": "session_execution"}},
        "required": ["link_type"],
    }
    schema.setdefault("allOf", []).append({
        "if": {
            "properties": {
                "message_acts": {"contains": agent_execution},
                "context_links": {"contains": session_link},
            },
            "required": ["message_acts", "context_links"],
        },
        "then": {"properties": {"task_deltas": {"maxItems": 0}}},
    })


__all__ = ["constrain_linked_session_execution"]
