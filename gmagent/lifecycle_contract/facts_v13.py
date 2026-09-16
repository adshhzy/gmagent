"""Project execution facts, not dialogue decisions, from typed persisted state."""
from copy import deepcopy


_QUEUED = {"ready_to_plan", "planning", "ready_to_dispatch", "queued"}
_TERMINAL = {
    "completed": "completed", "succeeded": "completed",
    "failed": "failed", "planning_blocked": "failed", "dispatch_failed": "failed",
    "cancelled": "cancelled", "canceled": "cancelled",
}


def receipt(envelope, facts):
    status = str(envelope.get("status") or "unknown").casefold()
    execution_id = envelope.get("execution_id")
    phase = _TERMINAL.get(status, "unknown")
    if status == "running":
        phase = "running"
    elif status in _QUEUED and not execution_id:
        phase = "queued"
    # A stale queued label plus an external execution ID is not proof of running.
    # Refresh permission alone is also not proof that an executor got the edit.
    refreshable = phase == "queued" and bool(
        set(envelope.get("source_work_refs") or []).intersection(
            facts.get("refreshable_execution_work_refs") or []
        )
    )
    mode = "no_executor_update_acknowledgement"
    if envelope.get("source_update_sync") == "not_applied":
        mode = "recorded_not_applied"
    elif refreshable:
        mode = "snapshot_refresh_after_validated_commit"
    return {
        "agent_task_id": envelope.get("agent_task_id"),
        "status": status,
        "execution_phase": phase,
        "source_work_refs": deepcopy(envelope.get("source_work_refs") or []),
        "source_update_mode": mode,
        **({"execution_id": execution_id} if execution_id else {}),
        **({"pending_source_revision": envelope["pending_source_revision"]}
           if "pending_source_revision" in envelope else {}),
        "result_evidence": deepcopy(envelope.get("result")),
    }


__all__ = ["receipt"]
