from __future__ import annotations

"""Typed consistency for a newly reported, still-unowned blocker."""

from typing import Any

from ..lifecycle_contract import selected_version


def validate_uncovered_blocker_state(decision: Any, observation: Any) -> None:
    if selected_version() == "i14":
        # A block event does not establish the absence of human coordination.
        return
    readiness = {
        item.source_delta_index: item for item in decision.work_readiness
    }
    for index, delta in enumerate(observation.task_deltas):
        if (
            delta.event_type != "block"
            or delta.execution_commitment in {
                "proposer_commitment", "agent_handoff",
                "approver_confirmation",
            }
        ):
            continue
        item = readiness.get(index)
        if item is None or item.collaboration_state != "actionable":
            raise ValueError(
                "action_uncovered_block_requires_actionable_collaboration"
            )


__all__ = ["validate_uncovered_blocker_state"]
