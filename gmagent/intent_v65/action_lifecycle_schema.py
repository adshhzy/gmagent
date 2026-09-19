from __future__ import annotations

"""Finite Action affordances for typed execution follow-up intents."""

from typing import Any

from .action_schema_execution import execution_actions, set_execution_actions


def constrain_execution_followup(schema: dict[str, Any], observation: Any) -> None:
    intent = observation.execution_followup
    allowed = execution_actions(schema)
    if intent in {"status_query", "result_query", "failure_query"}:
        allowed.clear()
    # compatible_update is deliberately not cleared here. A single message
    # may update one active execution and also request a new independent child
    # task. The exact all-deltas-covered case is constrained later by
    # action_active_update_scope; a message-level enum must not erase the new
    # child's execution affordance.
    elif intent == "cancel":
        allowed.intersection_update({"stop_execution", "request_approval"})
    elif intent in {"reassign", "retry"}:
        from ..execution_control import enabled
        allowed.intersection_update({"dispatch_agent", "decompose_task"} | (
            {"stop_execution", "request_approval"} if enabled() and intent == 'reassign' else set()))
    elif intent == "destructive_change":
        # An incompatible revision must end/supersede the current envelope and
        # re-enter planning.  Directly dispatching the old single-Agent shape
        # would silently treat a destructive change as a compatible refresh.
        allowed.intersection_update({
            "stop_execution", "decompose_task", "request_approval",
        })
    set_execution_actions(schema, allowed)


__all__ = ["constrain_execution_followup"]
