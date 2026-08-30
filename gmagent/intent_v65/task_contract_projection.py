from __future__ import annotations

"""Mechanical projection of compiler facts into canonical TaskDelta ops."""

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
        _apply_contract(delta, contracts[index])
        if index in contracts else delta
        for index, delta in enumerate(observation.task_deltas)
    )
    return SemanticObservation.model_validate({
        **observation.model_dump(mode="json"),
        "task_deltas": [item.model_dump(mode="json") for item in deltas],
    })


def _apply_contract(
    delta: ObservedTaskDelta,
    contract: CompiledTaskContract,
) -> ObservedTaskDelta:
    operations: OrderedDict[tuple[str, str], TaskFieldOperation] = OrderedDict()
    for operation in delta.field_ops:
        _merge_operation(operations, operation)

    for fact in contract.requirement_facts:
        for facet in fact.facets:
            _merge_operation(operations, _operation(
                facet,
                "set" if facet in _SCALAR_FIELDS else "add",
                fact.value,
                fact.evidence_message_ids,
            ))
    # Consolidated core facts are authoritative over any atomic fact that the
    # provider also classified into a scalar facet.
    for field in ("title", "objective", "deliverable", "deadline", "priority"):
        fact = getattr(contract, field)
        if fact is not None:
            _merge_operation(operations, _operation(
                field, "set", fact.value, fact.evidence_message_ids,
            ))
    for field in ("accountable_owner", "execution_owner"):
        role = getattr(contract, field)
        if role is not None:
            _merge_operation(operations, _operation(
                field, "set", role.member_ref, role.evidence_message_ids,
            ))
    for fact in contract.role_facts:
        for role in fact.roles:
            _merge_operation(operations, _operation(
                role,
                "set" if role in _SCALAR_FIELDS else "add",
                fact.member_ref,
                fact.evidence_message_ids,
            ))

    evidence = list(delta.evidence_message_ids)
    for operation in operations.values():
        for message_id in operation.evidence_message_ids:
            if message_id not in evidence:
                evidence.append(message_id)
    data = delta.model_dump(mode="json")
    data["field_ops"] = [
        item.model_dump(mode="json") for item in operations.values()
    ]
    data["evidence_message_ids"] = evidence
    return ObservedTaskDelta.model_validate(data)


def _operation(
    field: str,
    operation: str,
    value: str,
    evidence_message_ids: tuple[str, ...],
) -> TaskFieldOperation:
    return TaskFieldOperation.model_validate({
        "field": field,
        "operation": operation,
        "value": value,
        "semantic_key": field,
        "conflict_key": None,
        "target_fact_ids": [],
        "evidence_message_ids": list(evidence_message_ids),
        "reason": "task_contract_compiler",
    })


def _merge_operation(
    operations: OrderedDict[tuple[str, str], TaskFieldOperation],
    incoming: TaskFieldOperation,
) -> None:
    key = (
        incoming.field,
        "__scalar__" if incoming.field in _SCALAR_FIELDS else str(incoming.value),
    )
    existing = operations.get(key)
    if existing is None:
        operations[key] = incoming
        return
    if incoming.field in _SCALAR_FIELDS:
        # Compiler facts are appended after Observer facts and therefore own
        # the consolidated scalar contract. This is an LLM-authored semantic
        # result, not a local text interpretation.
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
