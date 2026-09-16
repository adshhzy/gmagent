"""Project a validated retry queue commit onto its existing failed work.

This is an execution effect, not an inferred decision: only an accepted
dispatch with the model's typed retry intent reaches this function. No new
action, response or external execution is synthesized here.
"""

from ..task_readiness import score_task_readiness


_FAILED = {"failed", "planning_blocked", "dispatch_failed"}


def project_queued_retry(store, task, envelope, *, followup, message_id, at):
    if followup != "retry" or str(task.get("status") or "") != "failed":
        return
    previous_attempts = [
        item["id"] for item in store.agent_tasks
        if item.get("id") != envelope["id"]
        and item.get("source_task_id") == task["id"]
        and str(item.get("execution_status") or item.get("status") or "") in _FAILED
    ]
    if not previous_attempts:
        raise RuntimeError("validated_retry_requires_failed_source_attempt")
    # The accepted plan has already checked identity, authority, risk and
    # retry readiness against the failed execution contract. Its new queue
    # record reactivates the work, not the old failed attempt or an executor.
    task["status"] = "active"
    readiness = score_task_readiness(task, store.group_members)
    task.update({
        "readiness_score": int(readiness.get("score") or 0),
        "missing_fields": list(readiness.get("missing_fields") or []),
        "readiness_summary": "已接受原执行合同的重试，新的执行请求已进入待派发队列。",
        "readiness_basis": "validated_retry_execution_contract",
        "is_runnable": True,
        "suggestion_ready": True,
        "dispatch_ready": True,
        "retry_agent_task_id": envelope["id"],
        "retry_requested_message_id": message_id,
        "updated_at": at,
    })
    envelope["retry_of_agent_task_ids"] = previous_attempts
    task.setdefault("history", []).append({
        "event_type": "retry_queued",
        "source": "validated_execution_effect",
        "message_id": message_id,
        "agent_task_id": envelope["id"],
        "source_task_revision": envelope["source_task_revision"],
        "at": at,
    })


__all__ = ["project_queued_retry"]
