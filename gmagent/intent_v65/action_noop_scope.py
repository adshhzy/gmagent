from __future__ import annotations

"""Typed reasons why the action vocabulary cannot add a new effect."""

from typing import Any

from .action_active_update_scope import is_covered_active_update
from .active_execution_facts import has_active_agent_execution
from .action_human_coverage_scope import is_human_covered_update
from .action_no_agent_scope import is_human_only_state_update
from .action_semantic_coverage_scope import is_semantically_human_covered


def no_action_scope_reason(
    observation: Any, payload: dict[str, Any],
) -> str | None:
    if is_semantically_human_covered(observation, payload):
        return "semantic_human_delivery_covered"
    if is_covered_active_update(observation, payload):
        return "covered_active_update"
    if _is_pre_execution_governance_boundary(observation, payload):
        return "covered_pre_execution_governance_boundary"
    if is_human_covered_update(observation, payload):
        return "covered_human_execution"
    if is_human_only_state_update(observation, payload):
        return "human_only_state_update"
    return None


def _is_pre_execution_governance_boundary(
    observation: Any, payload: dict[str, Any],
) -> bool:
    deltas = observation.task_deltas
    if not deltas or not (
        (payload.get("trusted_action_facts") or {}).get(
            "actor_has_decision_authority"
        )
        and all(
            delta.event_type == "block"
            and delta.execution_commitment == "approver_confirmation"
            and delta.formation_signal == "task_proposed"
            for delta in deltas
        )
        and not any(
            has_active_agent_execution(index, observation, payload)
            for index in range(len(deltas))
        )
    ):
        return False
    return {
        act.requested_service for act in observation.message_acts
    }.issubset({"none", "work_change"})


__all__ = ["no_action_scope_reason"]
