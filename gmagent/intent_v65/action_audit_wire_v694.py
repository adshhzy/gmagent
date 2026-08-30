from __future__ import annotations

"""V6.9.4 strict Action wire without free-form audit prose."""

from copy import deepcopy
from typing import Any


def audit_sparse_action_schema(domain_schema: dict[str, Any]) -> dict[str, Any]:
    schema = deepcopy(domain_schema)
    participation = schema["properties"]["participation"]["properties"]
    participation["basis_summary"] = {
        "type": "null",
        "description": "Always null; the domain audit summary is deterministic.",
    }
    return schema


def materialize_action_audit(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    participation = value.get("participation")
    if isinstance(participation, dict) and participation.get("basis_summary") is None:
        participation["basis_summary"] = ";".join(
            str(participation.get(key) or "none") for key in (
                "basis", "human_coverage", "participation_window",
                "action_novelty", "silence_risk", "interruption_cost",
            )
        )
    return value


__all__ = ["audit_sparse_action_schema", "materialize_action_audit"]
