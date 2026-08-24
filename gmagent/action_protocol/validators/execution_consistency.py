from __future__ import annotations

from ...domain_contracts import (
    ExecutionProposal,
    UnifiedMessageObservation,
)
from ..contracts import Violation


def validate_execution_consistency(
    proposal: ExecutionProposal,
    decision: UnifiedMessageObservation,
) -> tuple[Violation, ...]:
    if (
        proposal.action == "request_approval"
        and (
            decision.proposals.interaction is None
            or decision.proposals.interaction.action
            not in {
                "ask_clarification", "request_authorization",
                "notify_coordination", "risk_reminder",
            }
        )
    ):
        return (Violation(
            code="APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION",
            path="proposals.interaction.action",
            message="审批请求必须配套一个可见的询问、协调或风险提醒。",
        ),)
    return ()


__all__ = ["validate_execution_consistency"]
