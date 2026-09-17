"""Stable execution-boundary facts, independent of changing task requirements.

This does not decide that a notice was sent, is repetitive, or is necessary.
The model interprets the retrieved, unmodified interaction history.
"""
from .facts_v13 import receipt as base_receipt


def receipt(envelope, facts):
    result = base_receipt(envelope, facts)
    mode = result["source_update_mode"]
    # Both modes lack executor acknowledgement; a new pending revision is
    # not evidence of a different executor or a new update capability.
    acceptance = (
        "refreshable_after_validated_commit"
        if mode == "snapshot_refresh_after_validated_commit"
        else "executor_update_not_acknowledged"
    )
    result["update_boundary"] = {
        "agent_task_id": result["agent_task_id"],
        "execution_id": result.get("execution_id"),
        "execution_phase": result["execution_phase"],
        "update_acceptance_evidence": acceptance,
    }
    return result


__all__ = ["receipt"]
