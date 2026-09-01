from __future__ import annotations

"""Persist contract-attempt and compiled-boundary bookkeeping."""

from typing import Any


def remember_contract_attempt(store: Any, result: Any) -> None:
    store.attempted_task_contract_work_refs.update(result.attempted_work_refs)
    store.attempted_task_contract_boundaries.update(result.attempted_boundaries)


def remember_compiled_contract_effect(
    store: Any,
    result: Any,
    merge_actions: list[dict[str, Any]],
) -> None:
    if not result.compiled_work_refs or not merge_actions:
        return
    projected = set(result.compiled_work_refs)
    for item in merge_actions:
        mode = str(item.get("mode") or "")
        keys = (
            ("task_id", "target_task_id")
            if mode == "task"
            else ("candidate_id", "target_candidate_id")
        )
        for key in keys:
            if item.get(key):
                projected.add(f"{mode}:{item[key]}")
    store.compiled_task_contract_work_refs.update(projected)
    store.attempted_task_contract_work_refs.update(projected)
    store.compiled_task_contract_boundaries.update(result.compiled_boundaries)
    store.attempted_task_contract_boundaries.update(result.compiled_boundaries)


__all__ = ["remember_compiled_contract_effect", "remember_contract_attempt"]
