from __future__ import annotations

from ...domain_contracts import ExecutionProposal, ObservedTaskDelta
from ..contracts import Violation


def validate_user_graphs(
    proposal: ExecutionProposal,
    deltas: list[ObservedTaskDelta],
) -> tuple[Violation, ...]:
    if proposal.action not in {"decompose_task", "dispatch_execution_graph"}:
        return ()
    # UserExecutionPlan's Pydantic contract already proves unique nodes,
    # existing dependencies and acyclicity.  This validator only enforces that
    # a direct graph-dispatch proposal actually carries such a graph.
    if proposal.action == "dispatch_execution_graph" and not any(
        deltas[index].user_execution_plan is not None
        for index in proposal.source_delta_indexes
        if 0 <= index < len(deltas)
    ):
        return (Violation(
            code="EXECUTION_GRAPH_REQUIRED",
            path="source_delta_indexes",
            message="直接执行图提案必须引用经过结构校验的用户执行计划。",
        ),)
    return ()


__all__ = ["validate_user_graphs"]
