from __future__ import annotations

"""Typed facts about human execution ownership for one exact delivery."""

from typing import Any


def has_structured_human_executor(
    index: int, observation: Any, payload: dict[str, Any],
) -> bool:
    if index < 0 or index >= len(observation.task_deltas):
        return False
    delta = observation.task_deltas[index]
    if delta.delivery_coverage in {"uncovered", "integration_uncovered"}:
        # A historical work owner or leaf contributor cannot override the
        # Observer's typed fact about this exact next delivery.
        return False
    values = executor_values(delta, payload)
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


def executor_values(delta: Any, payload: dict[str, Any]) -> list[str]:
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


__all__ = ["executor_values", "has_structured_human_executor"]
