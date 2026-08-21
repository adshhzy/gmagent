from __future__ import annotations

"""Evidence IDs visible to action decisions."""


def action_evidence_ids(payload: dict) -> set[str]:
    current = payload.get("current_message") or {}
    result = {
        str(item.get("id"))
        for item in payload.get("recent_messages") or []
        if isinstance(item, dict) and item.get("id")
    } | ({str(current.get("id"))} if current.get("id") else set())
    semantic = payload.get("semantic_observation") or {}
    for item in [
        *(semantic.get("message_acts") or []),
        *(semantic.get("task_deltas") or []),
    ]:
        if not isinstance(item, dict):
            continue
        result.update(str(value) for value in item.get("evidence_message_ids") or [])
        for operation in item.get("field_ops") or []:
            if isinstance(operation, dict):
                result.update(
                    str(value)
                    for value in operation.get("evidence_message_ids") or []
                )
    for item in payload.get("work_items") or []:
        if isinstance(item, dict):
            result.update(
                str(value)
                for value in item.get("evidence_message_ids") or []
            )
    return result


__all__ = ["action_evidence_ids"]
