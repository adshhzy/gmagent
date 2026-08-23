from __future__ import annotations

from ...domain_contracts import ExecutionProposal, ObservedTaskDelta
from ..contracts import Violation


def validate_user_graphs(
    proposal: ExecutionProposal,
    deltas: list[ObservedTaskDelta],
) -> tuple[Violation, ...]:
    source_has_user_graph = any(
        deltas[index].user_execution_plan is not None
        for index in proposal.source_delta_indexes
        if 0 <= index < len(deltas)
    )
    source_plan_modes = {
        deltas[index].user_execution_plan.mode
        for index in proposal.source_delta_indexes
        if 0 <= index < len(deltas)
        and deltas[index].user_execution_plan is not None
    }
    if proposal.action == "dispatch_agent" and source_has_user_graph:
        return (Violation(
            code="USER_GRAPH_REQUIRES_GRAPH_DISPATCH",
            path="source_delta_indexes",
            message="用户给出的执行图必须保留拓扑，不能降成单 Agent 派发。",
        ),)
    if proposal.action not in {"decompose_task", "dispatch_execution_graph"}:
        return ()
    if proposal.action == "decompose_task" and "user_defined" in source_plan_modes:
        return (Violation(
            code="USER_DEFINED_GRAPH_REQUIRES_GRAPH_DISPATCH",
            path="source_delta_indexes",
            message="用户已定义完整执行图，不能重新拆解其拓扑。",
        ),)
    if (
        proposal.action == "dispatch_execution_graph"
        and "user_guided" in source_plan_modes
    ):
        return (Violation(
            code="USER_GUIDED_PLAN_REQUIRES_DECOMPOSITION",
            path="source_delta_indexes",
            message="用户引导图仍需补齐分配，不能直接派发。",
        ),)
    # UserExecutionPlan's Pydantic contract already proves unique nodes,
    # existing dependencies and acyclicity.  This validator only enforces that
    # a direct graph-dispatch proposal actually carries such a graph.
    if proposal.action == "dispatch_execution_graph" and not source_has_user_graph:
        return (Violation(
            code="EXECUTION_GRAPH_REQUIRED",
            path="source_delta_indexes",
            message="直接执行图提案必须引用经过结构校验的用户执行计划。",
        ),)
    return ()


__all__ = ["validate_user_graphs"]
