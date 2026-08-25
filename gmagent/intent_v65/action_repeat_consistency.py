from __future__ import annotations

"""Finite idempotency boundary for repeated outward interactions.

The check compares typed work lineage and prior action type only.  It does not
read chat text, choose a replacement action or alter semantic observations.
"""

from typing import Any


def validate_repeated_interaction(
    decision: Any,
    observation: Any,
    payload: dict[str, Any],
) -> None:
    interaction = decision.proposals.interaction
    if (
        interaction is None
        or interaction.action != "suggest_agent_task"
        or interaction.timing_basis != "mature_unowned_work"
    ):
        return
    refs = _source_refs(observation, interaction.source_delta_indexes)
    if not refs:
        return
    for previous in payload.get("recent_interventions") or []:
        if previous.get("interaction_action") != "suggest_agent_task":
            continue
        prior_refs = {
            str(item) for item in previous.get("source_work_refs") or []
        }
        if refs.intersection(prior_refs):
            raise ValueError("action_repeated_mature_work_suggestion")


def _source_refs(observation: Any, indexes: tuple[int, ...]) -> set[str]:
    refs: set[str] = set()
    for index in indexes:
        if index < 0 or index >= len(observation.task_deltas):
            continue
        delta = observation.task_deltas[index]
        refs.add(f"work:{delta.intent_key}")
        if delta.link_id:
            refs.add(f"{delta.link_type}:{delta.link_id}")
    return refs


__all__ = ["validate_repeated_interaction"]
