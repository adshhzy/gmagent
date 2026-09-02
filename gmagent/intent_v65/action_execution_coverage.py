from __future__ import annotations

"""Typed evidence that a work item already has an executor."""

from typing import Any

from .active_execution_facts import execution_refs_for_delta
from .action_executor_facts import (
    executor_values, has_structured_human_executor,
)


def has_execution_coverage(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    if index < 0 or index >= len(observation.task_deltas):
        return False
    delta = observation.task_deltas[index]
    if delta.execution_commitment == "proposer_commitment":
        return True
    if executor_values(delta, payload):
        return True
    refs = execution_refs_for_delta(delta)
    active = {
        str(item)
        for item in (
            (payload.get("trusted_action_facts") or {}).get(
                "active_execution_work_refs"
            ) or []
        )
    }
    return bool(refs.intersection(active))
__all__ = [
    "has_execution_coverage", "has_structured_human_executor",
]
