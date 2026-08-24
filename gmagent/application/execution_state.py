from __future__ import annotations

"""Project exact unfinished Agent execution identities from runtime state."""

from typing import Any


_ACTIVE_STATUSES = {
    "ready_to_plan", "planning", "ready_to_dispatch", "queued",
    "dispatching", "running", "waiting_dependency", "pending_approval",
}


def active_execution_work_refs(store: Any) -> tuple[str, ...]:
    refs: list[str] = []
    candidate_targets = {
        str(item.get("id") or ""): str(item.get("target_task_id") or "")
        for item in store.candidates
    }
    for item in store.agent_tasks:
        if str(item.get("status") or "").casefold() not in _ACTIVE_STATUSES:
            continue
        task_id = str(item.get("source_task_id") or "").strip()
        candidate_id = str(item.get("source_track_id") or "").strip()
        if task_id:
            refs.append(f"task:{task_id}")
        if candidate_id:
            refs.append(f"candidate:{candidate_id}")
            promoted_id = candidate_targets.get(candidate_id)
            if promoted_id:
                refs.append(f"task:{promoted_id}")
    return tuple(dict.fromkeys(refs))


__all__ = ["active_execution_work_refs"]
