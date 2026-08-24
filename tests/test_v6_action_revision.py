from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.skip(reason="V6.4 rule-mapped revision retired in V6.5")
pytest.skip("V6.4 rule-mapped revision retired in V6.5", allow_module_level=True)

from gmagent.action_protocol import compile_action_plan
from gmagent.intent_v6.action_revision import (
    ACTION_REVISION_INSTRUCTIONS,
    action_rejection_count,
    merge_revision_meta,
    needs_action_revision,
    revise_action_proposals,
)
from gmagent.intent_v6.action_recovery_context import (
    build_action_recovery_context,
)
from gmagent.intent_v6.action_grounding import validate_action_grounding


def test_action_revision_is_bounded_to_rejected_proposals() -> None:
    from test_intent_v6_architecture import (
        _context,
        _observation,
    )
    observation = _observation()
    denied = compile_action_plan(
        observation,
        _context(explicit_agent_refs=()),
    )
    accepted = compile_action_plan(observation, _context())

    assert needs_action_revision(denied)
    assert action_rejection_count(denied) == 1
    assert not needs_action_revision(accepted)


def test_revision_prompt_preserves_explicit_one_shot_after_effect_fix() -> None:
    assert "ONE_SHOT_READ_ONLY_REQUIRED" in ACTION_REVISION_INSTRUCTIONS
    assert "不得删除明确请求或改成静默" in ACTION_REVISION_INSTRUCTIONS
    assert "EXECUTION_GRAPH_REQUIRED" in ACTION_REVISION_INSTRUCTIONS
    assert "改为 decompose_task" in ACTION_REVISION_INSTRUCTIONS
    assert "明确完整 Agent 分工不能无声丢失" in ACTION_REVISION_INSTRUCTIONS
    assert "不能吞掉已授权执行" in ACTION_REVISION_INSTRUCTIONS


def test_rejected_user_graph_schema_requires_visible_confirmation() -> None:
    from gmagent.intent_v6.action_revision_schema_scope import (
        scoped_revision_schema,
    )
    from gmagent.schema import UserExecutionPlan, UserPlanSubtask
    from test_intent_v6_architecture import _observation

    observation = _observation()
    plan = UserExecutionPlan(
        mode="user_defined",
        subtasks=[UserPlanSubtask(
            id="report", label="报告", deliverable="报告",
            assigned_agent="报告助手", assignment_source="explicit_user",
            assignment_policy="hard",
        )],
    )
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "task_kind": "multi_agent_project", "user_execution_plan": plan,
    })]
    schema = scoped_revision_schema(observation, {
        "trusted_action_facts": {"explicit_agent_refs": ["报告助手"]},
        "rejected_verdicts": [{"violations": [{
            "code": "GRAPH_DISPATCH_REQUIRES_APPROVAL",
        }]}],
    })

    interaction = schema["properties"]["interaction"]
    assert interaction["type"] == "object"
    properties = interaction["properties"]
    assert "suggest_agent_task" in properties["action"]["enum"]
    assert properties["target_agent_refs"]["items"]["enum"] == ["报告助手"]
    assert schema["properties"]["execution"]["maxItems"] == 0
    participation = schema["properties"]["participation"]["properties"]
    assert participation["disposition"]["enum"] == ["act_now"]
    assert participation["basis"]["enum"] == ["handoff_ready"]


def test_action_grounding_rejects_out_of_range_delta_before_indexing() -> None:
    from gmagent.intent_v6.action_revision import ActionRevision
    from test_intent_v6_architecture import _observation

    observation = _observation()
    decision = ActionRevision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "explicit_request", "human_coverage": "none",
            "presentation": "internal_execution",
            "preferred_actions": ["dispatch_agent"],
            "work_delta_indexes": [99], "silence_risk": "high",
            "interruption_cost": "low", "confidence": 0.9,
        },
        "proposals": {"interaction": None, "state": [], "execution": [{
            "proposal_id": "bad-index", "action": "dispatch_agent",
            "source_delta_indexes": [99], "target_agent_refs": ["zqq_hermes"],
            "required_capabilities": [], "effect_level": "internal_reversible",
            "instruction": None, "evidence_message_ids": ["m1"],
            "reason_code": "explicit_request", "confidence": 0.9,
        }]},
    })

    with pytest.raises(ValueError, match="source_delta_index out of range"):
        validate_action_grounding(decision, observation)


def test_incomplete_readiness_waits_without_noisy_revision() -> None:
    from test_intent_v6_architecture import _context, _observation

    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
    })]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    assert "EXECUTION_NOT_READY" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }
    assert needs_action_revision(plan) is False


def test_unknown_agent_identity_waits_without_group_recap_revision() -> None:
    from test_intent_v6_architecture import _context, _observation

    observation = _observation(target_agent="运营-唐")
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
    })]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    assert "TARGET_AGENT_NOT_FOUND" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }
    assert needs_action_revision(plan) is False


def test_dispatch_authority_rejection_exposes_legal_llm_recovery_options() -> None:
    from test_intent_v6_architecture import _context, _observation

    denied = compile_action_plan(
        _observation(),
        _context(explicit_agent_refs=()),
    )
    recovery = build_action_recovery_context(denied)

    rejected = recovery["rejected_actions"][0]
    assert rejected["rejected_action"] == "dispatch_agent"
    assert "suggest_agent_task" in rejected["legal_alternatives_to_consider"]
    assert "wait_human" in rejected["legal_alternatives_to_consider"]
    assert "request_approval" not in rejected["legal_alternatives_to_consider"]
    assert recovery["forbidden_unchanged_repeats"] == [{
        "action": "dispatch_agent",
        "while_violation_codes_remain": [
            "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
        ],
    }]


def test_action_revision_mock_preserves_task_observation() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    revision, meta = asyncio.run(revise_action_proposals(
        {"rejected_verdicts": []},
        observation,
        model="deepseek:deepseek-v4-flash",
        force_mock=True,
    ))

    assert revision.proposals == observation.proposals
    assert meta.get("used_mock") or meta.get("usedMock")


def test_revision_usage_is_merged_into_the_original_call() -> None:
    target = {
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "latency_ms": 1000,
        "attempts": [{"attempt": 1}],
        "provider_call_count": 1,
        "semantic_invocation_count": 1,
    }
    merge_revision_meta(target, {
        "usage": {
            "input_tokens": 30,
            "output_tokens": 10,
            "cache_read_tokens": 20,
        },
        "latency_ms": 500,
        "attempts": [{"attempt": 1}],
        "attempt_count": 1,
    })

    assert target["provider_call_count"] == 2
    assert target["semantic_invocation_count"] == 2
    assert target["latency_ms"] == 1500
    assert target["usage"]["input_tokens"] == 130
    assert target["usage"]["output_tokens"] == 30
    assert target["attempts"][-1]["semantic_phase"] == "action_revision"


def test_revision_does_not_mutate_missing_agent_identity() -> None:
    from gmagent.intent_v6.action_revision import ActionRevision
    from test_intent_v6_architecture import _context, _observation

    revision = ActionRevision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "handoff_ready", "human_coverage": "none",
            "presentation": "quiet_suggestion",
            "preferred_actions": ["suggest_agent_task"],
            "work_delta_indexes": [0], "silence_risk": "medium",
            "interruption_cost": "low", "confidence": 0.9,
        },
        "proposals": {
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "explicit_agent_recommendation_request",
                "target_scope": "group",
                "source_delta_indexes": [0],
                "target_agent_refs": [],
                "evidence_message_ids": ["m1"],
                "reason_code": "await_authority_confirmation",
                "message_draft": "建议由赫尔墨斯助手承接，待确认。",
                "confidence": 0.9,
            },
            "state": [],
            "execution": [],
        },
    })
    observation = _observation().model_copy(update={
        "proposals": revision.proposals,
    })

    plan = compile_action_plan(observation, _context())

    assert revision.proposals.interaction.target_agent_refs == ()
    verdict = next(item for item in plan.verdicts if item.proposal_id == "interaction")
    assert verdict.verdict == "NEEDS_REVISION"
    assert "AGENT_SUGGESTION_TARGET_REQUIRED" in {
        item.code for item in verdict.violations
    }
