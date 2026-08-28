from __future__ import annotations

"""Select optional Semantic Observer capabilities from structured state."""

from typing import Any


def execution_followup_applicable(payload: dict[str, Any]) -> bool:
    """Whether an existing formal task can have a post-dispatch relation.

    This scope is derived only from typed work records.  It does not inspect
    natural language and therefore cannot alter the model's semantic choice.
    """

    return any(
        isinstance(item, dict) and str(item.get("type") or "") == "task"
        for collection in ("work_items", "active_work_index")
        for item in payload.get(collection) or []
    )


def execution_followup_schema() -> dict[str, Any]:
    return {
        "type": "string",
        "enum": [
            "none", "status_query", "result_query", "failure_query",
            "retry", "cancel", "reassign", "compatible_update",
            "destructive_change", "followup_work",
        ],
        "description": (
            "Current speech relation to an existing Agent execution; "
            "none when the message is not a post-dispatch follow-up."
        ),
    }


__all__ = ["execution_followup_applicable", "execution_followup_schema"]
