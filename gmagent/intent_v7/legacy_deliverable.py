from __future__ import annotations

"""Mechanical multi-deliverable projection for scalar legacy consumers."""

from ..domain_contracts.task_contract_v7 import fact_evidence, fact_text
from ..task_delta_contract import TaskFieldOperation
from .reducer import StoredNativeFact


def project_legacy_deliverable(
    before_by_id: dict[str, StoredNativeFact],
    after_by_id: dict[str, StoredNativeFact],
) -> TaskFieldOperation | None:
    before = [
        item for item in before_by_id.values()
        if item.fact.kind == "deliverable"
    ]
    after = [
        item for item in after_by_id.values()
        if item.fact.kind == "deliverable"
    ]
    if {item.id for item in before} == {item.id for item in after}:
        return None
    source = after or before
    evidence = list(dict.fromkeys(
        message_id
        for item in source
        for message_id in fact_evidence(item.fact)
    ))
    return TaskFieldOperation(
        field="deliverable",
        operation="set" if after else "remove",
        value="；".join(fact_text(item.fact) for item in source),
        semantic_key="v7:deliverable_projection",
        evidence_message_ids=evidence,
        reason="native_v7_legacy_view",
    )


__all__ = ["project_legacy_deliverable"]
