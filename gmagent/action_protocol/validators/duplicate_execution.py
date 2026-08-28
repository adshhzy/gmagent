from __future__ import annotations

"""Reject a second durable dispatch for one exact active work lineage."""

from ...domain_contracts import ExecutionProposal
from ..contracts import ValidationContext, Violation


_DURABLE_EXECUTION_ACTIONS = {
    "dispatch_agent", "decompose_task", "dispatch_execution_graph",
}


def validate_duplicate_execution(
    proposal: ExecutionProposal,
    context: ValidationContext,
    resolved_work_ref: str | None,
    *,
    allow_replacement: bool = False,
) -> tuple[Violation, ...]:
    if (
        allow_replacement
        or proposal.action not in _DURABLE_EXECUTION_ACTIONS
        or not resolved_work_ref
        or resolved_work_ref not in context.active_execution_work_refs
    ):
        return ()
    return (Violation(
        code="DUPLICATE_ACTIVE_EXECUTION",
        path="source_delta_indexes",
        message="同一工作已有未完成的 Agent 执行信封，状态更新不得重复派发。",
        details={"work_ref": resolved_work_ref},
    ),)


__all__ = ["validate_duplicate_execution"]
