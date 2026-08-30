from __future__ import annotations

"""Finite semantic invariants for one LLM-authored action decision.

This module only rejects internally contradictory envelopes.  It never chooses,
rewrites, adds, or removes an action; semantic repair belongs to the bounded LLM
revision pass.
"""

from ..domain_contracts import ActionProposalSet, ParticipationAssessment
from .action_effect_coherence import validate_effect_exclusivity


def validate_action_decision_coherence(
    assessment: ParticipationAssessment,
    proposals: ActionProposalSet,
) -> None:
    interaction = proposals.interaction
    validate_effect_exclusivity(proposals)
    actions = {
        *((interaction.action,) if interaction is not None else ()),
        *(item.action for item in proposals.execution),
    }
    typed_window = (
        assessment.participation_window != "not_applicable"
        or assessment.action_novelty != "not_applicable"
    )
    if typed_window and actions and assessment.participation_window != "now":
        raise ValueError("proposed actions require the current participation window")
    if typed_window and actions and assessment.action_novelty != "new":
        raise ValueError("proposed actions must add new collaboration value")
    if typed_window and not actions and assessment.participation_window == "now":
        raise ValueError("current participation window requires an action")
    if assessment.action_novelty == "duplicate" and actions:
        raise ValueError("duplicate collaboration action cannot be emitted")
    if assessment.participation_window == "already_satisfied" and (
        assessment.action_novelty != "duplicate"
        or assessment.necessity != "none"
    ):
        raise ValueError("satisfied participation must be a silent duplicate")
    if actions:
        if assessment.human_coverage in {"covered_by_human", "resolved"}:
            raise ValueError("human-covered need cannot act now")
        if assessment.necessity == "none" or assessment.timing != "now":
            raise ValueError("proposed actions require participation now")
        if assessment.presentation == "none":
            raise ValueError("proposed actions require a presentation mode")
        if not actions.issubset(set(assessment.preferred_actions)):
            raise ValueError("preferred_actions must cover proposed actions")
        expected = (
            "quiet_suggestion"
            if interaction is not None
            and interaction.action in {
                "suggest_agent_task", "propose_execution_plan",
            }
            else "group_message"
            if interaction is not None
            else "internal_execution"
        )
        if assessment.presentation != expected:
            raise ValueError("presentation must match the proposed action")
    elif assessment.necessity in {"required", "beneficial"}:
        if assessment.timing not in {"defer", "wait_human"}:
            raise ValueError("needed participation without action must defer")
        if assessment.presentation != "none":
            raise ValueError("deferred participation has no current presentation")
    elif (
        assessment.timing != "not_applicable"
        or assessment.presentation != "none"
        or assessment.preferred_actions
    ):
        raise ValueError("no participation must be not_applicable")

__all__ = ["validate_action_decision_coherence"]
