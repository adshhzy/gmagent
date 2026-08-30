from __future__ import annotations

import pytest

from gmagent.domain_contracts import (
    ActionProposalSet,
    InteractionProposal,
    ParticipationAssessment,
)
from gmagent.intent_v65.action_coherence import validate_action_decision_coherence


def _interaction() -> InteractionProposal:
    return InteractionProposal(
        action="risk_reminder",
        purpose="warn_risk",
        timing_basis="urgent_risk",
        target_scope="group",
        evidence_message_ids=("m1",),
        reason_code="urgent_risk",
        message_draft="这个风险需要现在处理。",
        confidence=0.95,
    )


def test_satisfied_duplicate_window_is_a_valid_silent_decision() -> None:
    validate_action_decision_coherence(
        ParticipationAssessment(
            necessity="none",
            timing="not_applicable",
            basis="no_added_value",
            human_coverage="covered_by_human",
            participation_window="already_satisfied",
            action_novelty="duplicate",
        ),
        ActionProposalSet(),
    )


def test_satisfied_duplicate_window_cannot_emit_an_action() -> None:
    with pytest.raises(ValueError, match="current participation window"):
        validate_action_decision_coherence(
            ParticipationAssessment(
                necessity="required",
                timing="now",
                basis="urgent_risk",
                human_coverage="none",
                participation_window="already_satisfied",
                action_novelty="duplicate",
                presentation="group_message",
                preferred_actions=("risk_reminder",),
            ),
            ActionProposalSet(interaction=_interaction()),
        )


def test_current_new_window_requires_an_action() -> None:
    with pytest.raises(ValueError, match="requires an action"):
        validate_action_decision_coherence(
            ParticipationAssessment(
                necessity="required",
                timing="defer",
                basis="urgent_risk",
                human_coverage="none",
                participation_window="now",
                action_novelty="new",
            ),
            ActionProposalSet(),
        )
