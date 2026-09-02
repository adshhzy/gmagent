from __future__ import annotations

"""One-way compatibility view from authoritative V7 state.

The adapter never reads legacy state and never feeds its output back into V7.
It exists only while older Planner/UI DTOs still consume TaskFieldOperation.
"""

from typing import Any

from ..domain_contracts import SemanticObservation
from ..domain_contracts.task_contract_v7 import fact_evidence, fact_text
from ..task_delta_contract import TaskFieldOperation
from .legacy_deliverable import project_legacy_deliverable
from .reducer import NativeTaskContractState, StoredNativeFact


def attach_native_contract_and_legacy_view(
    observation: SemanticObservation,
    *,
    contracts: list[Any],
    before_states: dict[int, NativeTaskContractState | None],
    after_states: dict[int, NativeTaskContractState],
) -> SemanticObservation:
    by_index = {item.delta_index: item for item in contracts}
    data = observation.model_dump(mode="json")
    data["native_task_contracts"] = [
        item.model_dump(mode="json") for item in contracts
    ]
    for index, delta in enumerate(data["task_deltas"]):
        if index not in by_index:
            continue
        # V7 owns all task facts. Observer field_ops are useful only as an
        # initial semantic signal; they are not allowed into final state.
        operations = _legacy_diff(
            before_states.get(index), after_states[index],
        )
        delta["field_ops"] = [
            item.model_dump(mode="json") for item in operations
        ]
        delta["task_fact_authority"] = "native_v7"
        evidence = list(delta.get("evidence_message_ids") or [])
        for operation in operations:
            for message_id in operation.evidence_message_ids:
                if message_id not in evidence:
                    evidence.append(message_id)
        delta["evidence_message_ids"] = evidence
    return SemanticObservation.model_validate(data)


def strip_legacy_task_facts(
    observation: SemanticObservation,
    delta_indexes: list[int],
) -> SemanticObservation:
    data = observation.model_dump(mode="json")
    for index in delta_indexes:
        if 0 <= index < len(data["task_deltas"]):
            data["task_deltas"][index]["field_ops"] = []
            data["task_deltas"][index]["task_fact_authority"] = "native_v7"
    return SemanticObservation.model_validate(data)


def _legacy_diff(
    before: NativeTaskContractState | None,
    after: NativeTaskContractState,
) -> list[TaskFieldOperation]:
    before_by_id = {
        item.id: item for item in (before.active_facts() if before else [])
    }
    after_by_id = {item.id: item for item in after.active_facts()}
    removed = [
        item for fact_id, item in before_by_id.items()
        if fact_id not in after_by_id
    ]
    added = [
        item for fact_id, item in after_by_id.items()
        if fact_id not in before_by_id
    ]

    added_scalar_fields = {
        mapped[0]
        for item in added
        for mapped in [_legacy_value(item)]
        if mapped is not None and mapped[0] in _SCALAR_FIELDS
    }
    result: list[TaskFieldOperation] = []
    deliverable = project_legacy_deliverable(before_by_id, after_by_id)
    if deliverable is not None:
        result.append(deliverable)
    for item in removed:
        if item.fact.kind == "deliverable":
            continue
        mapped = _legacy_value(item)
        if mapped is None:
            continue
        field, value = mapped
        if field in _SCALAR_FIELDS and field in added_scalar_fields:
            continue
        result.append(TaskFieldOperation(
            field=field,
            operation="remove",
            value=value,
            semantic_key=f"v7:{item.id}",
            evidence_message_ids=list(fact_evidence(item.fact)),
            reason="native_v7_legacy_view",
        ))
    for item in added:
        if item.fact.kind == "deliverable":
            continue
        mapped = _legacy_value(item)
        if mapped is None:
            continue
        field, value = mapped
        result.append(TaskFieldOperation(
            field=field,
            operation="set" if field in _SCALAR_FIELDS else "add",
            value=value,
            semantic_key=f"v7:{item.id}",
            evidence_message_ids=list(fact_evidence(item.fact)),
            reason="native_v7_legacy_view",
        ))
    return result


_SCALAR_FIELDS = {
    "title", "objective", "deliverable", "accountable_owner",
    "execution_owner", "deadline", "priority",
}


def _legacy_value(item: StoredNativeFact) -> tuple[str, str] | None:
    fact = item.fact
    kind = fact.kind
    direct = {
        "title": "title",
        "objective": "objective",
        "deliverable": "deliverable",
        "accountable_owner": "accountable_owner",
        "execution_owner": "execution_owner",
        "deadline": "deadline",
        "priority": "priority",
        "participant": "participants",
        "reviewer": "reviewers",
        "approver": "approvers",
        "delivery_recipient": "delivery_recipients",
        "scope": "scope",
        "input": "inputs",
        "execution_step": "execution_steps",
        "prerequisite": "dependency",
        "risk": "risk",
    }
    if kind == "unresolved":
        return None
    if kind == "priority" and fact_text(fact) not in {
        "low", "normal", "high", "urgent",
    }:
        # The legacy record cannot represent source-native priorities such as
        # P0 without a lossy semantic conversion. Native V7 remains authoritative.
        return None
    if kind == "requirement":
        field = (
            "acceptance_criteria"
            if fact.applies_at == "completion"
            else "constraints"
        )
        return field, fact_text(fact)
    field = direct.get(kind)
    return (field, fact_text(fact)) if field else None


__all__ = [
    "attach_native_contract_and_legacy_view", "strip_legacy_task_facts",
]
