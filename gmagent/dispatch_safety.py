"""Structural preflight for durable AgentTask commands, never semantic repair."""

from __future__ import annotations

from typing import Any

from .agent_task_revision import agent_task_revision


_STOPPED = {
    "blocked", "cancelled", "canceled", "failed", "completed", "rejected",
    "withdrawn", "superseded", "suspended", "paused", "planning_blocked",
    "dispatch_failed",
}
_TERMINAL = {"cancelled", "canceled", "failed", "completed", "rejected", "withdrawn", "superseded", "dispatch_failed"}


class DispatchSafetyError(ValueError):
    def __init__(self, reason: str, *, superseded: bool = False, terminal: bool = False) -> None:
        super().__init__(reason)
        self.superseded = superseded
        self.terminal = terminal


def validate_dispatch_context(
    context: dict[str, Any] | None, item: dict[str, Any], *, submitting: bool,
) -> dict[str, Any]:
    """Validate a single committed snapshot; do not mutate either argument.

    A hold preserves the dispatcher stage and plan for explicit state recovery.
    A changed envelope fingerprint retires only that stale dispatch record;
    a replacement must arrive through the existing versioned outbox contract.
    """
    if context is None:
        raise DispatchSafetyError("dispatch_group_state_missing")
    if int(context.get("pending_total") or 0):
        raise DispatchSafetyError("dispatch_group_messages_pending")
    snapshot = context["snapshot"]
    envelopes = snapshot.get("agentTasks") or snapshot.get("agent_tasks") or []
    envelope = next((entry for entry in envelopes if entry.get("id") == item["agent_task_id"]), None)
    if envelope is None:
        raise DispatchSafetyError("dispatch_agent_task_missing")
    if agent_task_revision(envelope) != item.get("source_revision"):
        raise DispatchSafetyError("dispatch_agent_task_revision_changed", superseded=True)
    status = str(envelope.get("status") or "")
    if (envelope.get('execution_control') or {}).get('status') == 'requested':
        raise DispatchSafetyError('dispatch_stop_requested')
    for predecessor in envelope.get('wait_for_stop_agent_task_ids', []):
        from .execution_control import TERMINAL
        original = next((a for a in envelopes if a.get('id') == predecessor), None)
        if (original is None or (original.get('execution_control') or {}).get('status') != 'confirmed_terminal'
                or original.get('status') not in TERMINAL):
            raise DispatchSafetyError('dispatch_waiting_predecessor_stop')
    if status in _STOPPED and not (
        not submitting and status == "planning_blocked" and envelope.get("planning_ready") is True
    ):
        raise DispatchSafetyError(f"dispatch_agent_task_{status}", terminal=status in _TERMINAL)
    if envelope.get("source_update_sync") == "not_applied":
        raise DispatchSafetyError("dispatch_source_update_not_applied")
    for source_id_field, revision_field, collection in (
        ("source_task_id", "source_task_revision", "tasks"),
        ("source_track_id", "source_track_revision", "candidates"),
    ):
        source_id = envelope.get(source_id_field)
        if not source_id:
            continue
        source = next((entry for entry in snapshot.get(collection, []) if entry.get("id") == source_id), None)
        if source is None:
            raise DispatchSafetyError(f"dispatch_{collection}_source_missing")
        expected, actual = envelope.get(revision_field), source.get("revision")
        if expected is None or actual is None or str(expected) != str(actual):
            raise DispatchSafetyError(f"dispatch_{collection}_source_revision_mismatch")
        source_status = str(source.get("status") or "")
        if source_status in _STOPPED:
            raise DispatchSafetyError(f"dispatch_{collection}_source_{source_status}", terminal=source_status in _TERMINAL)
        if submitting and (source.get("is_runnable") is False or source.get("dispatch_ready") is False):
            raise DispatchSafetyError(f"dispatch_{collection}_source_not_ready")
    if not envelope.get("source_task_id") and not envelope.get("source_track_id"):
        # Explicit old ephemeral invocations remain supported. Missing lineage
        # on formal/durable or untyped records is not implicit authorization.
        if (
            envelope.get("formal_task_required") is not False
            or envelope.get("execution_kind") != "ephemeral"
            or envelope.get("persistence") == "durable"
        ):
            raise DispatchSafetyError("dispatch_formal_source_missing")
    if submitting and (
        envelope.get("dispatch_ready") is False
        or status not in {"ready_to_dispatch", "queued"}
    ):
        raise DispatchSafetyError("dispatch_agent_task_not_ready")
    return envelope


def validate_dispatch_commit(context, guard):
    """Called inside the state/outbox write transaction, before any mutation."""
    if (
        context is None
        or context["snapshot"] != guard["expected_snapshot"]
        or context.get("updated_at") != guard["expected_updated_at"]
    ):
        raise DispatchSafetyError("dispatch_snapshot_changed")
    validate_dispatch_context(context, guard["item"], submitting=False)
