from __future__ import annotations

"""Typed evidence that a work item already has an executor."""

from typing import Any

from .active_execution_facts import execution_refs_for_delta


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
            and not _expands_required_capabilities(delta, item)
            for field in ("execution_owner", "owner")
            if str(item.get(field) or "").strip()
        )
    return values


def _expands_required_capabilities(
    delta: Any, work_item: dict[str, Any],
) -> bool:
    existing = {
        str(item).strip().casefold()
        for item in work_item.get("required_capabilities") or []
        if str(item or "").strip()
    }
    current = {
        str(item).strip().casefold()
        for item in delta.required_capabilities
        if str(item or "").strip()
    }
    return bool(existing and current.difference(existing))


__all__ = [
    "has_execution_coverage", "has_structured_human_executor",
]
