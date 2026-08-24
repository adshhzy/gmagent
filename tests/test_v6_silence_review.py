from __future__ import annotations

import pytest

pytestmark = pytest.mark.skip(reason="Independent veto/silence review retired in V6.5")
pytest.skip("Independent veto/silence review retired in V6.5", allow_module_level=True)

from gmagent.intent_v6.action_arbiter_review_gate import (
    action_arbiter_review_reasons,
)
from gmagent.intent_v6.action_arbiter_review_prompt import (
    ACTION_ARBITER_REVIEW_INSTRUCTIONS,
)
from gmagent.intent_v6.contracts import (
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    ParticipationAssessment,
    UnifiedMessageObservationV6,
)
from gmagent.schema import MessageAct


def _observation(
    *,
    interaction: InteractionProposal | None = None,
    execution: tuple[ExecutionProposal, ...] = (),
    confidence: float = 0.9,
    silence_risk: str = "medium",
    interruption_cost: str = "medium",
) -> UnifiedMessageObservationV6:
    actions = tuple(
        [interaction.action] if interaction is not None else []
    ) + tuple(item.action for item in execution)
    return UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="coordination",
            evidence_message_ids=("m1",),
            confidence=0.9,
        )],
        participation=ParticipationAssessment(
            necessity="required" if actions else "none",
            timing="now" if actions else "not_applicable",
            basis="blocking_ambiguity" if actions else "no_added_value",
            human_coverage="none" if actions else "not_applicable",
            presentation=(
                "group_message" if interaction is not None
                else "internal_execution" if execution else "none"
            ),
            preferred_actions=actions,
            silence_risk=silence_risk,
            interruption_cost=interruption_cost,
            basis_evidence_message_ids=("m1",) if actions else (),
            basis_summary="需要在静默损失和介入成本间作出选择。" if actions else "",
            confidence=confidence,
        ),
        proposals=ActionProposalSet(
            interaction=interaction,
            execution=execution,
        ),
    )


def _suggestion(confidence: float) -> InteractionProposal:
    return InteractionProposal(
        action="suggest_agent_task",
        timing_basis="mature_unowned_work",
        target_scope="group",
        target_agent_refs=("调研助手",),
        evidence_message_ids=("m1",),
        reason_code="mature_handoff",
        message_draft="建议由调研助手承接。",
        confidence=confidence,
    )


def test_silence_is_final_and_never_creates_an_omission_review() -> None:
    assert action_arbiter_review_reasons(_observation()) == ()


def test_high_confidence_suggestion_is_final_without_second_llm() -> None:
    assert action_arbiter_review_reasons(
        _observation(interaction=_suggestion(0.9), confidence=0.9)
    ) == ()


def test_low_confidence_but_ordinary_suggestion_is_not_rejudged() -> None:
    assert action_arbiter_review_reasons(
        _observation(interaction=_suggestion(0.6), confidence=0.6)
    ) == ()


def test_low_confidence_high_cost_tradeoff_gets_veto_review() -> None:
    assert action_arbiter_review_reasons(_observation(
        interaction=_suggestion(0.6),
        confidence=0.6,
        silence_risk="high",
        interruption_cost="high",
    )) == ("low_confidence_high_cost_tradeoff",)


def test_low_confidence_external_effect_gets_veto_review() -> None:
    execution = ExecutionProposal(
        proposal_id="external-1",
        action="stop_execution",
        target_agent_refs=("执行助手",),
        effect_level="external_reversible",
        instruction="暂停外部执行。",
        evidence_message_ids=("m1",),
        reason_code="uncertain_external_effect",
        confidence=0.6,
    )
    assert action_arbiter_review_reasons(_observation(
        execution=(execution,), confidence=0.6,
    )) == ("low_confidence_high_effect_action",)


def test_review_is_veto_only_and_cannot_create_an_action() -> None:
    assert "不得创造动作" in ACTION_ARBITER_REVIEW_INSTRUCTIONS
    assert "只判断 keep 或 withdraw" in ACTION_ARBITER_REVIEW_INSTRUCTIONS
