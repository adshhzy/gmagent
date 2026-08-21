from __future__ import annotations

from ...domain_contracts import (
    ExecutionProposal,
    InteractionProposal,
    StateProposal,
)
from ..contracts import ValidationContext, Violation


def validate_evidence(
    proposal: InteractionProposal | StateProposal | ExecutionProposal,
    context: ValidationContext,
) -> tuple[Violation, ...]:
    if context.message_id in proposal.evidence_message_ids:
        return ()
    return (Violation(
        code="CURRENT_MESSAGE_EVIDENCE_REQUIRED",
        path="evidence_message_ids",
        message="动作提案必须引用当前消息。",
        details={"message_id": context.message_id},
    ),)


__all__ = ["validate_evidence"]
