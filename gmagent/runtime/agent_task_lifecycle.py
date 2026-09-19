from __future__ import annotations

"""Mechanical AgentTask transitions following a validated work lifecycle."""

from typing import Any


_TERMINAL = {
    "completed", "failed", "cancelled", "canceled", "rejected",
    "superseded", "withdrawn",
}


def cancel_linked_agent_tasks(
    agent_tasks: list[dict[str, Any]],
    *,
    source_kind: str,
    source_id: str,
    message_id: str,
    updated_at: str,
) -> None:
    id_field = "source_track_id" if source_kind == "candidate" else "source_task_id"
    for item in agent_tasks:
        if (
            str(item.get(id_field) or "") != source_id
            or str(item.get("status") or "").casefold() in _TERMINAL
        ):
            continue
        from ..execution_control import enabled
        if enabled() and item.get('execution_control'):
            # An accepted explicit control owns stopping; await executor ACK.
            continue
        item["status"] = "cancelled"
        item["execution_status"] = "cancelled"
        item["dispatch_ready"] = False
        item["planning_ready"] = False
        item["cancellation_reason"] = "source_work_cancelled"
        item["cancelled_from_message_id"] = message_id
        item["updated_at"] = updated_at


__all__ = ["cancel_linked_agent_tasks"]
