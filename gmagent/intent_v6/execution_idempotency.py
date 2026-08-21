from __future__ import annotations

"""Reject repeated Agent effects over the same stable work lineage."""

from .action_idempotency import source_work_refs


def validate_execution_idempotency(
    decision, observation, recent: list[dict], work_items: list[dict],
) -> None:
    prior_agent_work = {
        ref
        for item in recent
        if item.get("external_action") == "dispatch_agent"
        or bool(item.get("agent_task_ids"))
        for ref in item.get("source_work_refs") or []
    }
    for execution in decision.proposals.execution:
        if execution.action not in {
            "dispatch_agent", "decompose_task", "dispatch_execution_graph",
        }:
            continue
        current = source_work_refs(
            observation, execution.source_delta_indexes, work_items,
        )
        if current.intersection(prior_agent_work):
            raise ValueError("duplicate Agent execution for the same work")


__all__ = ["validate_execution_idempotency"]
