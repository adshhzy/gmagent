from __future__ import annotations

"""Typed distinction between a proposal/ETA and an exclusive fact change."""

from typing import Any


def is_protected_conflict(item: dict[str, Any]) -> bool:
    field = item.get("field")
    event = item.get("event_type")
    operation = item.get("operation")
    return bool(
        operation in {"set", "supersede"}
        and (
            (field == "deadline" and event == "deadline_change")
            or (field == "priority" and event == "priority_change")
            or (
                field in {"owner", "accountable_owner", "execution_owner"}
                and event == "assign"
            )
        )
    )


__all__ = ["is_protected_conflict"]
