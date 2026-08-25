from __future__ import annotations

"""Reject a second suggestion for an exact work lineage already executing."""

from typing import Any


def validate_active_execution_suggestion(
    decision: Any, observation: Any, payload: dict[str, Any],
) -> None:
    interaction = decision.proposals.interaction
    if interaction is None or interaction.action != "suggest_agent_task":
        return
    active = set(
        (payload.get("trusted_action_facts") or {}).get(
            "active_execution_work_refs", []
        )
    )
    for index in interaction.source_delta_indexes:
        if index < 0 or index >= len(observation.task_deltas):
            continue
        delta = observation.task_deltas[index]
        ref = (
            f"{delta.link_type}:{delta.link_id}"
            if delta.link_type in {"candidate", "task"} and delta.link_id
            else ""
        )
        if ref and ref in active:
            raise ValueError(
                "action_active_execution_work_cannot_be_suggested_again"
            )


__all__ = ["validate_active_execution_suggestion"]
