from __future__ import annotations

"""Typed V7 compiler wake-up policy with no natural-language heuristics."""

from dataclasses import dataclass
from typing import Any

from ..domain_contracts import SemanticObservation
from .boundary import (
    native_contract_boundary,
    native_contract_boundary_key,
    native_contract_work_ref,
)
from .context import resolve_native_contract_state


@dataclass(frozen=True)
class NativeContractTriggerSelection:
    compile_indexes: tuple[int, ...] = ()
    deferred_indexes: tuple[int, ...] = ()
    control_only_indexes: tuple[int, ...] = ()
    replayed_indexes: tuple[int, ...] = ()

    def to_meta(self) -> dict[str, Any]:
        return {
            "compile_indexes": list(self.compile_indexes),
            "deferred_indexes": list(self.deferred_indexes),
            "control_only_indexes": list(self.control_only_indexes),
            "replayed_indexes": list(self.replayed_indexes),
        }


def select_native_contract_updates(
    observation: SemanticObservation,
    *,
    message_id: str,
    attempted_boundaries: set[str],
    native_states: dict[str, dict[str, Any]],
    native_aliases: dict[str, str],
    deferred_indexes: set[int] | None = None,
) -> NativeContractTriggerSelection:
    """Select facts that require LLM interpretation from typed deltas only."""

    deferred = deferred_indexes or set()
    selected: list[int] = []
    skipped_deferred: list[int] = []
    skipped_control: list[int] = []
    skipped_replayed: list[int] = []
    for index, delta in enumerate(observation.task_deltas):
        work_ref = native_contract_work_ref(delta)
        boundary = native_contract_boundary(delta)
        key = native_contract_boundary_key(work_ref, boundary, message_id)
        if key in attempted_boundaries:
            skipped_replayed.append(index)
            continue
        if index in deferred:
            skipped_deferred.append(index)
            continue
        if delta.field_ops or delta.event_type == "create":
            selected.append(index)
            continue
        # A migrated or externally restored work item may not have a V7 state
        # yet. Compile once at an action boundary so the Arbiter never receives
        # an empty native authority merely because the task predates V7.
        current = resolve_native_contract_state(
            work_ref, native_states, native_aliases,
        )
        if current is None and boundary in {"confirm", "final_handoff"}:
            selected.append(index)
            continue
        skipped_control.append(index)
    return NativeContractTriggerSelection(
        compile_indexes=tuple(selected),
        deferred_indexes=tuple(skipped_deferred),
        control_only_indexes=tuple(skipped_control),
        replayed_indexes=tuple(skipped_replayed),
    )


def trigger_skip_reason(selection: NativeContractTriggerSelection) -> str:
    if selection.deferred_indexes:
        return "coalesced_into_later_batch_update"
    if selection.control_only_indexes:
        return "control_signal_without_contract_fact_change"
    if selection.replayed_indexes:
        return "native_v7_boundary_already_attempted"
    return "no_native_v7_task_contract_delta"


__all__ = [
    "NativeContractTriggerSelection", "select_native_contract_updates",
    "trigger_skip_reason",
]
