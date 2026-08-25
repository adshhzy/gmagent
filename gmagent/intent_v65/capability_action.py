from __future__ import annotations

"""Deterministic capability results converted directly into an action decision."""

from ..schema import ChatMessage
from .action_envelope import ActionDecisionEnvelope
from .contracts import ActionProposalSet, InteractionProposal, ParticipationAssessment


def deterministic_capability_decision(
    message: ChatMessage,
    reply: str,
) -> ActionDecisionEnvelope:
    interaction = InteractionProposal(
        action="direct_answer",
        purpose="answer_request",
        timing_basis="explicit_user_question",
        target_scope="group",
        source_delta_indexes=(),
        target_agent_refs=(),
        evidence_message_ids=(message.id,),
        reason_code="exact_deterministic_capability",
        message_draft=reply,
        confidence=1.0,
    )
    return ActionDecisionEnvelope(
        message_id=message.id,
        participation=ParticipationAssessment(
            necessity="required",
            timing="now",
            basis="answerable_question",
            human_coverage="none",
            presentation="group_message",
            preferred_actions=("direct_answer",),
            work_delta_indexes=(),
            silence_risk="medium",
            interruption_cost="low",
            basis_evidence_message_ids=(message.id,),
            basis_summary="命中完整、确定且无需外部数据的本地能力。",
            confidence=1.0,
        ),
        work_readiness=(),
        proposals=ActionProposalSet(interaction=interaction),
    )


__all__ = ["deterministic_capability_decision"]
