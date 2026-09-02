from __future__ import annotations

"""Deterministically materialize V7.2 facts already emitted by the observer."""

from typing import Any

from ..domain_contracts import SemanticObservation
from .boundary import (
    native_contract_boundary,
    native_contract_boundary_key,
    native_contract_work_ref,
)
from .context import resolve_native_contract_state
from .enrichment import NativeContractEnrichmentResultV7
from .legacy_view import attach_native_contract_and_legacy_view
from .reducer import reduce_native_contract


def materialize_embedded_native_contracts(
    *,
    message: Any,
    observation: SemanticObservation,
    meta: dict[str, Any],
    native_states: dict[str, dict[str, Any]],
    native_aliases: dict[str, str],
) -> NativeContractEnrichmentResultV7:
    contracts = list(observation.native_task_contracts)
    if len(contracts) != len(observation.task_deltas):
        raise ValueError(
            "v72_native_contract_delta_coverage_mismatch:"
            f"{len(contracts)}!={len(observation.task_deltas)}"
        )
    before_states = {}
    after_states = {}
    source_refs = {}
    boundary_keys = []
    for index, (delta, contract) in enumerate(zip(
        observation.task_deltas, contracts, strict=True,
    )):
        if contract.delta_index != index:
            raise ValueError(f"v72_native_contract_index_mismatch:{index}")
        boundary = native_contract_boundary(delta)
        if contract.boundary != boundary:
            raise ValueError(f"v72_native_contract_boundary_mismatch:{index}")
        work_ref = native_contract_work_ref(delta)
        source_refs[index] = work_ref
        before = resolve_native_contract_state(
            work_ref, native_states, native_aliases,
        )
        before_states[index] = before
        after_states[index] = reduce_native_contract(
            before, contract, work_ref=work_ref,
        )
        boundary_keys.append(native_contract_boundary_key(
            work_ref, boundary, str(getattr(message, "id", "")),
        ))
    enriched = attach_native_contract_and_legacy_view(
        observation,
        contracts=contracts,
        before_states=before_states,
        after_states=after_states,
    )
    meta.update({
        "task_contract_runtime_release": "7.2",
        "task_contract_ontology_version": "7",
        "task_contract_state_authority": "llm_native_v7",
        "task_contract_compiler_applied": False,
        "native_semantic_observer_applied": True,
        "separate_task_contract_compiler_applied": False,
        "native_contract_embedded_delta_count": len(contracts),
        "semantic_postprocess_mutation_count": 0,
        "legacy_contract_projection_direction": "v7_to_legacy_read_only",
    })
    refs = tuple(source_refs[index] for index in range(len(source_refs)))
    return NativeContractEnrichmentResultV7(
        enriched,
        attempted_work_refs=refs,
        compiled_work_refs=refs,
        attempted_boundaries=tuple(boundary_keys),
        compiled_boundaries=tuple(boundary_keys),
        source_work_refs=source_refs,
        after_states=after_states,
    )


__all__ = ["materialize_embedded_native_contracts"]
