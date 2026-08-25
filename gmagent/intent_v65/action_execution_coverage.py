from __future__ import annotations

"""Typed evidence that a work item already has an executor."""

from typing import Any


def has_execution_coverage(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    if index < 0 or index >= len(observation.task_deltas):
        return False
    delta = observation.task_deltas[index]
    if delta.execution_commitment == "proposer_commitment":
        return True
    if _executor_values(delta, payload):
        return True
    refs = {
        f"work:{delta.intent_key}", f"intent:{delta.intent_key}",
    }
    if delta.link_id:
        refs.add(f"{delta.link_type}:{delta.link_id}")
    active = {
        str(item)
        for item in (
            (payload.get("trusted_action_facts") or {}).get(
                "active_execution_work_refs"
            ) or []
        )
    }
    return bool(refs.intersection(active))


def has_structured_human_executor(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    if index < 0 or index >= len(observation.task_deltas):
        return False
    values = _executor_values(observation.task_deltas[index], payload)
    human_refs = {
        str(value).strip().casefold()
        for member in payload.get("group_directory") or []
        if member.get("actor_type") == "human"
        for value in (
            member.get("id"), member.get("name"), member.get("display_name"),
            member.get("displayName"), *(member.get("aliases") or []),
        )
        if str(value or "").strip()
    }
    return any(value.casefold() in human_refs for value in values)


def _executor_values(delta: Any, payload: dict[str, Any]) -> list[str]:
    values = [
        str(operation.value or "").strip()
        for operation in delta.field_ops
        if operation.field in {"execution_owner", "owner"}
        and operation.operation in {"set", "supersede"}
        and str(operation.value or "").strip()
    ]
    if delta.link_id:
        values.extend(
            str(item.get(field) or "").strip()
            for item in payload.get("work_items") or []
            if str(item.get("type") or "") == delta.link_type
            and str(item.get("id") or "") == str(delta.link_id)
            for field in ("execution_owner", "owner")
            if str(item.get(field) or "").strip()
        )
    return values


__all__ = ["has_execution_coverage", "has_structured_human_executor"]
