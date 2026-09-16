from __future__ import annotations

"""Typed cost gate for invoking the Action Arbiter; never reads message text."""

from typing import Any

from .action_noop_scope import no_action_scope_reason
from .action_ambiguous_execution_scope import has_ambiguous_active_execution_reference
from ..oneshot_entry.action_boundary import agent_interaction_reason
from ..lifecycle_contract.facts import lifecycle_action_scope


_START_EVIDENCE = {
    "explicit_agent_handoff", "explicit_start_request",
    "explicit_continue_request", "explicit_no_wait_request",
    "actual_reschedule_request",
}
_ACTION_EVENTS = {
    "assign", "cancel", "block", "unblock", "complete", "decision",
    "deadline_change", "priority_change", "approval_required",
}
_ACTIONABLE_EXECUTION_FOLLOWUPS = {
    "status_query", "result_query", "failure_query", "retry", "cancel",
    "reassign", "destructive_change", "followup_work",
}


def action_arbitration_reason(
    observation: Any,
    open_obligations: list[dict[str, Any]] | None = None,
    action_payload: dict[str, Any] | None = None,
) -> str | None:
    if action_payload and (scope := lifecycle_action_scope(observation, action_payload)):
        return f"{scope['version']}_linked_execution_followup"
    if observation.execution_followup in _ACTIONABLE_EXECUTION_FOLLOWUPS:
        return f"execution_followup:{observation.execution_followup}"
    if action_payload and has_ambiguous_active_execution_reference(observation, action_payload):
        return "ambiguous_active_execution_reference"
    if action_payload and (reason := agent_interaction_reason(observation, action_payload)):
        return reason
    if action_payload and no_action_scope_reason(observation, action_payload):
        return None
    deltas = observation.task_deltas
    if not deltas and any(
        item.act_type in {"request", "question", "safety_signal"}
        or item.semantic_kind in {"coordination", "safety"}
        for item in observation.message_acts
    ):
        return "one_shot_or_coordination_act"

    if any(
        item.act_type in {"request", "question"}
        and item.semantic_kind == "scheduled_action"
        and item.requested_service == "work_execution"
        for item in observation.message_acts
    ):
        return "scheduled_service_request"

    work_refs = {
        f"intent:{delta.intent_key}" for delta in deltas
    } | {
        f"{delta.link_type}:{delta.link_id}"
        for delta in deltas
        if delta.link_type in {"task", "candidate"} and delta.link_id
    }
    if any(
        str(item.get("work_intent_id") or "") in work_refs
        for item in (open_obligations or [])
        if item.get("status") == "open"
    ):
        return "open_participation_obligation"

    for delta in deltas:
        if delta.formation_signal in {"task_confirmed", "task_rejected"}:
            return "formation_decision"
        if _START_EVIDENCE.intersection(delta.commitment_evidence):
            return "explicit_execution_evidence"
        if delta.event_type in _ACTION_EVENTS:
            return "action_relevant_lifecycle_event"
        if delta.user_execution_plan is not None:
            return "user_execution_plan"
        if any(op.field in {"risk", "dependency"} for op in delta.field_ops):
            return "risk_or_dependency_change"
    return None


def needs_action_arbitration(
    observation: Any,
    open_obligations: list[dict[str, Any]] | None = None,
    action_payload: dict[str, Any] | None = None,
) -> bool:
    return action_arbitration_reason(
        observation, open_obligations, action_payload,
    ) is not None


def action_arbitration_skip_reason(
    observation: Any, action_payload: dict[str, Any],
) -> str:
    return (
        no_action_scope_reason(observation, action_payload)
        or "typed_no_collaboration_trigger"
    )


__all__ = ["action_arbitration_reason", "action_arbitration_skip_reason", "needs_action_arbitration"]
