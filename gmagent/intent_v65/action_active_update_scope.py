from __future__ import annotations

"""Finite provider affordances for updates to an active Agent execution."""

from typing import Any

from ..intent_shared.directory_identity import same_directory_identity
from .active_execution_facts import has_refreshable_agent_execution


_REFRESHABLE_FIELDS = {
    "title", "objective", "deliverable", "deadline", "scope", "inputs",
    "execution_steps", "user_execution_plan", "acceptance_criteria",
    "constraints", "dependencies", "risks", "required_capabilities",
}


def is_covered_active_update(
    observation: Any, payload: dict[str, Any],
) -> bool:
    deltas = observation.task_deltas
    if not deltas or not all(delta.event_type == "update" for delta in deltas):
        return False
    if not all(
        has_refreshable_agent_execution(index, observation, payload)
        for index in range(len(deltas))
    ):
        return False
    collaboration = payload.get("collaboration_context") or {}
    changes = collaboration.get("current_exclusive_changes") or []
    if any(
        item.get("field") not in _REFRESHABLE_FIELDS
        and not (
            item.get("field") == "execution_owner"
            and same_directory_identity(
                item.get("persisted_value"), item.get("proposed_value"),
                payload.get("group_directory") or [], actor_type="agent",
            )
        )
        for item in changes
    ):
        return False
    explicit = set(
        (payload.get("trusted_action_facts") or {}).get("explicit_agent_refs")
        or []
    )
    linked = collaboration.get("linked_work_facts") or []
    assigned = {
        str(item.get("execution_owner"))
        for item in linked
        if item.get("execution_owner")
    }
    if explicit and linked and not explicit.issubset(assigned):
        return False
    requested_services = {
        act.requested_service for act in observation.message_acts
    }
    return requested_services.issubset({
        "none", "agent_execution", "work_change", "work_execution",
    })


def has_explicit_execution_stop(observation: Any) -> bool:
    return any(delta.event_type == "cancel" for delta in observation.task_deltas)


def constrain_covered_active_update(schema: dict[str, Any]) -> None:
    schema["properties"]["interaction"] = {"type": "null"}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["silent"]
    participation["basis"]["enum"] = ["no_added_value"]
    participation["human_coverage"]["enum"] = ["not_applicable"]
    collaboration = schema["properties"]["work_readiness"]["items"][
        "properties"
    ]["collaboration_state"]
    collaboration["enum"] = ["executing"]


__all__ = [
    "constrain_covered_active_update", "has_explicit_execution_stop",
    "is_covered_active_update",
]
