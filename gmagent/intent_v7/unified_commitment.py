from __future__ import annotations

"""Single-choice V7.3 lifecycle commitment emitted by the provider."""

from typing import Literal, TypeAlias


LifecycleCommitmentV73: TypeAlias = Literal[
    "material_update_only",
    "task_approval_only",
    "deadline_update_only",
    "task_approval_with_deadline",
    "explicit_start_request",
    "explicit_continue_request",
    "explicit_no_wait_request",
    "explicit_agent_handoff",
    "human_execution_commitment",
    "actual_reschedule_request",
    "cancellation",
]


_PROJECTION = {
    "material_update_only": ("task_proposed", "request_only", ("none",)),
    "task_approval_only": (
        "task_confirmed", "approver_confirmation", ("approval_only",),
    ),
    "deadline_update_only": (
        "task_proposed", "request_only", ("deadline_only",),
    ),
    "task_approval_with_deadline": (
        "task_confirmed", "approver_confirmation",
        ("approval_only", "deadline_only"),
    ),
    "explicit_start_request": (
        "task_confirmed", "request_only", ("explicit_start_request",),
    ),
    "explicit_continue_request": (
        "task_confirmed", "request_only", ("explicit_continue_request",),
    ),
    "explicit_no_wait_request": (
        "task_confirmed", "request_only", ("explicit_no_wait_request",),
    ),
    "explicit_agent_handoff": (
        "task_confirmed", "agent_handoff", ("explicit_agent_handoff",),
    ),
    "human_execution_commitment": (
        "task_confirmed", "proposer_commitment", ("explicit_start_request",),
    ),
    "actual_reschedule_request": (
        "task_confirmed", "request_only", ("actual_reschedule_request",),
    ),
    "cancellation": ("task_rejected", "cancellation", ("none",)),
}


def project_lifecycle_commitment(value: LifecycleCommitmentV73) -> dict:
    formation, commitment, evidence = _PROJECTION[value]
    return {
        "formation_signal": formation,
        "execution_commitment": commitment,
        "commitment_evidence": list(evidence),
    }


__all__ = ["LifecycleCommitmentV73", "project_lifecycle_commitment"]
