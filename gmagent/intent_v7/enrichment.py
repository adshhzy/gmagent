from __future__ import annotations

"""V7 contract orchestration before action arbitration."""

from dataclasses import dataclass, field
from typing import Any

from ..domain_contracts import SemanticObservation
from ..llm_call_meta import merge_llm_phase_meta
from .boundary import (
    native_contract_boundary,
    native_contract_boundary_key,
    native_contract_work_ref,
)
from .compiler import compile_native_task_contracts_v7
from .context import build_native_contract_context_v7
from .legacy_view import (
    attach_native_contract_and_legacy_view,
    strip_legacy_task_facts,
)
from .reducer import NativeTaskContractState, reduce_native_contract
from .trigger import select_native_contract_updates, trigger_skip_reason


@dataclass(frozen=True)
class NativeContractEnrichmentResultV7:
    observation: SemanticObservation
    attempted_work_refs: tuple[str, ...] = ()
    compiled_work_refs: tuple[str, ...] = ()
    attempted_boundaries: tuple[str, ...] = ()
    compiled_boundaries: tuple[str, ...] = ()
    source_work_refs: dict[int, str] = field(default_factory=dict)
    after_states: dict[int, NativeTaskContractState] = field(default_factory=dict)


async def enrich_native_task_contract_v7(
    *,
    message: Any,
    observation: SemanticObservation,
    meta: dict[str, Any],
    needs_provider: bool,
    recent_messages: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    attempted_boundaries: set[str],
    native_states: dict[str, dict[str, Any]],
    native_aliases: dict[str, str],
    model: str,
    deferred_delta_indexes: set[int] | None = None,
) -> NativeContractEnrichmentResultV7:
    selection = select_native_contract_updates(
        observation,
        message_id=str(getattr(message, "id", "")),
        attempted_boundaries=attempted_boundaries,
        native_states=native_states,
        native_aliases=native_aliases,
        deferred_indexes=deferred_delta_indexes,
    )
    indexes = list(selection.compile_indexes)
    meta["native_contract_trigger"] = selection.to_meta()
    meta["native_contract_trigger_policy"] = "typed_material_change_v7.1"
    meta["task_contract_runtime_release"] = "7.1"
    skipped_indexes = [
        index for index in range(len(observation.task_deltas))
        if index not in selection.compile_indexes
    ]
    authoritative_observation = strip_legacy_task_facts(
        observation, skipped_indexes,
    )
    if not needs_provider or not indexes:
        meta["task_contract_compiler_applied"] = False
        meta["task_contract_compiler_skip_reason"] = trigger_skip_reason(
            selection,
        )
        meta["task_contract_compiler_deferred_delta_count"] = len(
            selection.deferred_indexes
        )
        return NativeContractEnrichmentResultV7(authoritative_observation)

    boundaries = {
        index: native_contract_boundary(observation.task_deltas[index])
        for index in indexes
    }
    source_work_refs = {
        index: native_contract_work_ref(observation.task_deltas[index])
        for index in indexes
    }
    boundary_keys = tuple(
        native_contract_boundary_key(
            source_work_refs[index], boundaries[index],
            str(getattr(message, "id", "")),
        )
        for index in indexes
    )
    work_refs = tuple(source_work_refs[index] for index in indexes)
    try:
        context = build_native_contract_context_v7(
            message=message,
            observation=authoritative_observation,
            delta_indexes=indexes,
            boundaries=boundaries,
            message_history=recent_messages,
            work_items=work_items,
            group_members=group_members,
            native_states=native_states,
            native_aliases=native_aliases,
        )
        compilation, compiler_meta = await compile_native_task_contracts_v7(
            context.payload,
            delta_indexes=indexes,
            boundaries=boundaries,
            evidence_ids=list(context.evidence_ids),
            fact_ids=list(context.fact_ids),
            fact_kinds=context.fact_kinds,
            member_refs=list(context.member_refs),
            model=model,
            force_mock=bool(meta.get("used_mock") or meta.get("usedMock")),
        )
        before_states = context.current_states
        after_states = {
            contract.delta_index: reduce_native_contract(
                before_states.get(contract.delta_index),
                contract,
                work_ref=source_work_refs[contract.delta_index],
            )
            for contract in compilation.contracts
        }
        enriched = attach_native_contract_and_legacy_view(
            authoritative_observation,
            contracts=list(compilation.contracts),
            before_states=before_states,
            after_states=after_states,
        )
        meta.update({
            "task_contract_compilation": compilation.model_dump(mode="json"),
            "task_contract_ontology_version": "7",
            "task_contract_state_authority": "llm_native_v7",
            "task_contract_compiler_applied": True,
            "task_contract_evidence_count": len(context.evidence_ids),
            "semantic_postprocess_mutation_count": 0,
            "legacy_contract_projection_direction": "v7_to_legacy_read_only",
        })
        merge_llm_phase_meta(
            meta, compiler_meta, phase="task_contract_compiler",
        )
        return NativeContractEnrichmentResultV7(
            enriched,
            attempted_work_refs=work_refs,
            compiled_work_refs=work_refs,
            attempted_boundaries=boundary_keys,
            compiled_boundaries=boundary_keys,
            source_work_refs=source_work_refs,
            after_states=after_states,
        )
    except Exception as exc:
        # V7 fails closed for semantic facts. A provider failure cannot restore
        # legacy Observer classifications as hidden authority.
        meta.update({
            "task_contract_compiler_applied": False,
            "task_contract_ontology_version": "7",
            "task_contract_state_authority": "llm_native_v7",
            "task_contract_compiler_error": f"{type(exc).__name__}: {exc}",
            "semantic_postprocess_mutation_count": 0,
            "legacy_contract_fallback_used": False,
        })
        return NativeContractEnrichmentResultV7(
            strip_legacy_task_facts(authoritative_observation, indexes),
            attempted_work_refs=work_refs,
            attempted_boundaries=boundary_keys,
            source_work_refs=source_work_refs,
        )


def persist_native_contract_effect_v7(
    store: Any,
    result: NativeContractEnrichmentResultV7,
    merge_actions: list[dict[str, Any]],
) -> dict[str, Any]:
    stored: list[str] = []
    aliases: dict[str, str] = {}
    for delta_index, state in result.after_states.items():
        action = _merge_action(merge_actions, delta_index)
        if action is None:
            continue
        source_ref = result.source_work_refs[delta_index]
        target_ref = _target_work_ref(action, source_ref)
        if target_ref is None:
            continue
        persisted = state.model_copy(deep=True)
        persisted.work_ref = target_ref
        store.native_task_contracts[target_ref] = persisted.model_dump(mode="json")
        if source_ref != target_ref:
            store.native_task_contract_aliases[source_ref] = target_ref
            aliases[source_ref] = target_ref
        stored.append(target_ref)
    commit = {
        "authority": "llm_native_v7",
        "stored_work_refs": list(dict.fromkeys(stored)),
        "aliases": aliases,
        "semantic_postprocess_mutation_count": 0,
    }
    return commit


def _merge_action(
    values: list[dict[str, Any]],
    delta_index: int,
) -> dict[str, Any] | None:
    for item in values:
        explicit = item.get("event_index", item.get("source_delta_index"))
        if explicit is not None and int(explicit) == delta_index:
            return item
    if 0 <= delta_index < len(values):
        return values[delta_index]
    return None


def _target_work_ref(
    action: dict[str, Any],
    source_ref: str,
) -> str | None:
    task_id = str(
        action.get("task_id") or action.get("target_task_id") or ""
    ).strip()
    if task_id:
        return f"task:{task_id}"
    candidate_id = str(
        action.get("candidate_id") or action.get("target_candidate_id") or ""
    ).strip()
    if candidate_id:
        return f"candidate:{candidate_id}"
    return source_ref if source_ref.startswith(("task:", "candidate:")) else None


__all__ = [
    "NativeContractEnrichmentResultV7", "enrich_native_task_contract_v7",
    "persist_native_contract_effect_v7",
]
