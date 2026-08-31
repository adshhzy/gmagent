from __future__ import annotations

"""Typed, low-frequency wake-up boundaries for task-contract compilation."""

from typing import Any

from ..domain_contracts import SemanticObservation


_COMPILATION_BOUNDARIES = {"create", "confirm", "final_handoff"}
_FINAL_HANDOFF_EVIDENCE = {
    "explicit_agent_handoff", "explicit_start_request",
    "explicit_continue_request", "explicit_no_wait_request",
}


def contract_compilation_indexes(
    observation: SemanticObservation,
    *,
    message_id: str,
    attempted_boundaries: set[str] | frozenset[str] | None = None,
) -> list[int]:
    attempted = attempted_boundaries or set()
    return [
        index
        for index, delta in enumerate(observation.task_deltas)
        if contract_boundary(delta) in _COMPILATION_BOUNDARIES
        and contract_boundary_key(delta, message_id) not in attempted
    ]


def contract_boundary(delta: Any) -> str:
    if (
        delta.formation_signal == "task_confirmed"
        and set(delta.commitment_evidence).intersection(
            _FINAL_HANDOFF_EVIDENCE
        )
    ):
        return "final_handoff"
    if delta.formation_signal == "task_confirmed":
        return "confirm"
    if delta.event_type == "create":
        return "create"
    return "material_update"


def contract_boundary_key(delta: Any, message_id: str) -> str:
    del message_id
    return ":".join((contract_compilation_work_ref(delta), contract_boundary(delta)))


def contract_compilation_work_ref(delta: Any) -> str:
    if delta.link_id:
        return f"{delta.link_type}:{delta.link_id}"
    if delta.intent_key:
        return f"intent:{delta.intent_key}"
    return f"anonymous:{delta.task_kind}"


__all__ = [
    "contract_boundary", "contract_boundary_key",
    "contract_compilation_indexes", "contract_compilation_work_ref",
]
