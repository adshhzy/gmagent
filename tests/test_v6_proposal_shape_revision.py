from __future__ import annotations

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.domain_contracts import (
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    UnifiedMessageObservation,
)


def _context() -> ValidationContext:
    return ValidationContext(
        message_id="m1",
        group_id="g1",
        author="项目负责人",
        group_members=({
            "id": "agent-1",
            "name": "文档助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{"id": "document_generation"}]},
        },),
        explicit_agent_refs=("文档助手",),
    )


def test_semantic_execution_shape_error_becomes_revision_verdict() -> None:
    proposal = ExecutionProposal(
        proposal_id="exec-1",
        action="invoke_agent",
        source_delta_indexes=(0,),
        target_agent_refs=("文档助手",),
        required_capabilities=(),
        effect_level="read_only",
        instruction="整理问题单",
        evidence_message_ids=("m1",),
        reason_code="wrong_lane",
        confidence=0.9,
    )
    observation = UnifiedMessageObservation(message_id="m1").model_copy(
        update={"proposals": ActionProposalSet(execution=(proposal,))}
    )

    plan = compile_action_plan(observation, _context())

    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.verdict == "NEEDS_REVISION"
    assert "ONE_SHOT_SOURCE_DELTA_NOT_ALLOWED" in {
        item.code for item in verdict.violations
    }


def test_semantic_interaction_shape_error_becomes_revision_verdict() -> None:
    proposal = InteractionProposal(
        action="direct_answer",
        timing_basis="explicit_user_question",
        target_scope="group",
        target_agent_refs=("文档助手",),
        evidence_message_ids=("m1",),
        reason_code="wrong_target_shape",
        message_draft=None,
        confidence=0.9,
    )
    observation = UnifiedMessageObservation(
        message_id="m1",
        proposals=ActionProposalSet(interaction=proposal),
    )

    plan = compile_action_plan(observation, _context())

    verdict = next(item for item in plan.verdicts if item.proposal_id == "interaction")
    assert verdict.verdict == "NEEDS_REVISION"
    assert {item.code for item in verdict.violations}.issuperset({
        "INTERACTION_MESSAGE_REQUIRED",
        "INTERACTION_AGENT_TARGET_NOT_ALLOWED",
    })
