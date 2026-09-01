from __future__ import annotations

"""Typed wake-up boundaries for V7 contract observation."""

from typing import Any


_FINAL_HANDOFF_EVIDENCE = {
    "explicit_agent_handoff", "explicit_start_request",
    "explicit_continue_request", "explicit_no_wait_request",
}


def native_contract_boundary(delta: Any) -> str:
    if (
        delta.formation_signal == "task_confirmed"
        and set(delta.commitment_evidence).intersection(_FINAL_HANDOFF_EVIDENCE)
    ):
        return "final_handoff"
    if delta.formation_signal == "task_confirmed":
        return "confirm"
    if delta.event_type == "create":
        return "create"
    return "material_update"


def native_contract_work_ref(delta: Any) -> str:
    if delta.link_id:
        return f"{delta.link_type}:{delta.link_id}"
    if delta.intent_key:
        return f"intent:{delta.intent_key}"
    return f"anonymous:{delta.task_kind}"


def native_contract_boundary_key(
    work_ref: str,
    boundary: str,
    message_id: str,
) -> str:
    return f"v7:{work_ref}:{boundary}:{message_id}"


__all__ = [
    "native_contract_boundary", "native_contract_boundary_key",
    "native_contract_work_ref",
]
