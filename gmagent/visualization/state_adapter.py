from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any


def _collection(snapshot: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
    value: Any = None
    for key in keys:
        if key in snapshot:
            value = snapshot.get(key)
            break
    if isinstance(value, dict):
        value = value.values()
    if not isinstance(value, (list, tuple, dict_values)):
        return []
    return [copy.deepcopy(item) for item in value if isinstance(item, dict)]


# ``dict_values`` cannot be used in isinstance without retaining its runtime type.
dict_values = type({}.values())


@dataclass(frozen=True)
class CanonicalGroupState:
    schema_version: str
    group: dict[str, Any]
    messages: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    agent_tasks: list[dict[str, Any]]
    goal_tracks: list[dict[str, Any]]
    action_plans: list[dict[str, Any]]


def adapt_group_snapshot(snapshot: dict[str, Any]) -> CanonicalGroupState:
    """Normalize public V5/V6 aliases without importing either intent engine."""

    return CanonicalGroupState(
        schema_version=str(
            snapshot.get("schemaVersion")
            or snapshot.get("schema_version")
            or "unknown"
        ),
        group=copy.deepcopy(snapshot.get("group") or {}),
        messages=_collection(snapshot, "messages"),
        candidates=_collection(snapshot, "candidates"),
        tasks=_collection(snapshot, "tasks"),
        agent_tasks=_collection(snapshot, "agentTasks", "agent_tasks"),
        goal_tracks=_collection(snapshot, "goalTracks", "goal_tracks"),
        action_plans=_collection(snapshot, "actionPlans", "action_plans"),
    )


__all__ = ["CanonicalGroupState", "adapt_group_snapshot"]
