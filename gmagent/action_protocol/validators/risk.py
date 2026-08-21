from __future__ import annotations

from ...domain_contracts import ExecutionProposal
from ..contracts import Violation


def validate_risk(proposal: ExecutionProposal) -> tuple[Violation, ...]:
    if proposal.effect_level not in {"privileged", "destructive"}:
        return ()
    if proposal.action == "request_approval":
        return ()
    return (Violation(
        code="HIGH_RISK_ACTION_REQUIRES_APPROVAL_PROPOSAL",
        path="effect_level",
        message="高权限或破坏性副作用不能直接执行，必须先提出审批动作。",
        details={"effect_level": proposal.effect_level},
    ),)


__all__ = ["validate_risk"]
