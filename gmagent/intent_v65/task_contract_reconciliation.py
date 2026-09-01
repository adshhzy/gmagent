from __future__ import annotations

"""Conservative V2 reconciliation over already structured contract values."""

from typing import Any

from ..domain_contracts import SemanticObservation
from .task_contract_projection import apply_compiled_contracts


def apply_runtime_task_contract(
    observation: SemanticObservation,
    runtime_compilation: Any,
    payload: dict[str, Any],
    indexes: list[int],
) -> SemanticObservation:
    retire = (
        reclassified_contract_values(
            payload, observation, indexes, runtime_compilation.projected,
        )
        if runtime_compilation.reconciles_legacy_contract_collections
        else None
    )
    return apply_compiled_contracts(
        observation,
        runtime_compilation.projected,
        retire_contract_values=retire,
        operation_reason=(
            "task_contract_compiler_v614"
            if runtime_compilation.ontology_version == "2"
            else "task_contract_compiler_v613"
        ),
    )


def reclassified_contract_values(
    payload: dict[str, Any],
    observation: SemanticObservation,
    indexes: list[int],
    compilation: Any,
) -> dict[int, dict[str, list[str]]]:
    current = {
        str(item.get("work_ref") or ""): item.get("values") or {}
        for item in payload.get("current_contracts") or []
    }
    compiled = {item.delta_index: item for item in compilation.contracts}
    result: dict[int, dict[str, list[str]]] = {}
    for index in indexes:
        delta = observation.task_deltas[index]
        work_ref = f"{delta.link_type}:{delta.link_id}" if delta.link_id else ""
        values = current.get(work_ref) or {}
        contract = compiled.get(index)
        if contract is None:
            continue
        canonical = contract.canonical
        projected = {
            "constraints": {item.value for item in canonical.constraints},
            "dependencies": {item.value for item in canonical.dependencies},
            "risks": {item.value for item in canonical.risks},
            "acceptance_criteria": {
                item.value for item in canonical.acceptance_criteria
            },
        }
        result[index] = {
            field: [
                str(value)
                for value in values.get(field) or []
                if any(
                    str(value) in target_values
                    for target_field, target_values in projected.items()
                    if target_field != field
                )
            ]
            for field in projected
        }
    return result


__all__ = ["apply_runtime_task_contract", "reclassified_contract_values"]
