from __future__ import annotations
"""Cross-field consistency for explicit starts without execution coverage."""
from typing import Any
from ..domain_contracts.commitment_evidence import has_start_request
from .action_execution_coverage import has_structured_human_executor

def validate_ready_start_coverage(
    decision: Any, observation: Any, payload: dict[str, Any],
) -> None:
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
        if _recent_effect_on_work(delta, payload):
            continue
        if interaction is not None and (
            not interaction_indexes or index in interaction_indexes
        ):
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


def _recent_effect_on_work(delta: Any, payload: dict[str, Any]) -> bool:
    refs = {
        f"intent:{delta.intent_key}",
        f"{delta.link_type}:{delta.link_id}" if delta.link_id else "",
    } - {""}
    return any(
        refs.intersection(str(ref) for ref in item.get("source_work_refs") or [])
        for item in payload.get("recent_interventions") or []
    )


__all__ = ["validate_ready_start_coverage"]
