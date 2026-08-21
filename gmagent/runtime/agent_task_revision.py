from __future__ import annotations

"""Keep execution envelopes consistent with exact source revisions."""

import copy
from typing import Any


_SNAPSHOT_FIELDS = (
    "title", "objective", "deliverable", "deadline", "scope", "inputs",
    "execution_steps", "user_execution_plan", "acceptance_criteria",
    "constraints", "dependencies", "risks", "required_capabilities",
)
_TERMINAL = {
    "superseded", "withdrawn", "cancelled", "canceled", "rejected",
    "completed", "failed",
}
_PENDING = {
    "ready_to_plan", "ready_to_dispatch", "pending_approval",
    "waiting_dependency",
}


def reconcile_agent_task_revisions(
    agent_tasks: list[dict[str, Any]],
    *,
    source_kind: str,
    source_id: str,
    source: dict[str, Any],
    message_id: str,
    updated_at: str,
) -> None:
    """Refresh undispatched envelopes; suspend or supersede in-flight ones."""

    id_field = "source_track_id" if source_kind == "candidate" else "source_task_id"
    revision_field = (
        "source_track_revision"
        if source_kind == "candidate" else "source_task_revision"
    )
    current_revision = int(source.get("revision") or 0)
    for item in agent_tasks:
        if str(item.get(id_field) or "") != source_id:
            continue
        status = str(item.get("status") or "")
        if status in _TERMINAL or int(item.get(revision_field) or 0) == current_revision:
            continue
        if status in _PENDING:
            for field in _SNAPSHOT_FIELDS:
                item[field] = copy.deepcopy(source.get(field))
            item[revision_field] = current_revision
            item["updated_from_message_id"] = message_id
            item["updated_at"] = updated_at
            if status == "waiting_dependency" and (
                str(source.get("status") or "").casefold() != "blocked"
                or not source.get("dependencies")
            ):
                item["status"] = "ready_to_dispatch"
                item["dispatch_ready"] = True
                item["waiting_for_dependency"] = False
            continue
        item["status"] = (
            "suspended"
            if status in {"dispatching", "dispatched", "running"}
            else "superseded"
        )
        item["dispatch_ready"] = False
        item["planning_ready"] = False
        item["superseded_reason"] = "source_revision_changed"
        item["superseded_source_revision"] = current_revision
        item["superseded_from_message_id"] = message_id
        item["updated_at"] = updated_at


__all__ = ["reconcile_agent_task_revisions"]
