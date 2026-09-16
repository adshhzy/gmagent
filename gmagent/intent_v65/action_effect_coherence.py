from __future__ import annotations

"""Reject simultaneous conversational and execution effects on one work."""

from ..domain_contracts import ActionProposalSet


def validate_effect_exclusivity(
    proposals: ActionProposalSet, *, acknowledgement_delta_indexes=frozenset(),
) -> None:
    interaction = proposals.interaction
    if interaction is None:
        return
    interaction_work = set(interaction.source_delta_indexes)
    for execution in proposals.execution:
        overlap_indexes = interaction_work.intersection(execution.source_delta_indexes)
        overlaps = bool(overlap_indexes)
        if interaction.action in {
            "suggest_agent_task", "propose_execution_plan",
        } and (
            not interaction_work or not execution.source_delta_indexes or overlaps
        ):
            raise ValueError(
                "an Agent suggestion or plan preview cannot execute the same work now"
            )
        if overlaps and execution.action in {
            "dispatch_agent", "decompose_task", "dispatch_execution_graph",
        }:
            if (
                interaction.action == "direct_answer"
                and interaction.purpose == "answer_request"
                and overlap_indexes.issubset(acknowledgement_delta_indexes)
            ):
                continue
            raise ValueError(
                "one work cannot be both outwardly discussed and executed now"
            )


__all__ = ["validate_effect_exclusivity"]
