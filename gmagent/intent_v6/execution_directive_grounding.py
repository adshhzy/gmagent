from __future__ import annotations

"""Require a typed proceed-now directive for durable Agent execution."""


def validate_execution_directive(decision, observation) -> None:
    durable_actions = {
        "dispatch_agent", "decompose_task", "dispatch_execution_graph",
    }
    for proposal in decision.proposals.execution:
        if proposal.action not in durable_actions:
            continue
        deltas = [
            observation.task_deltas[index]
            for index in proposal.source_delta_indexes
        ]
        if not deltas or any(
            delta.execution_directive != "proceed_now" for delta in deltas
        ):
            raise ValueError(
                "durable Agent execution requires proceed_now directive"
            )


__all__ = ["validate_execution_directive"]
