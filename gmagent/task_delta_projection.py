from __future__ import annotations

"""Pure projection of one typed TaskDelta onto canonical work state.

This is the single implementation used by both policy preflight and runtime
state mutation. It does not resolve identity, authorize an operation, score
readiness, add timestamps, or create audit history.
"""

from copy import deepcopy
from typing import Any, Mapping

from .task_delta_contract import TaskDelta


SCALAR_FIELDS = {
    "title", "objective", "deliverable", "owner", "accountable_owner",
    "execution_owner", "deadline", "priority",
}
COLLECTION_FIELDS = {
    "participants": "participants",
    "reviewers": "reviewers",
    "approvers": "approvers",
    "delivery_recipients": "delivery_recipients",
    "scope": "scope",
    "inputs": "inputs",
    "execution_steps": "execution_steps",
    "acceptance_criteria": "acceptance_criteria",
    "constraints": "constraints",
    "dependency": "dependencies",
    "risk": "risks",
}


def project_task_delta(
    current: Mapping[str, Any] | None,
    delta: TaskDelta,
) -> dict[str, Any]:
    """Return canonical work facts after applying ``delta`` without effects."""

    result = deepcopy(dict(current or {}))
    result.setdefault("status", "active")
    result.setdefault("has_unresolved_conflicts", False)

    if delta.task_kind != "general" or not result.get("task_kind"):
        result["task_kind"] = delta.task_kind
    result["required_capabilities"] = _unique([
        *(result.get("required_capabilities") or []),
        *delta.required_capabilities,
    ])

    for operation in delta.field_ops:
        field = str(operation.field)
        value = operation.value
        if field in SCALAR_FIELDS:
            if operation.operation == "remove":
                result[field] = "normal" if field == "priority" else None
            else:
                result[field] = value
            continue
        target = COLLECTION_FIELDS.get(field)
        if target is None:
            continue
        values = list(result.get(target) or [])
        if operation.operation == "remove":
            values = [item for item in values if str(item) != str(value)]
        elif operation.operation in {"set", "supersede"}:
            values = [value] if str(value or "").strip() else []
        elif str(value or "").strip() and value not in values:
            values.append(value)
        result[target] = values

    if delta.user_execution_plan is not None:
        result["user_execution_plan"] = delta.user_execution_plan.model_dump()
    else:
        result.setdefault("user_execution_plan", None)
    result["evidence_message_ids"] = _unique([
        *(result.get("evidence_message_ids") or []),
        *delta.evidence_message_ids,
    ])
    result["confidence"] = max(
        float(result.get("confidence") or 0),
        float(delta.confidence),
    )
    return result


def _unique(values: list[Any]) -> list[Any]:
    result: list[Any] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


__all__ = [
    "COLLECTION_FIELDS",
    "SCALAR_FIELDS",
    "project_task_delta",
]
