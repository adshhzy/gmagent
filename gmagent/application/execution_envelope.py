from __future__ import annotations

"""Compact trusted runtime facts for post-dispatch intent decisions."""

from typing import Any


_ACTIVE = {
    "ready_to_plan", "planning", "ready_to_dispatch", "queued",
    "dispatching", "dispatched", "running", "waiting_dependency",
    "pending_approval",
}
_FAILED = {"failed", "planning_blocked", "dispatch_failed"}
_COMPLETED = {"completed", "succeeded"}


def execution_envelopes(store: Any, *, limit: int = 6) -> tuple[dict[str, Any], ...]:
    """Project bounded AgentTask state without interpreting message text."""

    candidate_targets = {
        str(item.get("id") or ""): str(item.get("target_task_id") or "")
        for item in store.candidates
    }
    ordered = sorted(
        (item for item in store.agent_tasks if isinstance(item, dict)),
        key=lambda item: (
            str(item.get("updated_at") or ""), int(item.get("revision") or 0),
        ),
        reverse=True,
    )
    return tuple(
        _project(item, candidate_targets)
        for item in ordered[:limit]
    )


def _project(
    item: dict[str, Any], candidate_targets: dict[str, str],
) -> dict[str, Any]:
    status = str(
        item.get("execution_status") or item.get("status") or "unknown"
    ).casefold()
    candidate_id = str(item.get("source_track_id") or "").strip()
    task_id = str(item.get("source_task_id") or "").strip()
    refs = [
        *( [f"candidate:{candidate_id}"] if candidate_id else [] ),
        *( [f"task:{task_id}"] if task_id else [] ),
    ]
    promoted = candidate_targets.get(candidate_id)
    if promoted and f"task:{promoted}" not in refs:
        refs.append(f"task:{promoted}")
    result = item.get("execution_result")
    projected: dict[str, Any] = {
        "agent_task_id": str(item.get("id") or ""),
        "source_work_refs": refs,
        "status": status,
        "revision": int(item.get("revision") or 0),
        "target_agent": str(
            item.get("target_agent") or item.get("assigned_agent") or ""
        ),
        "execution_id": str(item.get("execution_id") or ""),
        "available_operations": _available_operations(status),
        "updated_at": str(item.get("updated_at") or ""),
    }
    _put(projected, "progress", item.get("execution_progress"))
    from ..lifecycle_contract import selected_version
    if selected_version() in {'i16', 'i17'}:
        # Persisted provenance, never inferred from an ID, name or message text.
        _put(projected, 'request_contract', item.get('request_contract'))
    if item.get('execution_control'):
        projected['execution_control'] = dict(item['execution_control'])
    if item.get('wait_for_stop_agent_task_ids'):
        projected['wait_for_stop_agent_task_ids'] = list(item['wait_for_stop_agent_task_ids'])
    _put(projected, "summary", _bounded(item.get("execution_summary"), 360))
    _put(projected, "failure", _bounded(
        item.get("execution_error") or item.get("planning_error"), 500,
    ))
    if item.get("source_update_sync") == "not_applied":
        # A task edit is visible to GM but has not been acknowledged by the
        # executor. Expose the divergence without claiming any update action.
        projected["source_update_sync"] = "not_applied"
        projected["source_revision"] = int(
            item.get("source_task_revision") or item.get("source_track_revision") or 0
        )
        projected["pending_source_revision"] = int(item.get("pending_source_revision") or 0)
        _put(projected, "pending_source_message_id", item.get("pending_source_message_id"))
    if isinstance(result, dict):
        compact = {
            key: _bounded(result.get(key), 500)
            for key in ("summary", "artifact_url", "artifact_id")
            if result.get(key) not in (None, "", [], {})
        }
        _put(projected, "result", compact)
    elif result not in (None, "", [], {}):
        _put(projected, "result", _bounded(result, 500))
    return {key: value for key, value in projected.items() if value not in ("", [], {})}


def _available_operations(status: str) -> list[str]:
    if status in _ACTIVE:
        return [
            "status_query", "compatible_update", "cancel", "reassign",
            "destructive_change",
        ]
    if status in _FAILED:
        return ["failure_query", "retry"]
    if status in _COMPLETED:
        return ["result_query", "followup_work"]
    return ["status_query"]


def _put(target: dict[str, Any], key: str, value: Any) -> None:
    if value not in (None, "", [], {}):
        target[key] = value


def _bounded(value: Any, limit: int) -> Any:
    return str(value)[:limit] if isinstance(value, str) else value


__all__ = ["execution_envelopes"]
