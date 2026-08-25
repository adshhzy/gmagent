from __future__ import annotations

"""Exact Agent execution lineage facts used by action contracts."""

from typing import Any


def execution_refs_for_delta(delta: Any) -> set[str]:
    refs = {f"work:{delta.intent_key}", f"intent:{delta.intent_key}"}
    if delta.link_id:
        refs.add(f"{delta.link_type}:{delta.link_id}")
    return refs


def has_active_agent_execution(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    return _has_execution(
        index, observation, payload, "active_execution_work_refs",
    )


def has_refreshable_agent_execution(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    return _has_execution(
        index, observation, payload, "refreshable_execution_work_refs",
    )


def _has_execution(
    index: int, observation: Any, payload: dict[str, Any], key: str,
) -> bool:
    if index < 0 or index >= len(observation.task_deltas):
        return False
    facts = payload.get("trusted_action_facts") or {}
    refs = facts.get(key)
    if refs is None and key == "refreshable_execution_work_refs":
        refs = facts.get("active_execution_work_refs") or []
    return bool(
        execution_refs_for_delta(observation.task_deltas[index])
        & {str(item) for item in refs or []}
    )


def has_recent_effect_on_delta(
    delta: Any, payload: dict[str, Any],
) -> bool:
    refs = execution_refs_for_delta(delta)
    return any(
        _is_execution_effect(item)
        and refs.intersection(
            str(ref) for ref in item.get("source_work_refs") or []
        )
        for item in payload.get("recent_interventions") or []
    )


def _is_execution_effect(item: dict[str, Any]) -> bool:
    return bool(
        item.get("agent_task_ids")
        or item.get("external_action") == "dispatch_agent"
        or item.get("action") in {"create_agent_task", "execute_agent"}
    )


__all__ = [
    "execution_refs_for_delta", "has_active_agent_execution",
    "has_recent_effect_on_delta", "has_refreshable_agent_execution",
]
