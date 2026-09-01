from __future__ import annotations

"""Bounded Task Contract enrichment with no action-decision authority."""

from dataclasses import dataclass
from typing import Any

from ..domain_contracts import SemanticObservation
from ..intent_v65.call_meta import merge_revision_meta
from ..intent_v65.task_contract_context import build_task_contract_payload
from ..intent_v65.task_contract_boundary import (
    contract_boundary,
    contract_boundary_key,
    contract_compilation_indexes,
    contract_compilation_work_ref,
)
from ..intent_v65.task_contract_reconciliation import apply_runtime_task_contract
from ..intent_v65.task_contract_runtime import compile_runtime_task_contract
from .task_contract_tracking import (
    remember_compiled_contract_effect,
    remember_contract_attempt,
)


@dataclass(frozen=True)
class ContractEnrichmentResult:
    observation: SemanticObservation
    attempted_work_refs: tuple[str, ...] = ()
    compiled_work_refs: tuple[str, ...] = ()
    attempted_boundaries: tuple[str, ...] = ()
    compiled_boundaries: tuple[str, ...] = ()


async def enrich_task_contract_at_boundary(
    *,
    message: Any,
    observation: SemanticObservation,
    meta: dict[str, Any],
    needs_provider: bool,
    recent_messages: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    attempted_boundaries: set[str],
    action_plan: Any,
    model: str,
) -> ContractEnrichmentResult:
    indexes = contract_compilation_indexes(
        observation,
        message_id=str(getattr(message, "id", "")),
        attempted_boundaries=attempted_boundaries,
    )
    effect_indexes = {
        index
        for proposal in (
            *action_plan.state_actions,
            *action_plan.execution_actions,
        )
        for index in proposal.source_delta_indexes
    }
    indexes = [index for index in indexes if index in effect_indexes]
    if not needs_provider or not indexes:
        meta["task_contract_compiler_applied"] = False
        meta["task_contract_compiler_skip_reason"] = "no_material_task_contract_boundary"
        return ContractEnrichmentResult(observation)

    work_refs = tuple(
        contract_compilation_work_ref(observation.task_deltas[index])
        for index in indexes
    )
    boundary_keys = tuple(
        contract_boundary_key(
            observation.task_deltas[index], str(getattr(message, "id", "")),
        )
        for index in indexes
    )
    boundaries = {
        index: contract_boundary(observation.task_deltas[index])
        for index in indexes
    }
    try:
        contract_context = build_task_contract_payload(
            message=message,
            observation=observation,
            delta_indexes=indexes,
            message_history=recent_messages,
            work_items=work_items,
            group_members=group_members,
            boundaries=boundaries,
        )
        runtime_compilation = await compile_runtime_task_contract(
            contract_context.payload,
            delta_indexes=indexes,
            evidence_ids=list(contract_context.evidence_ids),
            member_refs=list(contract_context.human_refs),
            execution_refs=list(contract_context.execution_refs),
            boundaries=boundaries,
            fact_ids=list(contract_context.fact_ids),
            model=model,
            force_mock=bool(meta.get("used_mock") or meta.get("usedMock")),
        )
        enriched = apply_runtime_task_contract(
            observation,
            runtime_compilation,
            contract_context.payload,
            indexes,
        )
        meta["task_contract_compilation"] = runtime_compilation.observed
        meta["task_contract_ontology_version"] = (
            runtime_compilation.ontology_version
        )
        meta["task_contract_compiler_applied"] = True
        meta["task_contract_evidence_count"] = len(contract_context.evidence_ids)
        merge_revision_meta(
            meta,
            runtime_compilation.meta,
            phase="task_contract_compiler",
        )
        return ContractEnrichmentResult(
            enriched,
            attempted_work_refs=work_refs,
            compiled_work_refs=work_refs,
            attempted_boundaries=boundary_keys,
            compiled_boundaries=boundary_keys,
        )
    except Exception as exc:
        # Completeness is fail-open and never reinterprets an action.
        meta["task_contract_compiler_applied"] = False
        meta["task_contract_compiler_error"] = f"{type(exc).__name__}: {exc}"
        return ContractEnrichmentResult(
            observation,
            attempted_work_refs=work_refs,
            attempted_boundaries=boundary_keys,
        )
__all__ = ["ContractEnrichmentResult", "enrich_task_contract_at_boundary",
           "remember_compiled_contract_effect", "remember_contract_attempt"]
