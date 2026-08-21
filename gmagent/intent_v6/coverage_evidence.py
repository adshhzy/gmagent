from __future__ import annotations

"""Validate a model-authored human-coverage claim against typed evidence."""


def has_coverage_evidence(
    assessment, observation, payload: dict, *, allow_stalled_coverage: bool,
) -> bool:
    current_id = observation.message_id
    evidence = set(assessment.basis_evidence_message_ids)
    has_current_block = any(
        delta.event_type == "block" for delta in observation.task_deltas
    )
    if (
        has_current_block and allow_stalled_coverage
        and any(message_id != current_id for message_id in evidence)
    ):
        return True
    if not has_current_block and any(
        message_id != current_id for message_id in evidence
    ):
        return True
    if has_current_block and any(
        delta.event_type == "block"
        and delta.execution_commitment == "proposer_commitment"
        for delta in observation.task_deltas
    ):
        return True
    if not has_current_block and any(
        delta.execution_commitment == "proposer_commitment"
        or delta.event_type in {"unblock", "complete"}
        for delta in observation.task_deltas
    ):
        return True
    if has_current_block:
        return False
    linked = (
        (payload.get("collaboration_context") or {}).get("linked_work_facts")
        or []
    )
    return any(item.get("execution_owner") for item in linked)


__all__ = ["has_coverage_evidence"]
