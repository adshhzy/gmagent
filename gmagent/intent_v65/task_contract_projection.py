from __future__ import annotations

"""Mechanical projection of compiler-authored canonical contract facts."""

from collections import OrderedDict

from ..domain_contracts import ObservedTaskDelta, SemanticObservation
from ..task_delta_contract import TaskFieldOperation
from .task_contract_schema import CompiledTaskContract, TaskContractCompilation


_SCALAR_FIELDS = {
    "title", "objective", "deliverable", "accountable_owner",
    "execution_owner", "deadline", "priority",
}


def apply_compiled_contracts(
    observation: SemanticObservation,
    compilation: TaskContractCompilation,
) -> SemanticObservation:
    contracts = {item.delta_index: item for item in compilation.contracts}
    deltas = tuple(
        _apply_patch(delta, contracts[index]) if index in contracts else delta
        for index, delta in enumerate(observation.task_deltas)
    )
    return SemanticObservation.model_validate({
        **observation.model_dump(mode="json"),
        "task_deltas": [item.model_dump(mode="json") for item in deltas],
    })


def _apply_patch(
    delta: ObservedTaskDelta,
    contract: CompiledTaskContract,
) -> ObservedTaskDelta:
    operations: OrderedDict[tuple[str, str], TaskFieldOperation] = OrderedDict()
    for operation in delta.field_ops:
        _merge(operations, operation)
    # The canonical contract describes the state after this boundary. Apply
    # withdrawals before replacement values so an owner/deadline update cannot
    # remove the value compiled from the same evidence turn.
    for item in contract.scalar_removals:
        _merge(operations, _operation(
            item.field, "remove", None, item.evidence_message_ids,
            target_fact_ids=item.target_fact_ids,
        ))
    for item in contract.collection_removals:
        _merge(operations, _operation(
            item.field, "remove", None, item.evidence_message_ids,
            target_fact_ids=item.target_fact_ids,
        ))
    for field in (
        "title", "deliverable", "accountable_owner", "execution_owner",
        "deadline",
    ):
        item = getattr(contract.canonical, field)
        if item is None:
            continue
        _merge(operations, _operation(
            field, "set", item.value, item.evidence_message_ids,
        ))
    for source, target in (
        ("participants", "participants"),
        ("constraints", "constraints"),
        ("dependencies", "dependency"),
        ("risks", "risk"),
        ("acceptance_criteria", "acceptance_criteria"),
    ):
        for item in getattr(contract.canonical, source):
            _merge(operations, _operation(
                target, "add", item.value, item.evidence_message_ids,
            ))
    evidence = list(delta.evidence_message_ids)
    for operation in operations.values():
        for message_id in operation.evidence_message_ids:
            if message_id not in evidence:
                evidence.append(message_id)
    data = delta.model_dump(mode="json")
    data["field_ops"] = [item.model_dump(mode="json") for item in operations.values()]
    data["evidence_message_ids"] = evidence
    return ObservedTaskDelta.model_validate(data)


def _operation(
    field: str,
    operation: str,
    value: str | None,
    evidence_message_ids: tuple[str, ...],
    *,
    target_fact_ids: tuple[str, ...] = (),
) -> TaskFieldOperation:
    return TaskFieldOperation.model_validate({
        "field": field,
        "operation": operation,
        "value": value,
        "semantic_key": field,
        "conflict_key": None,
        "target_fact_ids": list(target_fact_ids),
        "evidence_message_ids": list(evidence_message_ids),
        "reason": "task_contract_compiler_v613",
    })


def _merge(
    operations: OrderedDict[tuple[str, str], TaskFieldOperation],
    incoming: TaskFieldOperation,
) -> None:
    identity = (
        "__scalar__" if incoming.field in _SCALAR_FIELDS
        else str(incoming.value) if incoming.operation != "remove"
        else "remove:" + ",".join(incoming.target_fact_ids)
    )
    key = (incoming.field, identity)
    existing = operations.get(key)
    if existing is None or incoming.field in _SCALAR_FIELDS:
        operations[key] = incoming
        return
    evidence = list(existing.evidence_message_ids)
    for message_id in incoming.evidence_message_ids:
        if message_id not in evidence:
            evidence.append(message_id)
    data = existing.model_dump(mode="json")
    data["evidence_message_ids"] = evidence
    operations[key] = TaskFieldOperation.model_validate(data)


__all__ = ["apply_compiled_contracts"]
