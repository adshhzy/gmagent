from __future__ import annotations

"""Provider affordances for typed work-readiness evidence."""

from typing import Any

from .action_execution_coverage import has_execution_coverage


def constrain_execution_state(
    schema: dict[str, Any], observation: Any, payload: dict[str, Any],
) -> None:
    """Hide an ungrounded state when no current Delta can be executing."""

    if observation.task_deltas and all(
        has_execution_coverage(index, observation, payload)
        for index in range(len(observation.task_deltas))
    ):
        return
    state = schema["properties"]["work_readiness"]["items"]["properties"][
        "collaboration_state"
    ]
    state["enum"] = [item for item in state["enum"] if item != "executing"]


__all__ = ["constrain_execution_state"]
