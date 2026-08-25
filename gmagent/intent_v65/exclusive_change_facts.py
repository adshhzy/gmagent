from __future__ import annotations

"""Project current exclusive changes beside persisted values for LLM review."""

from typing import Any

from .contracts import SemanticObservation


def project_exclusive_changes(
    observation: SemanticObservation,
    work_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_ref = {
        (str(item.get("type")), str(item.get("id"))): item
        for item in work_items
        if item.get("id")
    }
    result: list[dict[str, Any]] = []
    for index, delta in enumerate(observation.task_deltas):
        existing = by_ref.get((delta.link_type, str(delta.link_id)), {})
        for operation in delta.field_ops:
            if operation.operation not in {"set", "supersede"}:
                continue
            current = existing.get(operation.field)
            if current in (None, "", [], {}) or current == operation.value:
                continue
            result.append({
                "delta_index": index,
                "work_ref": f"{delta.link_type}:{delta.link_id}",
                "event_type": delta.event_type,
                "field": operation.field,
                "operation": operation.operation,
                "conflict_key": operation.conflict_key or operation.semantic_key,
                "persisted_value": current,
                "proposed_value": operation.value,
            })
            if len(result) >= 6:
                return result
    return result


__all__ = ["project_exclusive_changes"]
