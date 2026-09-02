from __future__ import annotations

"""Mechanical projection from the compact V7.2 provider contract."""

from typing import Any

from ..domain_contracts.task_contract_v7_operations import NativeTaskContractDelta
from .unified_facets import facet_payload


def project_native_contract(
    body: Any,
    *,
    delta_index: int,
    boundary: str,
    scalar_evidence_message_ids: tuple[str, ...],
) -> NativeTaskContractDelta:
    scalar_payload = {
        key: getattr(body, key)
        for key in (
            "title", "objective", "accountable_owner", "execution_owner",
            "deadline", "priority",
        )
        if getattr(body, key) is not None
    }
    facts = [
        {
            "kind": kind,
            "value": value,
            "evidence_message_ids": list(scalar_evidence_message_ids),
        }
        for kind, value in scalar_payload.items()
    ]
    facts.extend(fact_payload(item) for item in body.facts)
    facts.extend(facet_payload("requirement", item) for item in body.requirements)
    facts.extend(facet_payload("prerequisite", item) for item in body.prerequisites)
    facts.extend(facet_payload("risk", item) for item in body.risks)
    return NativeTaskContractDelta.model_validate({
        "delta_index": delta_index,
        "boundary": boundary,
        "facts": facts,
        "supersede_facts": [
            {
                "operation": "supersede",
                "target_fact_id": item.target_fact_id,
                "fact": fact_payload(item.fact),
            }
            for item in body.supersede_facts
        ],
        "remove_facts": [
            {"operation": "remove", **item.model_dump(mode="json")}
            for item in body.remove_facts
        ],
    })


def fact_payload(fact: Any) -> dict[str, Any]:
    value = fact.model_dump(mode="json")
    if value.get("kind") == "unresolved":
        value["clarification_question"] = value.pop("clarifying_question")
    return value


__all__ = ["project_native_contract"]
