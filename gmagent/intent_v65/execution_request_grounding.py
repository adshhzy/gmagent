from __future__ import annotations

"""Ground durable execution in typed user-expression evidence."""

from ..domain_contracts.commitment_evidence import has_start_request
from .execution_obligation import (
    DURABLE_ACTIONS,
    proposal_matches_open_obligation,
)


def validate_execution_request(
    decision, observation, action_payload: dict | None = None,
) -> None:
    for proposal in decision.proposals.execution:
        if proposal.action not in DURABLE_ACTIONS:
            continue
        deltas = [
            observation.task_deltas[index]
            for index in proposal.source_delta_indexes
        ]
        current_request = bool(deltas) and all(
            has_start_request(delta) for delta in deltas
        )
        carried_request = proposal_matches_open_obligation(
            proposal, observation, action_payload or {},
        )
        if not current_request and not carried_request:
            raise ValueError(
                "durable Agent execution requires typed current or carried request"
            )


__all__ = ["validate_execution_request"]
