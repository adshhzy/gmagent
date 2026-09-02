from __future__ import annotations

"""Runtime enum scoping for V7.2 native contract schemas."""

from typing import Any


def scope_fact_evidence(definitions: dict[str, Any], ids: set[str]) -> None:
    allowed = sorted(ids) or ["__no_evidence__"]
    for value in definitions.values():
        properties = value.get("properties") if isinstance(value, dict) else None
        if isinstance(properties, dict) and "evidence_message_ids" in properties:
            properties["evidence_message_ids"]["items"] = {
                "type": "string", "enum": allowed,
            }


def scope_directory_values(
    definitions: dict[str, Any], refs: set[str],
) -> None:
    allowed = sorted(refs) or ["__no_directory_ref__"]
    for name in (
        "AccountableOwnerFact", "ExecutionOwnerFact", "ParticipantFact",
        "ReviewerFact", "ApproverFact", "DeliveryRecipientFact",
    ):
        if name in definitions:
            definitions[name]["properties"]["value"]["enum"] = allowed
    scalar = definitions.get("UnifiedNativeContractBodyV72") or {}
    for key in ("accountable_owner", "execution_owner"):
        value = (scalar.get("properties") or {}).get(key) or {}
        for option in value.get("anyOf") or []:
            if option.get("type") == "string":
                option["enum"] = allowed


__all__ = ["scope_directory_values", "scope_fact_evidence"]
