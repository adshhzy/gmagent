from __future__ import annotations

"""Typed wake-up condition for an ambiguous active execution reference."""

from typing import Any


def has_ambiguous_active_execution_reference(
    observation: Any, payload: dict[str, Any],
) -> bool:
    active = {
        str(item)
        for item in (payload.get("trusted_action_facts") or {}).get(
            "active_execution_work_refs", []
        )
    }
    linked = {
        f"{item.link_type}:{item.link_id}"
        for item in observation.context_links
        if item.link_type in {"candidate", "task"} and item.link_id
    }
    return len(active.intersection(linked)) > 1 and any(
        item.requested_service == "work_change"
        for item in observation.message_acts
    )


__all__ = ["has_ambiguous_active_execution_reference"]
