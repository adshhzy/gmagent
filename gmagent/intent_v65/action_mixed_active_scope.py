from __future__ import annotations

"""Provider constraints for no-op active branches in mixed messages."""

from typing import Any

from .active_execution_facts import has_refreshable_agent_execution


def constrain_mixed_active_updates(
    schema: dict[str, Any], observation: Any, payload: dict[str, Any],
) -> None:
    if observation.execution_followup != "compatible_update":
        return
    readiness = schema["properties"]["work_readiness"]["items"]
    conditions = readiness.setdefault("allOf", [])
    for index, delta in enumerate(observation.task_deltas):
        if (
            delta.event_type != "update"
            or delta.field_ops
            or delta.user_execution_plan is not None
            or not has_refreshable_agent_execution(index, observation, payload)
        ):
            continue
        conditions.append({
            "if": {
                "properties": {"source_delta_index": {"const": index}},
                "required": ["source_delta_index"],
            },
            "then": {
                "properties": {
                    "collaboration_state": {"enum": ["executing"]},
                },
            },
        })


__all__ = ["constrain_mixed_active_updates"]
