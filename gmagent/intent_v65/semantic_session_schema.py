from __future__ import annotations

"""Dynamic schema boundary for refinements of ephemeral Agent sessions."""

from typing import Any


def constrain_session_refinement_observation(
    schema: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    if not payload.get("session_agent_executions"):
        return
    indexes = [
        index for index, message in enumerate(payload.get("messages") or [])
        if isinstance(message, dict) and not message.get("candidate_work_refs")
    ]
    if not indexes:
        return
    session_refinement = {
        "properties": {
            "semantic_kind": {"const": "task_update"},
            "requested_service": {"const": "work_change"},
            "durability": {"const": "session"},
        },
        "required": ["semantic_kind", "requested_service", "durability"],
    }
    schema.setdefault("allOf", []).append({
        "if": {
            "properties": {
                "message_index": {"enum": indexes},
                "message_acts": {"contains": session_refinement},
            },
            "required": ["message_index", "message_acts"],
        },
        "then": {"properties": {"task_deltas": {"maxItems": 0}}},
    })


__all__ = ["constrain_session_refinement_observation"]
