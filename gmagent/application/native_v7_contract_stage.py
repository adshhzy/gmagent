from __future__ import annotations

"""Small application boundary for the V7 pre-action and post-effect stages."""

import copy
from typing import Any

from ..intent_v7.enrichment import (
    NativeContractEnrichmentResultV7,
    enrich_native_task_contract_v7,
    persist_native_contract_effect_v7,
)
from .task_contract_tracking import remember_contract_attempt


async def prepare_native_contract_v7(
    *,
    store: Any,
    message: Any,
    observation: Any,
    meta: dict[str, Any],
    needs_provider: bool,
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    model: str,
) -> NativeContractEnrichmentResultV7:
    result = await enrich_native_task_contract_v7(
        message=message,
        observation=observation,
        meta=meta,
        needs_provider=needs_provider,
        recent_messages=store.get_recent_messages(500),
        work_items=work_items,
        group_members=group_members,
        attempted_boundaries=store.attempted_task_contract_boundaries,
        native_states=store.native_task_contracts,
        native_aliases=store.native_task_contract_aliases,
        model=model,
        deferred_delta_indexes={
            int(value)
            for value in meta.get(
                "native_contract_deferred_delta_indexes", []
            )
        },
    )
    remember_contract_attempt(store, result)
    return result


def commit_native_contract_v7(
    *,
    store: Any,
    result: NativeContractEnrichmentResultV7,
    merge_result: dict[str, Any],
    meta: dict[str, Any],
) -> dict[str, Any]:
    commit = persist_native_contract_effect_v7(
        store, result, merge_result.get("merge_actions") or [],
    )
    meta["native_task_contract_commit"] = commit
    merge_result["nativeTaskContractCommit"] = commit
    merge_result["native_task_contract_commit"] = commit
    persisted_call = merge_result.get("llm_call") or merge_result.get("llmCall")
    if isinstance(persisted_call, dict):
        persisted_call["native_task_contract_commit"] = copy.deepcopy(commit)
    return commit


def project_work_item_with_native_contract(
    store: Any,
    work_type: str,
    item: dict[str, Any],
) -> dict[str, Any]:
    projected = {"type": work_type, **copy.deepcopy(item)}
    work_ref = f"{work_type}:{item.get('id')}"
    seen: set[str] = set()
    while work_ref in store.native_task_contract_aliases and work_ref not in seen:
        seen.add(work_ref)
        work_ref = store.native_task_contract_aliases[work_ref]
    state = store.native_task_contracts.get(work_ref)
    if isinstance(state, dict):
        projected["native_contract"] = {
            "schema_version": state.get("schema_version"),
            "revision": state.get("revision"),
            "facts": [
                {"fact_id": fact.get("id"), **copy.deepcopy(fact.get("fact") or {})}
                for fact in state.get("facts") or []
                if isinstance(fact, dict) and fact.get("active")
            ],
        }
    return projected


__all__ = [
    "commit_native_contract_v7", "prepare_native_contract_v7",
    "project_work_item_with_native_contract",
]
