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
_IN_FLIGHT = {"dispatching", "dispatched", "running"}
_SOURCE_SYNC_METADATA = frozenset({
    "source_update_sync", "pending_source_revision",
    "pending_source_message_id", "pending_source_updated_at",
})


def is_unapplied_source_metadata_only_change(previous, current) -> bool:
    """A local sync diagnostic is not a new outbound Agent command.

    Compare the complete envelope except this closed metadata allowlist;
    never ignore a business field, status, revision or new execution request.
    """
    return bool(
        isinstance(previous, dict)
        and isinstance(current, dict)
        and current.get("source_update_sync") == "not_applied"
        and {key: value for key, value in previous.items() if key not in _SOURCE_SYNC_METADATA}
        == {key: value for key, value in current.items() if key not in _SOURCE_SYNC_METADATA}
    )


def reconcile_agent_task_revisions(
    agent_tasks: list[dict[str, Any]],
    *,
    source_kind: str,
    source_id: str,
    source: dict[str, Any],
    message_id: str,
    updated_at: str,
) -> None:
    """Refresh only undispatched envelopes; record unapplied in-flight changes.

    A source edit is not an execution-engine acknowledgement. In-flight
    contracts, revisions and status remain as last observed from execution.
    """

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
        if (
            status in _IN_FLIGHT
            or str(item.get("execution_status") or "") in _IN_FLIGHT
            or item.get("execution_id")
        ):
            item["source_update_sync"] = "not_applied"
            item["pending_source_revision"] = current_revision
            item["pending_source_message_id"] = message_id
            item["pending_source_updated_at"] = updated_at
            # Do not invent a suspend/update operation or overwrite the
            # execution snapshot with data its executor has never received.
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
        item["status"] = "superseded"
        item["dispatch_ready"] = False
        item["planning_ready"] = False
        item["superseded_reason"] = "source_revision_changed"
        item["superseded_source_revision"] = current_revision
        item["superseded_from_message_id"] = message_id
        item["updated_at"] = updated_at


__all__ = ["reconcile_agent_task_revisions", "is_unapplied_source_metadata_only_change"]
