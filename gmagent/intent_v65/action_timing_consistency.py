from __future__ import annotations

"""Reject timing contradictions in one LLM-authored action decision.

The checks consume only typed readiness, purpose, ownership and directory
facts. They never inspect message text or manufacture a replacement action.
"""

from typing import Any

from .action_execution_coverage import has_structured_human_executor


_PURPOSES_BY_ACTION = {
    "direct_answer": {"answer_request"},
    "ask_clarification": {"clarify_missing_information"},
    "request_authorization": {"request_authority"},
    "notify_coordination": {"coordinate_blocker"},
    "risk_reminder": {"warn_risk"},
    "suggest_agent_task": {"recommend_capability", "confirm_execution"},
    "propose_execution_plan": {"preview_execution_plan"},
}
_START_ACTIONS = {
    "dispatch_agent", "decompose_task", "dispatch_execution_graph",
}


def validate_collaboration_timing(
    decision: Any,
    observation: Any,
    payload: dict[str, Any],
) -> None:
    readiness = {
        item.source_delta_index: item
        for item in decision.work_readiness
    }
    interaction = decision.proposals.interaction
    if interaction is not None:
        allowed = _PURPOSES_BY_ACTION.get(interaction.action, set())
        if interaction.purpose not in allowed:
            raise ValueError("action_interaction_purpose_mismatch")
        if interaction.action == "suggest_agent_task":
            _validate_suggestion_timing(
                interaction, observation, payload, readiness,
            )

    _validate_actionable_coverage(decision, readiness)

    for proposal in decision.proposals.execution:
        if proposal.action not in _START_ACTIONS:
            continue
        for index in proposal.source_delta_indexes:
            item = readiness.get(index)
            if item is None or item.collaboration_state != "actionable":
                raise ValueError(
                    "action_execution_requires_actionable_collaboration_state"
                )


def _validate_actionable_coverage(
    decision: Any, readiness: dict[int, Any],
) -> None:
    actionable = {
        index
        for index, item in readiness.items()
        if item.collaboration_state == "actionable"
    }
    if not actionable:
        return
    interaction = decision.proposals.interaction
    covered = {
        index
        for proposal in decision.proposals.execution
        for index in proposal.source_delta_indexes
    }
    if interaction is not None:
        covered.update(interaction.source_delta_indexes or actionable)
    if actionable.difference(covered):
        raise ValueError("action_actionable_state_requires_action")


def _validate_suggestion_timing(
    interaction: Any,
    observation: Any,
    payload: dict[str, Any],
    readiness: dict[int, Any],
) -> None:
    for index in interaction.source_delta_indexes:
        item = readiness.get(index)
        if item is None or item.collaboration_state != "actionable":
            raise ValueError(
                "action_agent_suggestion_requires_actionable_collaboration_state"
            )
        if (
            interaction.timing_basis == "mature_unowned_work"
            and has_structured_human_executor(index, observation, payload)
        ):
            raise ValueError(
                "action_mature_unowned_suggestion_has_human_executor"
            )
    if (
        interaction.timing_basis == "explicit_agent_recommendation_request"
        and interaction.purpose != "recommend_capability"
    ):
        raise ValueError("action_recommendation_request_requires_recommend_purpose")
    if (
        interaction.timing_basis == "mature_unowned_work"
        and interaction.purpose != "confirm_execution"
    ):
        raise ValueError("action_mature_work_requires_confirmation_purpose")


__all__ = ["validate_collaboration_timing"]
