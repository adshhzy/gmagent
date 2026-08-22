from __future__ import annotations

"""Require a typed proceed-now directive for durable Agent execution."""


from .execution_obligation import (
    DURABLE_ACTIONS,
    proposal_matches_open_obligation,
)


def validate_execution_directive(
    decision, observation, action_payload: dict | None = None,
) -> None:
    for proposal in decision.proposals.execution:
        if proposal.action not in DURABLE_ACTIONS:
            continue
        deltas = [
            observation.task_deltas[index]
            for index in proposal.source_delta_indexes
        ]
        current_directive = bool(deltas) and all(
            delta.execution_directive == "proceed_now" for delta in deltas
        )
        carried_request = proposal_matches_open_obligation(
            proposal, observation, action_payload or {},
        )
        if not current_directive and not carried_request:
            raise ValueError(
                "durable Agent execution requires current or carried request"
            )


__all__ = ["validate_execution_directive"]
