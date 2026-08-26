from __future__ import annotations

"""Typed proof that an already-owned work update needs no GM action."""

from typing import Any

from .action_execution_coverage import has_structured_human_executor


_START_EVIDENCE = {
    "explicit_agent_handoff", "explicit_start_request",
    "explicit_continue_request", "explicit_no_wait_request",
    "actual_reschedule_request",
}
_ACTION_REQUIRED_EVENTS = {
    "block", "cancel", "approval_required",
}


def is_human_covered_update(observation: Any, payload: dict[str, Any]) -> bool:
    """Return true only when typed human execution covers every Delta."""

    deltas = observation.task_deltas
    if not deltas or not all(
        has_structured_human_executor(index, observation, payload)
        for index in range(len(deltas))
    ):
        return False
    if any(_START_EVIDENCE.intersection(delta.commitment_evidence) for delta in deltas):
        return False
    if any(delta.event_type in _ACTION_REQUIRED_EVENTS for delta in deltas):
        return False
    if any(
        act.requested_service not in {"none", "work_change"}
        for act in observation.message_acts
    ):
        return False
    return not bool(
        (payload.get("collaboration_context") or {}).get(
            "current_exclusive_changes"
        )
    )


__all__ = ["is_human_covered_update"]
