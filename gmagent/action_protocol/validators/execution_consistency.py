from __future__ import annotations

from ...domain_contracts import (
    ExecutionProposal,
    UnifiedMessageObservation,
)
from ..contracts import Violation
from ...domain_contracts.approval_interaction import (
    APPROVAL_INTERACTION_ACTIONS, has_visible_approval_interaction,
)
from ...lifecycle_contract import selected_version


def validate_execution_consistency(
    proposal: ExecutionProposal,
    decision: UnifiedMessageObservation,
) -> tuple[Violation, ...]:
    if (
        proposal.action == "request_approval"
        and (
            decision.proposals.interaction is None
            or decision.proposals.interaction.action
            not in APPROVAL_INTERACTION_ACTIONS
            or (selected_version() == "i14" and not has_visible_approval_interaction(
                decision.proposals.interaction, proposal.source_delta_indexes,
            ))
        )
    ):
        return (Violation(
            code="APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION",
            path="proposals.interaction.action",
            message="审批请求必须配套一个可见的询问、协调或风险提醒。",
        ),)
    return ()


__all__ = ["validate_execution_consistency"]
