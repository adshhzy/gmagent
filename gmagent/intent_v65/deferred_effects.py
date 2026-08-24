from __future__ import annotations

"""Project temporarily rejected typed effects into lifecycle obligations."""

from typing import Any

from ..domain_contracts.commitment_evidence import has_start_request
from .execution_obligation import DURABLE_ACTIONS


_TEMPORARY_BOUNDARY_CODES = {
    "DURABLE_EXECUTION_INSTRUCTION_NOT_ALLOWED",
    "EXECUTION_NOT_READY",
    "AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE",
}


def deferred_effect_actions(
    plan: Any, observation: Any, decision: Any | None = None,
) -> tuple[str, ...]:
    """Keep only authorized durable intents delayed by execution readiness."""

    proposals = {
        item.proposal_id: item
        for item in (decision or observation).proposals.execution
    }
    result: list[str] = []
    for verdict in plan.verdicts:
        proposal = proposals.get(verdict.proposal_id)
        if proposal is None or proposal.action not in DURABLE_ACTIONS:
            continue
        if verdict.verdict == "ACCEPT":
            continue
        codes = {item.code for item in verdict.violations}
        if not codes or not codes.issubset(_TEMPORARY_BOUNDARY_CODES):
            continue
        deltas = [
            observation.task_deltas[index]
            for index in proposal.source_delta_indexes
            if 0 <= index < len(observation.task_deltas)
        ]
        if not deltas or any(not has_start_request(delta) for delta in deltas):
            continue
        result.append(proposal.action)
    return tuple(dict.fromkeys(result))


__all__ = ["deferred_effect_actions"]
