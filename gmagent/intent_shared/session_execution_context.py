from __future__ import annotations

"""Bounded typed context for recent ephemeral Agent executions."""

from typing import Any


def select_session_agent_executions(
    agent_tasks: list[dict[str, Any]] | None,
    *,
    recent_message_ids: set[str],
    limit: int = 3,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for item in reversed(agent_tasks or []):
        message_id = str(item.get("message_id") or "")
        if (
            message_id not in recent_message_ids
            or item.get("execution_kind") != "one_shot"
            or item.get("persistence") != "ephemeral"
            or item.get("formal_task_required") is not False
        ):
            continue
        value = {
            "message_id": message_id,
            "status": str(item.get("status") or "unknown"),
            "target_agent": item.get("target_agent"),
            "title": str(item.get("title") or item.get("objective") or "")[:240],
        }
        selected.append({key: value for key, value in value.items() if value not in (None, "")})
        if len(selected) >= limit:
            break
    return list(reversed(selected))


__all__ = ["select_session_agent_executions"]
