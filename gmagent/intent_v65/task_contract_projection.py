from __future__ import annotations

"""Mechanical projection of compiler-authored canonical contract facts."""

from collections import OrderedDict

from ..domain_contracts import ObservedTaskDelta, SemanticObservation
from ..task_delta_contract import TaskFieldOperation
from .task_contract_operations import (
    contract_operation,
    merge_contract_operation,
)
from .task_contract_schema import CompiledTaskContract, TaskContractCompilation


def apply_compiled_contracts(
    observation: SemanticObservation,
    compilation: TaskContractCompilation,
    *,
    retire_contract_values: dict[int, dict[str, list[str]]] | None = None,
    operation_reason: str = "task_contract_compiler",
) -> SemanticObservation:
    contracts = {item.delta_index: item for item in compilation.contracts}
    deltas = tuple(
        _apply_patch(
            delta,
            contracts[index],
            retire_values=(retire_contract_values or {}).get(index),
            operation_reason=operation_reason,
        ) if index in contracts else delta
        for index, delta in enumerate(observation.task_deltas)
    )
    return SemanticObservation.model_validate({
        **observation.model_dump(mode="json"),
        "task_deltas": [item.model_dump(mode="json") for item in deltas],
    })


def _apply_patch(
    delta: ObservedTaskDelta,
    contract: CompiledTaskContract,
    *,
    retire_values: dict[str, list[str]] | None,
    operation_reason: str,
) -> ObservedTaskDelta:
    operations: OrderedDict[tuple[str, str], TaskFieldOperation] = OrderedDict()
    for operation in delta.field_ops:
        merge_contract_operation(operations, operation)
    # V2 may explicitly reclassify an existing fact. Retire only the exact old
    # field/value selected by the typed projection; omitted facts remain intact.
    # This never performs fuzzy text matching or changes non-contract fields.
    for field, source in (
        ("constraints", "constraints"),
        ("dependency", "dependencies"),
        ("risk", "risks"),
        ("acceptance_criteria", "acceptance_criteria"),
    ):
        for value in (retire_values or {}).get(source, []):
            merge_contract_operation(operations, contract_operation(
                field, "remove", value, (), reason=operation_reason,
            ))
    # The canonical contract describes the state after this boundary. Apply
    # withdrawals before replacement values so an owner/deadline update cannot
    # remove the value compiled from the same evidence turn.
    for item in contract.scalar_removals:
        merge_contract_operation(operations, contract_operation(
            item.field, "remove", None, item.evidence_message_ids,
            target_fact_ids=item.target_fact_ids,
            reason=operation_reason,
        ))
    for item in contract.collection_removals:
        merge_contract_operation(operations, contract_operation(
            item.field, "remove", None, item.evidence_message_ids,
            target_fact_ids=item.target_fact_ids,
            reason=operation_reason,
        ))
    for field in (
        "title", "deliverable", "accountable_owner", "execution_owner",
        "deadline",
    ):
        item = getattr(contract.canonical, field)
        if item is None:
            continue
        merge_contract_operation(operations, contract_operation(
            field, "set", item.value, item.evidence_message_ids,
            reason=operation_reason,
        ))
    for source, target in (
        ("participants", "participants"),
        ("constraints", "constraints"),
        ("dependencies", "dependency"),
        ("risks", "risk"),
        ("acceptance_criteria", "acceptance_criteria"),
    ):
        for item in getattr(contract.canonical, source):
            merge_contract_operation(operations, contract_operation(
                target, "add", item.value, item.evidence_message_ids,
                reason=operation_reason,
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
__all__ = ["apply_compiled_contracts"]
