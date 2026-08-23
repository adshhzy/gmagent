from __future__ import annotations

"""Validate the lossless envelope for explicit user Agent handoffs."""

from ..domain_contracts import UnifiedMessageObservationV6

def validate_handoff_consistency(
    observation: UnifiedMessageObservationV6,
) -> None:
    planned = [
        delta for delta in observation.task_deltas
        if delta.user_execution_plan is not None
    ]
    if any(
        delta.user_execution_plan.mode == "user_defined" and
        delta.execution_commitment != "agent_handoff"
        for delta in planned
    ):
        raise ValueError("user_execution_plan_requires_agent_handoff")
    handoffs = [
        delta for delta in observation.task_deltas
        if delta.execution_commitment == "agent_handoff"
    ]
    if len(handoffs) > 1:
        raise ValueError("multiple_agent_handoffs_require_atomic_user_plan")
    if not handoffs:
        return
    delta = handoffs[0]
    plan = delta.user_execution_plan
    if plan is None:
        raise ValueError("agent_handoff_requires_user_execution_plan")
    if plan.mode != "user_defined" or not plan.preserve_topology:
        raise ValueError("agent_handoff_requires_explicit_user_authority")

__all__ = ["validate_handoff_consistency"]
