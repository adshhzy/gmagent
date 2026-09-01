from __future__ import annotations

"""Small constructors for mechanical task-contract field operations."""

from collections import OrderedDict

from ..task_delta_contract import TaskFieldOperation


SCALAR_FIELDS = {
    "title", "objective", "deliverable", "accountable_owner",
    "execution_owner", "deadline", "priority",
}


def contract_operation(
    field: str,
    operation: str,
    value: str | None,
    evidence_message_ids: tuple[str, ...],
    *,
    target_fact_ids: tuple[str, ...] = (),
    reason: str,
) -> TaskFieldOperation:
    return TaskFieldOperation.model_validate({
        "field": field,
        "operation": operation,
        "value": value,
        "semantic_key": field,
        "conflict_key": None,
        "target_fact_ids": list(target_fact_ids),
        "evidence_message_ids": list(evidence_message_ids),
        "reason": reason,
    })


def merge_contract_operation(
    operations: OrderedDict[tuple[str, str], TaskFieldOperation],
    incoming: TaskFieldOperation,
) -> None:
    identity = (
        "__scalar__" if incoming.field in SCALAR_FIELDS
        else str(incoming.value) if incoming.operation != "remove"
        else "remove:" + (
            ",".join(incoming.target_fact_ids) or str(incoming.value or "")
        )
    )
    key = (incoming.field, identity)
    existing = operations.get(key)
    if existing is None or incoming.field in SCALAR_FIELDS:
        operations[key] = incoming
        return
    evidence = list(existing.evidence_message_ids)
    for message_id in incoming.evidence_message_ids:
        if message_id not in evidence:
            evidence.append(message_id)
    data = existing.model_dump(mode="json")
    data["evidence_message_ids"] = evidence
    operations[key] = TaskFieldOperation.model_validate(data)


__all__ = ["contract_operation", "merge_contract_operation"]
