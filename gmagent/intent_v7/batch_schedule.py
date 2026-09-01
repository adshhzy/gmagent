from __future__ import annotations

"""Coalesce typed contract updates inside one already-merged message batch."""

from collections import defaultdict
from typing import Any

from .boundary import native_contract_boundary, native_contract_work_ref


def schedule_native_contract_batch(items: list[Any]) -> dict[str, Any]:
    """Defer safe intermediate fact updates to the last same-work item.

    The decision uses only upstream typed speech/task signals. The final item
    receives all earlier messages as raw evidence when it is applied, so the
    contract LLM remains the sole natural-language semantic authority.
    """

    occurrences: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item_index, item in enumerate(items):
        if item.observation is None or not item.route.needs_provider:
            continue
        for delta_index, delta in enumerate(item.observation.task_deltas):
            occurrences[native_contract_work_ref(delta)].append(
                (item_index, delta_index)
            )

    deferred_total = 0
    affected_items = 0
    for positions in occurrences.values():
        for position_index, (item_index, delta_index) in enumerate(positions):
            if position_index == len(positions) - 1:
                continue
            item = items[item_index]
            delta = item.observation.task_deltas[delta_index]
            if not _safe_to_defer(
                item.observation,
                delta,
                has_prior_same_work=position_index > 0,
            ):
                continue
            later_positions = positions[position_index + 1:]
            if not any(_can_absorb(items[later_item], later_delta)
                       for later_item, later_delta in later_positions):
                continue
            indexes = set(
                int(value)
                for value in item.meta.get(
                    "native_contract_deferred_delta_indexes", []
                )
            )
            was_empty = not indexes
            indexes.add(delta_index)
            item.meta["native_contract_deferred_delta_indexes"] = sorted(indexes)
            item.meta["native_contract_batch_schedule"] = "coalesced_v7.1"
            deferred_total += 1
            affected_items += int(was_empty)
    return {
        "strategy": "typed_same_work_tail_coalescing_v7.1",
        "deferred_delta_count": deferred_total,
        "affected_item_count": affected_items,
    }


def _safe_to_defer(
    observation: Any,
    delta: Any,
    *,
    has_prior_same_work: bool,
) -> bool:
    if not delta.field_ops:
        return False
    if delta.link_type == "task":
        return False
    boundary = native_contract_boundary(delta)
    repeated_batch_create = (
        delta.event_type == "create" and has_prior_same_work
    )
    if boundary != "material_update" and not repeated_batch_create:
        return False
    if (
        delta.event_type not in {"create", "update"}
        or delta.formation_signal == "task_confirmed"
    ):
        return False
    evidence = {str(value) for value in delta.commitment_evidence}
    if evidence.difference({"none", "approval_only", "deadline_only"}):
        return False
    return all(
        str(getattr(act, "requested_service", "none"))
        in {"none", "work_change"}
        for act in observation.message_acts
    )


def _can_absorb(item: Any, delta_index: int) -> bool:
    if item.observation is None or not item.route.needs_provider:
        return False
    delta = item.observation.task_deltas[delta_index]
    return bool(
        delta.field_ops
        or delta.event_type == "create"
        or native_contract_boundary(delta) in {"confirm", "final_handoff"}
    )


__all__ = ["schedule_native_contract_batch"]
