from __future__ import annotations

"""Select evidence by typed lineage IDs without interpreting message text."""

from typing import Any

from ..domain_contracts import SemanticObservation


def select_native_contract_evidence(
    *,
    message: Any,
    observation: SemanticObservation,
    delta_indexes: list[int],
    message_history: list[dict[str, Any]],
    selected_work: list[dict[str, Any]],
    context_tail: int,
    maximum: int = 48,
) -> tuple[list[dict[str, str]], list[str]]:
    lineage_ids = _lineage_ids(observation, delta_indexes, selected_work)
    current_id = str(getattr(message, "id", ""))
    if current_id:
        lineage_ids.add(current_id)
    normalized = [_compact_message(item) for item in message_history]
    normalized = [item for item in normalized if item is not None]
    if current_id and not any(item["id"] == current_id for item in normalized):
        normalized.append({
            "id": current_id,
            "author": str(getattr(message, "author", "")),
            "text": str(getattr(message, "text", ""))[:1600],
        })
    context_ids = {item["id"] for item in normalized[-max(0, context_tail):]}
    selected_ids = lineage_ids.union(context_ids)
    chosen = [item for item in normalized if item["id"] in selected_ids]
    chosen = _bounded(chosen, lineage_ids, current_id, maximum)
    messages = [{
        **item,
        "relation": (
            "current" if item["id"] == current_id
            else "lineage" if item["id"] in lineage_ids
            else "formation_context"
        ),
    } for item in chosen]
    return messages, [item["id"] for item in messages]


def _lineage_ids(
    observation: SemanticObservation,
    delta_indexes: list[int],
    selected_work: list[dict[str, Any]],
) -> set[str]:
    values: set[str] = set()
    for index in delta_indexes:
        delta = observation.task_deltas[index]
        values.update(str(item) for item in delta.evidence_message_ids if item)
        for operation in delta.field_ops:
            values.update(str(item) for item in operation.evidence_message_ids if item)
    for work in selected_work:
        values.update(str(item) for item in work.get("evidence_message_ids") or [] if item)
        for event in work.get("history") or []:
            if isinstance(event, dict) and event.get("message_id"):
                values.add(str(event["message_id"]))
    return values


def _compact_message(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    message_id = str(item.get("id") or item.get("message_id") or "")
    if not message_id:
        return None
    return {
        "id": message_id,
        "author": str(item.get("author") or ""),
        "text": str(item.get("text") or "")[:1600],
    }


def _bounded(
    values: list[dict[str, str]],
    lineage_ids: set[str],
    current_id: str,
    maximum: int,
) -> list[dict[str, str]]:
    if len(values) <= maximum:
        return values
    priority_ids = lineage_ids.union({current_id} if current_id else set())
    priority = [item for item in values if item["id"] in priority_ids]
    if len(priority) >= maximum:
        head = priority[:max(1, maximum // 3)]
        tail = priority[-(maximum - len(head)):]
        keep = {item["id"] for item in (*head, *tail)}
        return [item for item in values if item["id"] in keep]
    context = [item for item in values if item["id"] not in priority_ids]
    keep = {item["id"] for item in priority}
    keep.update(item["id"] for item in context[-(maximum - len(priority)):])
    return [item for item in values if item["id"] in keep]


__all__ = ["select_native_contract_evidence"]
