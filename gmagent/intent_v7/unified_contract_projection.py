from __future__ import annotations

"""Mechanical projection from V7.3 named provider channels."""

from typing import Any

from ..domain_contracts.task_contract_v7_operations import NativeTaskContractDelta
from .unified_fact_channels import (
    COLLECTION_FIELDS_V73, FIELD_KIND_V73, SCALAR_FIELDS_V73,
)

def project_native_contract(
    body: Any,
    *,
    delta_index: int,
    boundary: str,
    event_evidence_message_ids: tuple[str, ...],
) -> NativeTaskContractDelta:
    evidence = list(dict.fromkeys(event_evidence_message_ids))
    facts: list[dict[str, Any]] = []
    for field in SCALAR_FIELDS_V73:
        value = getattr(body, field)
        if value is not None:
            facts.append({
                "kind": FIELD_KIND_V73[field], "value": value,
                "evidence_message_ids": evidence,
            })
    for field in COLLECTION_FIELDS_V73:
        for item in getattr(body, field):
            payload = (
                {"value": item}
                if isinstance(item, str)
                else item.model_dump(mode="json", exclude_none=False)
            )
            if field == "execution_steps":
                payload["value"] = payload.pop("action")
            elif field in {"scopes", "requirements", "prerequisites", "risks"}:
                payload["value"] = payload.pop("fact")
            facts.append({
                "kind": FIELD_KIND_V73[field],
                **payload,
                "evidence_message_ids": evidence,
            })
    for item in body.classification_ambiguities:
        facts.append({
            "kind": "unresolved",
            "value": item.fact,
            "candidate_kinds": [
                FIELD_KIND_V73[field] for field in item.candidate_channels
            ],
            "clarification_question": item.clarification_question,
            "evidence_message_ids": evidence,
        })
    return NativeTaskContractDelta.model_validate({
        "delta_index": delta_index,
        "boundary": boundary,
        "facts": facts,
        "supersede_facts": [],
        "remove_facts": [
            {
                "operation": "remove",
                "target_fact_id": fact_id,
                "evidence_message_ids": evidence,
            }
            for fact_id in body.remove_fact_ids
        ],
    })


__all__ = ["project_native_contract"]
