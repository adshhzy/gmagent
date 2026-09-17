from __future__ import annotations
"""Cross-field consistency for explicit starts without execution coverage."""
from typing import Any
from ..domain_contracts.commitment_evidence import has_start_request
from .active_execution_facts import (
    has_active_agent_execution, has_recent_effect_on_delta,
)
from .action_execution_coverage import has_structured_human_executor
from .action_rejection_facts import has_rejection_code
from ..lifecycle_contract import selected_version

def validate_ready_start_coverage(
    decision: Any, observation: Any, payload: dict[str, Any],
) -> None:
    if selected_version() == "i14":
        # An assignment/start hint is not proof that all user conditions are met.
        # Choosing whether to act belongs to the Arbiter, not a retry mandate.
        return
    executed = {
        index
        for proposal in decision.proposals.execution
        for index in proposal.source_delta_indexes
    }
    interaction = decision.proposals.interaction
    interaction_indexes = set(
        interaction.source_delta_indexes if interaction is not None else ()
    )
    ready = {
        item.source_delta_index
        for item in decision.work_readiness
        if item.status == "ready"
    }
    for index, delta in enumerate(observation.task_deltas):
        if (
            index not in ready or index in executed
            or not has_start_request(delta)
        ):
            continue
        if delta.execution_commitment == "proposer_commitment":
            continue
        if has_structured_human_executor(index, observation, payload):
            continue
        if has_active_agent_execution(index, observation, payload):
            continue
        if "group_directory" in payload and not any(
            item.get("actor_type") == "agent"
            for item in payload.get("group_directory") or []
        ):
            continue
        if has_recent_effect_on_delta(delta, payload):
            continue
        if interaction is not None and (
            not interaction_indexes or index in interaction_indexes
        ):
            if _is_graph_approval_recovery(interaction, payload):
                continue
            facts = payload.get("trusted_action_facts") or {}
            directory = payload.get("group_directory") or []
            if facts.get("actor_has_decision_authority") and any(
                item.get("actor_type") == "agent" for item in directory
            ):
                raise ValueError(
                    "action_ready_authorized_start_requires_execution"
                )
            continue
        raise ValueError(
            "action_ready_explicit_start_without_owner_requires_effect"
        )


def _is_graph_approval_recovery(
    interaction: Any, payload: dict[str, Any],
) -> bool:
    if interaction.action not in {
        "propose_execution_plan", "request_authorization",
    }:
        return False
    return has_rejection_code(
        payload, "GRAPH_DISPATCH_REQUIRES_APPROVAL",
    )

__all__ = ["validate_ready_start_coverage"]
