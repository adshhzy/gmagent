from __future__ import annotations

import asyncio
from types import SimpleNamespace
import pytest
from pydantic import ValidationError

pytestmark = pytest.mark.skip(reason="V6.4 aggregate ActionDecision contract retired in V6.5")
pytest.skip("V6.4 aggregate ActionDecision contract retired in V6.5", allow_module_level=True)

from gmagent.intent_v6.action_decision import (
    ActionDecision,
    decide_actions,
    needs_action_decision,
)
from gmagent.intent_v6.action_arbiter import action_arbiter_schema
from gmagent.domain_contracts import (
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    ParticipationAssessment,
)
from gmagent.intent_v6.action_context import compact_work_items
from gmagent.intent_v6.action_context import compact_group_directory
from gmagent.intent_v6.action_context import compact_recent_interventions
from gmagent.intent_v6.action_context import trusted_action_facts
from gmagent.intent_v6.collaboration_context import build_collaboration_context
from gmagent.intent_v6.contracts import ACTION_PROPOSAL_SET_SCHEMA
from gmagent.intent_v6.action_envelope import parse_action_envelope_data
from gmagent.intent_v6.action_grounding import validate_action_grounding
from gmagent.intent_v6.prompt import V6_INTENT_INSTRUCTIONS
from gmagent.intent_v6.participation_policy_prompt import PARTICIPATION_POLICY
from gmagent.intent_v6.execution_obligation import (
    proposal_matches_open_obligation,
)
from gmagent.intent_v6.deferred_effects import deferred_effect_actions
from gmagent.schema import ContextLink, MessageAct


def test_task_observation_requires_dedicated_action_decision() -> None:
    from test_intent_v6_architecture import _observation

    assert needs_action_decision(_observation())


def test_policy_prioritizes_typed_blocker_and_ambiguity_signals() -> None:
    assert "必须 required+now" in PARTICIPATION_POLICY
    assert "两个或更多 asks_about" in PARTICIPATION_POLICY
    assert "绝不编造答案或声称“我去查询”" in PARTICIPATION_POLICY


def test_action_diagnostic_reason_does_not_discard_valid_proposal() -> None:
    diagnostic = "provider_explained_the_action_boundary_" + ("x" * 120)
    interaction = InteractionProposal(
        action="direct_answer",
        timing_basis="explicit_user_question",
        target_scope="group",
        evidence_message_ids=("m1",),
        reason_code=diagnostic,
        message_draft="答案。",
        confidence=0.9,
    )
    execution = ExecutionProposal(
        proposal_id="dispatch-1",
        action="dispatch_agent",
        source_delta_indexes=(0,),
        target_agent_refs=("agent-1",),
        effect_level="internal_reversible",
        evidence_message_ids=("m1",),
        reason_code=diagnostic,
        confidence=0.9,
    )

    assert interaction.reason_code == diagnostic
    assert execution.reason_code == diagnostic
    assert ACTION_PROPOSAL_SET_SCHEMA["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["reason_code"]["maxLength"] == 256


def test_permission_only_observation_does_not_offer_durable_execution() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "execution_triggers": ("approval_only",),
        "execution_trigger": "approval_only",
        "execution_directive": "permission_only",
    })
    schema = action_arbiter_schema(observation.model_copy(update={
        "task_deltas": [delta],
    }))

    actions = schema["properties"]["execution"]["items"]["properties"][
        "action"
    ]["enum"]
    assert "invoke_agent" in actions
    assert "dispatch_agent" not in actions
    assert "decompose_task" not in actions


def test_proceed_now_observation_offers_durable_execution() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "execution_triggers": ("explicit_start",),
        "execution_trigger": "explicit_start",
        "execution_directive": "proceed_now",
    })
    schema = action_arbiter_schema(observation.model_copy(update={
        "task_deltas": [delta],
    }))
    actions = schema["properties"]["execution"]["items"]["properties"][
        "action"
    ]["enum"]
    assert "dispatch_agent" in actions


def test_runtime_schema_hides_agent_effects_without_agent_capability() -> None:
    from test_intent_v6_architecture import _observation

    schema = action_arbiter_schema(_observation(), {
        "group_directory": [{"id": "human-1", "actor_type": "human"}],
        "trusted_action_facts": {"explicit_agent_refs": []},
    })
    execution = schema["properties"]["execution"]["items"]["properties"][
        "action"
    ]["enum"]
    interaction = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["action"]["enum"]
    assert "invoke_agent" not in execution
    assert "dispatch_agent" not in execution
    assert "suggest_agent_task" not in interaction


def test_runtime_schema_makes_durable_instruction_structurally_null() -> None:
    from test_intent_v6_architecture import _observation

    schema = action_arbiter_schema(_observation(), {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": []},
    })
    execution = schema["properties"]["execution"]["items"]["properties"]

    assert "invoke_agent" not in execution["action"]["enum"]
    assert execution["instruction"] == {"type": "null"}


def test_runtime_schema_exposes_invoke_only_for_exact_agent_addressee() -> None:
    from test_intent_v6_architecture import _observation

    payload = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": ["agent-1"]},
    }
    schema = action_arbiter_schema(_observation(), payload)
    execution = schema["properties"]["execution"]["items"]["properties"][
        "action"
    ]["enum"]
    assert "invoke_agent" in execution


def test_explicit_one_shot_schema_can_only_emit_a_valid_agent_call() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "message_acts": [MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            durability="session",
            evidence_message_ids=["m1"],
            confidence=0.96,
        )],
        "task_deltas": [],
        "proposals": ActionProposalSet(),
    })
    schema = action_arbiter_schema(observation, {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": ["agent-1"]},
    })
    execution = schema["properties"]["execution"]
    properties = execution["items"]["properties"]

    assert execution["minItems"] == 1
    assert properties["action"]["enum"] == ["invoke_agent"]
    assert properties["source_delta_indexes"]["maxItems"] == 0
    assert properties["target_agent_refs"]["items"]["enum"] == ["agent-1"]
    assert properties["effect_level"]["enum"] == ["read_only"]
    assert properties["instruction"] == {"type": "string", "minLength": 1}


def test_typed_reference_ambiguity_schema_requires_model_clarification() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [],
        "context_links": [
            ContextLink(
                link_type="task", link_id="task-a", task_title="任务 A",
                relation="asks_about",
                evidence_message_ids=["m1"], confidence=0.8,
            ),
            ContextLink(
                link_type="task", link_id="task-b", task_title="任务 B",
                relation="asks_about",
                evidence_message_ids=["m1"], confidence=0.4,
            ),
        ],
        "proposals": ActionProposalSet(),
    })
    schema = action_arbiter_schema(observation, {})
    interaction = schema["properties"]["interaction"]

    assert interaction["type"] == "object"
    properties = interaction["properties"]
    assert "ask_clarification" in properties["action"]["enum"]
    assert schema["properties"]["execution"]["maxItems"] == 0
    participation = schema["properties"]["participation"]["properties"]
    assert participation["disposition"]["enum"] == ["act_now"]
    assert participation["basis"]["enum"] == ["blocking_ambiguity"]


def test_open_typed_request_keeps_durable_action_available() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "link_type": "task",
        "link_id": "task-a",
        "execution_triggers": ("deadline_only",),
        "execution_trigger": "deadline_only",
        "execution_directive": "permission_only",
    })
    observation = observation.model_copy(update={"task_deltas": [delta]})
    payload = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": []},
        "open_participation_obligations": [{
            "work_intent_id": "work:work-intent-a",
            "acceptable_actions": ["dispatch_agent"],
        }],
        "work_items": [{
            "type": "task", "id": "task-a",
            "work_intent_id": "work-intent-a",
        }],
    }
    schema = action_arbiter_schema(observation, payload)
    execution = schema["properties"]["execution"]["items"]["properties"][
        "action"
    ]["enum"]
    assert "dispatch_agent" in execution
    assert proposal_matches_open_obligation(
        SimpleNamespace(action="dispatch_agent", source_delta_indexes=(0,)),
        observation,
        payload,
    )


def test_temporarily_rejected_durable_effect_is_projected_for_lifecycle() -> None:
    from gmagent.action_protocol import compile_action_plan
    from test_intent_v6_architecture import _context, _observation

    observation = _observation()
    observation = observation.model_copy(update={
        "task_deltas": [observation.task_deltas[0].model_copy(update={
            "execution_triggers": ("explicit_start",),
            "execution_trigger": "explicit_start",
            "execution_directive": "proceed_now",
        })],
    })
    proposal = observation.proposals.execution[0].model_copy(update={
        "instruction": "持久指令应从任务读取",
    })
    observation = observation.model_copy(update={
        "proposals": observation.proposals.model_copy(update={
            "execution": (proposal,),
        }),
    })
    plan = compile_action_plan(observation, _context())
    assert deferred_effect_actions(plan, observation) == ("dispatch_agent",)


def test_plain_fact_update_does_not_pay_for_action_decision() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "message_acts": [],
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "event_type": "update",
                "formation_signal": "none",
                "execution_commitment": "none",
            })
        ],
    })

    assert not needs_action_decision(observation)


def test_dependency_update_gets_action_decision_without_reading_wording() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "message_acts": [],
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "event_type": "update",
                "formation_signal": "none",
                "execution_commitment": "none",
                "field_ops": [
                    _observation().task_deltas[0].field_ops[0].model_copy(
                        update={"field": "dependency"}
                    )
                ],
            })
        ],
    })

    assert needs_action_decision(observation)


def test_coordination_observation_gets_action_decision_without_task_delta() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "message_acts": [
            _observation().message_acts[0].model_copy(update={
                "act_type": "inform",
                "semantic_kind": "coordination",
            })
        ],
        "task_deltas": [],
        "context_links": [],
        "proposals": ActionProposalSet(),
    })

    assert needs_action_decision(observation)


def test_one_shot_agent_query_is_separated_from_durable_work_in_prompt() -> None:
    assert "semantic_kind=one_shot_action" in V6_INTENT_INSTRUCTIONS
    assert "用 invoke_agent 执行" in V6_INTENT_INSTRUCTIONS
    assert "TaskDelta 独立描述工作状态变化" in V6_INTENT_INSTRUCTIONS
    assert "纯一次性请求仍不得建 TaskDelta" in V6_INTENT_INSTRUCTIONS
    assert "资料用 none/session" in V6_INTENT_INSTRUCTIONS


def test_semantic_prompt_requires_artifact_and_existing_work_identity() -> None:
    assert "明确产物仍须写" in V6_INTENT_INSTRUCTIONS
    assert "work_items 有对应项就精确更新" in V6_INTENT_INSTRUCTIONS
    assert "new_intent 必须由当前消息自身提出" in V6_INTENT_INSTRUCTIONS
    assert "user_execution_plan" in V6_INTENT_INSTRUCTIONS
    assert "Agent 分工不得写进 owner/participants" in V6_INTENT_INSTRUCTIONS


def test_semantic_prompt_separates_approval_from_an_artifact_command() -> None:
    assert "委托实际产出则为 explicit_start" in V6_INTENT_INSTRUCTIONS
    assert "范围/格式/页数/期限/接收人是规格" in V6_INTENT_INSTRUCTIONS
    assert "即使未点名Agent也是 explicit_start" in V6_INTENT_INSTRUCTIONS
    assert "不是开工命令" in V6_INTENT_INSTRUCTIONS
    assert "请先给执行建议/先推荐谁做" in V6_INTENT_INSTRUCTIONS
    assert "候选置信度有高低也不能代替唯一身份依据" in V6_INTENT_INSTRUCTIONS
    assert "转述、引用或回复旧消息只提供上下文" in V6_INTENT_INSTRUCTIONS


def test_action_schema_has_no_propertyless_object_for_strict_providers() -> None:
    def walk(value):
        if isinstance(value, dict):
            assert not (
                value.get("type") == "object"
                and "properties" not in value
            )
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(ACTION_PROPOSAL_SET_SCHEMA)


def test_flat_wire_envelope_maps_mechanically_to_domain_proposals() -> None:
    envelope = parse_action_envelope_data({
        "message_id": "m1",
        "participation": ParticipationAssessment().model_dump(mode="json"),
        "interaction": None,
        "execution": [],
    })

    assert envelope.proposals == ActionProposalSet()
    from gmagent.intent_v6.action_decision import ACTION_DECISION_SCHEMA
    assert "state" not in ACTION_DECISION_SCHEMA["properties"]


def test_wire_preserves_agent_targets_for_protocol_validation() -> None:
    envelope = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "cross_role_blocker", "human_coverage": "none",
            "deferred_action": None, "deferred_delta_indexes": [],
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "输入依赖尚未解除。", "confidence": 0.9,
        },
        "interaction": {
            "action": "notify_coordination",
            "timing_basis": "blocking_clarification",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": ["报告助手"],
            "evidence_message_ids": ["m1"],
            "reason_code": "dependency_blocked",
            "message_draft": "请确认输入交付时间。", "confidence": 0.9,
        },
        "execution": [],
    })

    assert envelope.proposals.interaction is not None
    assert envelope.proposals.interaction.action == "notify_coordination"
    assert envelope.proposals.interaction.target_agent_refs == ("报告助手",)


def test_action_wire_derives_redundant_audit_fields_and_capabilities() -> None:
    from gmagent.intent_v6.action_decision import ACTION_DECISION_SCHEMA

    participation_schema = ACTION_DECISION_SCHEMA["properties"]["participation"]
    assert "disposition" in participation_schema["properties"]
    assert "necessity" not in participation_schema["properties"]
    assert "timing" not in participation_schema["properties"]
    assert "presentation" not in participation_schema["properties"]
    assert "preferred_actions" not in participation_schema["properties"]
    execution_schema = ACTION_DECISION_SCHEMA["properties"]["execution"]["items"]
    assert "required_capabilities" not in execution_schema["properties"]
    envelope = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "explicit_request", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "负责人要求立即执行。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [{
            "proposal_id": "dispatch-1", "action": "dispatch_agent",
            "source_delta_indexes": [0], "target_agent_refs": ["报告助手"],
            "effect_level": "internal_reversible",
            "instruction": "这段持久任务指令应由 TaskDelta 提供。",
            "evidence_message_ids": ["m1"], "reason_code": "execute_now",
            "confidence": 0.9,
        }],
    })
    assert envelope.participation.presentation == "internal_execution"
    assert envelope.proposals.execution[0].instruction is not None


def test_action_wire_projects_disposition_without_changing_semantic_basis() -> None:
    envelope = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "disposition": "act_now",
            "basis": "answerable_question", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "用户提出了可直接回答的问题。", "confidence": 0.9,
        },
        "interaction": {
            "action": "direct_answer", "timing_basis": "explicit_user_question",
            "target_scope": "group", "source_delta_indexes": [],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "answerable", "message_draft": "答案。",
            "confidence": 0.9,
        },
        "execution": [],
    })

    assert envelope.participation.basis == "answerable_question"
    assert envelope.participation.necessity == "required"
    assert envelope.participation.timing == "now"


def test_action_wire_rejects_silent_disposition_with_concrete_action() -> None:
    with pytest.raises(ValidationError, match="participation now"):
        parse_action_envelope_data({
            "message_id": "m1",
            "participation": {
                "disposition": "silent", "basis": "no_added_value",
                "human_coverage": "none", "silence_risk": "low",
                "interruption_cost": "high",
                "basis_evidence_message_ids": ["m1"],
                "basis_summary": "没有新增价值。", "confidence": 0.9,
            },
            "interaction": {
                "action": "notify_coordination",
                "timing_basis": "blocking_clarification",
                "target_scope": "group", "source_delta_indexes": [],
                "target_agent_refs": [], "evidence_message_ids": ["m1"],
                "reason_code": "contradiction", "message_draft": "已知。",
                "confidence": 0.9,
            },
            "execution": [],
        })


def test_action_wire_rejects_incoherent_semantics_instead_of_rewriting() -> None:
    with pytest.raises(ValidationError, match="participation now"):
        parse_action_envelope_data({
            "message_id": "m1",
            "participation": {
                "necessity": "beneficial", "timing": "defer",
                "basis": "handoff_ready", "human_coverage": "none",
                "silence_risk": "medium", "interruption_cost": "low",
                "basis_evidence_message_ids": ["m1"],
                "basis_summary": "需要确认负责人和截止时间。",
                "confidence": 0.8,
            },
            "interaction": {
                "action": "ask_clarification",
                "timing_basis": "blocking_clarification",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": [], "evidence_message_ids": ["m1"],
                "reason_code": "missing_delivery_boundary",
                "message_draft": "请确认负责人和截止时间。", "confidence": 0.9,
            },
            "execution": [],
        })


def test_action_wire_rejects_suggestion_and_execution_for_same_work() -> None:
    with pytest.raises(
        ValidationError,
        match="suggestion cannot execute the same work",
    ):
        parse_action_envelope_data({
            "message_id": "m1",
            "participation": {
                "necessity": "beneficial", "timing": "now",
                "basis": "handoff_ready", "human_coverage": "none",
                "deferred_action": None, "deferred_delta_indexes": [],
                "silence_risk": "medium", "interruption_cost": "low",
                "basis_evidence_message_ids": ["m1"],
                "basis_summary": "任务可执行但仍需确认交接。",
                "confidence": 0.9,
            },
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "mature_unowned_work",
                "target_scope": "group",
                "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "evidence_message_ids": ["m1"],
                "reason_code": "suggest_handoff",
                "message_draft": "可由报告助手承接。",
                "confidence": 0.9,
            },
            "execution": [{
                "proposal_id": "dispatch-1", "action": "dispatch_agent",
                "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "effect_level": "internal_reversible", "instruction": None,
                "evidence_message_ids": ["m1"],
                "reason_code": "dispatch_now", "confidence": 0.9,
            }],
        })


def test_action_wire_rejects_ungrounded_agent_suggestion() -> None:
    from gmagent.intent_v6.action_grounding import validate_action_grounding
    from test_intent_v6_architecture import _observation

    decision = parse_action_envelope_data({
            "message_id": "m1",
            "participation": {
                "disposition": "act_now", "basis": "handoff_ready",
                "human_coverage": "none", "silence_risk": "medium",
                "interruption_cost": "low",
                "basis_evidence_message_ids": ["m1"],
                "basis_summary": "需要明确工作承接。", "confidence": 0.8,
            },
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "mature_unowned_work",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": [], "evidence_message_ids": ["m1"],
                "reason_code": "missing_owner",
                "message_draft": "建议明确承接人。", "confidence": 0.8,
            },
            "execution": [],
        })
    with pytest.raises(ValueError, match="exact target Agent"):
        validate_action_grounding(
            decision, _observation(), allowed_evidence_message_ids={"m1"},
            recent_interventions=[], action_payload={},
        )


def test_action_wire_rejects_reply_and_dispatch_for_same_work() -> None:
    with pytest.raises(
        ValidationError,
        match="both outwardly discussed and executed",
    ):
        parse_action_envelope_data({
            "message_id": "m1",
            "participation": {
                "necessity": "required", "timing": "now",
                "basis": "explicit_request", "human_coverage": "none",
                "silence_risk": "high", "interruption_cost": "low",
                "basis_evidence_message_ids": ["m1"],
                "basis_summary": "负责人要求执行。", "confidence": 0.9,
            },
            "interaction": {
                "action": "direct_answer",
                "timing_basis": "explicit_user_question",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": [], "evidence_message_ids": ["m1"],
                "reason_code": "confirm_dispatch",
                "message_draft": "已交给报告助手。", "confidence": 0.9,
            },
            "execution": [{
                "proposal_id": "dispatch-1", "action": "dispatch_agent",
                "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "effect_level": "internal_reversible", "instruction": None,
                "evidence_message_ids": ["m1"],
                "reason_code": "dispatch_now", "confidence": 0.9,
            }],
        })


def test_blocker_participation_choice_is_not_rewritten_by_grounding() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "event_type": "block",
                "execution_commitment": "none",
            })
        ],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "none", "timing": "not_applicable",
            "basis": "no_added_value", "human_coverage": "none",
            "deferred_action": None, "deferred_delta_indexes": [],
            "silence_risk": "low", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "只是状态播报。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={"current_message": {"id": "m1"}},
    )


def test_human_coverage_semantics_are_not_reimplemented_by_grounding() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "execution_commitment": "approver_confirmation",
            })
        ],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "none", "timing": "not_applicable",
            "basis": "no_added_value", "human_coverage": "in_progress",
            "deferred_action": None, "deferred_delta_indexes": [],
            "silence_risk": "low", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "审批人已经推进。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={"current_message": {"id": "m1"}},
    )


def test_basis_interpretation_is_not_reimplemented_by_grounding() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={"proposals": ActionProposalSet()})
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "cross_role_blocker", "human_coverage": "none",
            "silence_risk": "medium", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "只是新增了执行约束。", "confidence": 0.9,
        },
        "interaction": {
            "action": "notify_coordination",
            "timing_basis": "blocking_clarification",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "repeat_update", "message_draft": "已记录。",
            "confidence": 0.9,
        },
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={
            "current_message": {"id": "m1"},
            "collaboration_context": {
                "linked_work_facts": [{"status": "active"}],
            },
        },
    )


def test_calendar_reschedule_policy_does_not_request_redundant_parameters() -> None:
    assert "原会议时间、新时间且明确“人不变”" in PARTICIPATION_POLICY
    assert "不要重复索要绝对日期" in PARTICIPATION_POLICY
    assert "派发为 waiting_dependency" in PARTICIPATION_POLICY


def test_participation_policy_requires_blocker_specific_coverage() -> None:
    assert "current_message_only_reports_uncovered_block=true" in PARTICIPATION_POLICY
    assert "不得仅因已有整体任务 owner" in PARTICIPATION_POLICY


def test_cross_work_coverage_semantics_are_owned_by_action_llm() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation().task_deltas[0]
    observation = _observation().model_copy(update={
        "task_deltas": [
            base.model_copy(update={
                "event_type": "block", "execution_commitment": "none",
            }),
            base.model_copy(update={
                "event_type": "update",
                "execution_commitment": "proposer_commitment",
            }),
        ],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "none", "timing": "not_applicable",
            "basis": "no_added_value", "human_coverage": "in_progress",
            "deferred_action": None, "deferred_delta_indexes": [],
            "silence_risk": "medium", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "有人承诺了相邻的局部工作。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={"current_message": {"id": "m1"}},
    )


def test_stalled_historical_coverage_may_still_require_coordination() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    observation = base.model_copy(update={
        "task_deltas": [base.task_deltas[0].model_copy(update={
            "event_type": "block", "execution_commitment": "none",
        })],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "cross_role_blocker", "human_coverage": "in_progress",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m0", "m1"],
            "basis_summary": "此前承诺的输入仍未交付。", "confidence": 0.9,
        },
        "interaction": {
            "action": "notify_coordination",
            "timing_basis": "blocking_clarification",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "stalled_dependency",
            "message_draft": "此前承诺的输入仍未到，请明确交付时间。",
            "confidence": 0.9,
        },
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m0", "m1"},
        action_payload={"current_message": {"id": "m1"}},
    )


def test_authorized_execution_gap_is_selected_for_review_not_rewritten() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "execution_commitment": "approver_confirmation",
                "execution_directive": "proceed_now",
            })
        ],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "none", "timing": "not_applicable",
            "basis": "no_added_value", "human_coverage": "not_applicable",
            "deferred_action": None, "deferred_delta_indexes": [],
            "silence_risk": "low", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "负责人正在推进。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={
            "current_message": {"id": "m1"},
            "trusted_action_facts": {
                "actor_has_decision_authority": True,
            },
            "collaboration_context": {"linked_work_facts": []},
        },
    )


def test_action_strength_is_owned_by_llm_not_grounding() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [
            _observation().task_deltas[0].model_copy(update={
                "execution_commitment": "approver_confirmation",
                "execution_directive": "proceed_now",
            })
        ],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "handoff_ready", "human_coverage": "none",
            "silence_risk": "medium", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "工作已获授权但尚无人承接。", "confidence": 0.9,
        },
        "interaction": {
            "action": "suggest_agent_task",
            "timing_basis": "mature_unowned_work",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": ["报告助手"],
            "evidence_message_ids": ["m1"], "reason_code": "handoff_ready",
            "message_draft": "要不要让报告助手承接？", "confidence": 0.9,
        },
        "execution": [],
    })

    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
        action_payload={
            "current_message": {"id": "m1"},
            "trusted_action_facts": {
                "actor_has_decision_authority": True,
            },
            "collaboration_context": {"linked_work_facts": []},
        },
    )


def test_action_decision_mock_preserves_existing_proposals() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    decision, meta = asyncio.run(decide_actions(
        {"semantic_observation": {}},
        observation,
        model="deepseek:deepseek-v4-flash",
        force_mock=True,
    ))

    assert decision.proposals == observation.proposals
    assert decision.participation.necessity == "required"
    assert meta.get("used_mock") or meta.get("usedMock")
    assert meta["intervention_disposition"] == "action_proposed"


def test_participation_and_proposals_form_one_coherent_decision() -> None:
    from test_intent_v6_architecture import _observation

    action = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "explicit_request", "human_coverage": "none",
            "presentation": "internal_execution",
            "preferred_actions": ["dispatch_agent"],
            "work_delta_indexes": [0], "silence_risk": "high",
            "interruption_cost": "low", "confidence": 0.95,
        },
        "proposals": _observation().proposals.model_dump(mode="json"),
    })
    silence = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": ParticipationAssessment().model_dump(mode="json"),
        "proposals": ActionProposalSet().model_dump(mode="json"),
    })

    assert action.intervention_disposition == "action_proposed"
    assert silence.intervention_disposition == "no_action"


def test_untyped_gap_ontology_is_rejected_as_an_extra_field() -> None:
    with pytest.raises(ValidationError):
        ActionDecision.model_validate({
            "message_id": "m1",
            "collaboration_gap": {"gap_type": "none"},
            "participation": ParticipationAssessment().model_dump(mode="json"),
            "proposals": ActionProposalSet().model_dump(mode="json"),
        })


def test_needed_participation_cannot_disappear_into_empty_now_action() -> None:
    with pytest.raises(ValidationError):
        ActionDecision.model_validate({
            "message_id": "m1",
            "participation": {
                "necessity": "required", "timing": "now",
                "basis": "answerable_question", "human_coverage": "none",
                "presentation": "none", "preferred_actions": ["direct_answer"],
                "work_delta_indexes": [], "silence_risk": "high",
                "interruption_cost": "low", "confidence": 0.9,
            },
            "proposals": ActionProposalSet().model_dump(mode="json"),
        })


def test_needed_participation_may_be_explicitly_deferred() -> None:
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "defer",
            "basis": "handoff_ready", "human_coverage": "none",
            "presentation": "none", "preferred_actions": ["suggest_agent_task"],
            "work_delta_indexes": [], "silence_risk": "medium",
            "interruption_cost": "high", "confidence": 0.8,
        },
        "proposals": ActionProposalSet().model_dump(mode="json"),
    })

    assert decision.intervention_disposition == "no_action"


def test_suggestion_requires_quiet_suggestion_presentation() -> None:
    with pytest.raises(ValidationError):
        ActionDecision.model_validate({
            "message_id": "m1",
            "participation": {
                "necessity": "beneficial", "timing": "now",
                "basis": "handoff_ready", "human_coverage": "none",
                "presentation": "group_message",
                "preferred_actions": ["suggest_agent_task"],
                "work_delta_indexes": [0], "silence_risk": "low",
                "interruption_cost": "low", "confidence": 0.9,
            },
            "proposals": {
                "interaction": {
                    "action": "suggest_agent_task",
                    "timing_basis": "mature_unowned_work",
                    "target_scope": "group",
                    "source_delta_indexes": [0],
                    "target_agent_refs": ["调研助手"],
                    "evidence_message_ids": ["m1"],
                    "reason_code": "handoff_ready",
                    "message_draft": "建议由调研助手承接。",
                    "confidence": 0.9,
                },
                "state": [], "execution": [],
            },
        })


def test_basis_action_semantics_are_owned_by_action_llm() -> None:
    decision = ActionDecision.model_validate({
            "message_id": "m1",
            "participation": {
                "necessity": "required", "timing": "now",
                "basis": "cross_role_blocker", "human_coverage": "none",
                "presentation": "quiet_suggestion",
                "preferred_actions": ["suggest_agent_task"],
                "work_delta_indexes": [0], "silence_risk": "high",
                "interruption_cost": "low", "confidence": 0.9,
            },
            "proposals": {
                "interaction": {
                    "action": "suggest_agent_task",
                    "timing_basis": "mature_unowned_work",
                    "target_scope": "group",
                    "source_delta_indexes": [0],
                    "target_agent_refs": ["协作助手"],
                    "evidence_message_ids": ["m1"],
                    "reason_code": "handoff_ready",
                    "message_draft": "建议由协作助手承接。",
                    "confidence": 0.9,
                },
                "state": [], "execution": [],
            },
        })
    assert decision.proposals.interaction is not None
    assert decision.proposals.interaction.action == "suggest_agent_task"


def test_deferred_basis_semantics_are_owned_by_action_llm() -> None:
    decision = ActionDecision.model_validate({
            "message_id": "m1",
            "participation": {
                "necessity": "required", "timing": "defer",
                "basis": "no_added_value", "human_coverage": "none",
                "presentation": "none",
                "preferred_actions": ["notify_coordination"],
                "work_delta_indexes": [], "silence_risk": "high",
                "interruption_cost": "low", "confidence": 0.9,
            },
            "proposals": ActionProposalSet().model_dump(mode="json"),
        })
    assert decision.proposals.interaction is None
    assert decision.participation.timing == "defer"


def test_explicit_recommendation_request_can_use_explicit_request_basis() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "explicit_request", "human_coverage": "none",
            "presentation": "quiet_suggestion",
            "preferred_actions": ["suggest_agent_task"],
            "work_delta_indexes": [0], "silence_risk": "medium",
            "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "用户要求推荐可承接的 Agent。",
            "confidence": 0.9,
        },
        "proposals": {
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "explicit_agent_recommendation_request",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "evidence_message_ids": ["m1"],
                "reason_code": "matching_agent", "message_draft": "建议承接。",
                "confidence": 0.9,
            },
            "state": [], "execution": [],
        },
    })

    validate_action_grounding(decision, observation)


def test_realtime_query_cannot_be_answered_from_model_memory() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    observation = base.model_copy(update={
        "message_acts": [base.message_acts[0].model_copy(update={
            "act_type": "question",
            "semantic_kind": "realtime_query",
        })],
        "task_deltas": [],
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "answerable_question", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "用户询问当前天气。", "confidence": 0.9,
        },
        "interaction": {
            "action": "direct_answer", "timing_basis": "explicit_user_question",
            "target_scope": "group", "source_delta_indexes": [],
            "evidence_message_ids": ["m1"], "reason_code": "weather_now",
            "message_draft": "现在天气晴朗。", "confidence": 0.9,
        },
        "execution": [],
    })

    with pytest.raises(ValueError, match="requires_live_tool_or_agent"):
        validate_action_grounding(decision, observation)

    lifecycle = observation.model_copy(update={
        "execution_followup": "status_query",
    })
    validate_action_grounding(decision, lifecycle, action_payload={
        "trusted_action_facts": {
            "execution_envelopes": [{
                "agent_task_id": "agt-1", "status": "running",
            }],
        },
    })


def test_permission_only_delta_cannot_be_dispatched() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    observation = base.model_copy(update={
        "task_deltas": [base.task_deltas[0].model_copy(update={
            "execution_commitment": "approver_confirmation",
            "execution_triggers": ["approval_only"],
            "execution_trigger": "approval_only",
            "execution_directive": "permission_only",
        })],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "explicit_request", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "负责人确认任务字段。", "confidence": 0.9,
        },
        "interaction": None,
        "execution": [{
            "proposal_id": "dispatch-1", "action": "dispatch_agent",
            "source_delta_indexes": [0], "target_agent_refs": ["报告助手"],
            "effect_level": "internal_reversible", "instruction": None,
            "evidence_message_ids": ["m1"], "reason_code": "task_confirmed",
            "confidence": 0.9,
        }],
    })

    with pytest.raises(ValueError, match="current or carried request"):
        validate_action_grounding(decision, observation)


def test_gm_direct_answer_cannot_replace_explicit_agent_invocation() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    observation = base.model_copy(update={
        "message_acts": [base.message_acts[0].model_copy(update={
            "semantic_kind": "one_shot_action",
            "durability": "immediate",
        })],
        "task_deltas": [],
        "proposals": ActionProposalSet(),
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "answerable_question", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "用户点名报告助手。", "confidence": 0.9,
        },
        "interaction": {
            "action": "direct_answer",
            "timing_basis": "explicit_user_question",
            "target_scope": "group", "source_delta_indexes": [],
            "evidence_message_ids": ["m1"], "reason_code": "answer_now",
            "message_draft": "由 GM 直接回答。", "confidence": 0.9,
        },
        "execution": [],
    })

    with pytest.raises(ValueError, match="cannot_replace_explicit_agent"):
        validate_action_grounding(decision, observation, action_payload={
            "trusted_action_facts": {
                "explicit_agent_refs": ["报告助手"],
                "gm_explicitly_addressed": False,
            },
        })


def test_same_work_agent_suggestion_is_protocol_idempotent() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    source = base.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *base.task_deltas[0].field_ops,
            base.task_deltas[0].field_ops[0].model_copy(update={
                "field": "deliverable",
                "value": "客户风险报告",
                "semantic_key": "deliverable",
            }),
        ],
    })
    observation = base.model_copy(update={
        "message_acts": [base.message_acts[0].model_copy(update={
            "act_type": "confirm",
        })],
        "task_deltas": [source],
    })
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "handoff_ready", "human_coverage": "none",
            "presentation": "quiet_suggestion",
            "preferred_actions": ["suggest_agent_task"],
            "work_delta_indexes": [0], "silence_risk": "medium",
            "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "工作已到交接节点且尚无人承接。",
            "confidence": 0.9,
        },
        "proposals": {
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "mature_unowned_work",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "evidence_message_ids": ["m1"],
                "reason_code": "handoff_ready", "message_draft": "建议承接。",
                "confidence": 0.9,
            },
            "state": [], "execution": [],
        },
    })
    delta = observation.task_deltas[0]
    source_ref = (
        f"{delta.link_type}:{delta.link_id}"
        if delta.link_type in {"candidate", "task"} and delta.link_id
        else f"intent:{delta.intent_key}"
    )

    with pytest.raises(ValueError, match="duplicate agent suggestion"):
        validate_action_grounding(
            decision,
            observation,
            allowed_evidence_message_ids={"m1"},
            recent_interventions=[{
                "action": "suggest_agent_task",
                "source_work_refs": [source_ref],
            }],
        )


def test_dispatched_work_cannot_be_suggested_again() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    observation = base.model_copy(update={
        "task_deltas": [base.task_deltas[0].model_copy(update={
            "execution_commitment": "approver_confirmation",
            "field_ops": [
                *base.task_deltas[0].field_ops,
                base.task_deltas[0].field_ops[0].model_copy(update={
                    "field": "deliverable", "value": "客户风险报告",
                    "semantic_key": "deliverable",
                }),
            ],
        })],
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "handoff_ready", "human_coverage": "none",
            "silence_risk": "low", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "工作已成熟。", "confidence": 0.9,
        },
        "interaction": {
            "action": "suggest_agent_task", "timing_basis": "mature_unowned_work",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": ["报告助手"], "evidence_message_ids": ["m1"],
            "reason_code": "handoff", "message_draft": "建议由报告助手承接。",
            "confidence": 0.9,
        },
        "execution": [],
    })

    with pytest.raises(ValueError, match="duplicate agent suggestion"):
        validate_action_grounding(
            decision, observation, allowed_evidence_message_ids={"m1"},
            recent_interventions=[{
                "action": "create_agent_task", "external_action": "dispatch_agent",
                "source_work_refs": ["intent:risk_report"],
                "agent_task_ids": ["agent-task-1"],
            }],
        )


def test_calendar_semantics_are_not_reimplemented_by_grounding() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    delta = base.task_deltas[0].model_copy(update={
        "task_kind": "calendar_change", "execution_trigger": "actual_reschedule",
        "field_ops": [
            base.task_deltas[0].field_ops[0],
            base.task_deltas[0].field_ops[0].model_copy(update={
                "field": "scope", "operation": "set",
                "value": "销售复盘从周五16:00改到周一10:30，人不变",
                "semantic_key": "calendar_scope",
            }),
        ],
    })
    observation = base.model_copy(update={"task_deltas": [delta]})
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "blocking_ambiguity", "human_coverage": "none",
            "silence_risk": "medium", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "需要重复确认日程参数。", "confidence": 0.9,
        },
        "interaction": {
            "action": "ask_clarification", "timing_basis": "blocking_clarification",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "calendar_missing", "message_draft": "请再确认时间。",
            "confidence": 0.9,
        },
        "execution": [],
    })

    validate_action_grounding(
        decision, observation, allowed_evidence_message_ids={"m1"},
    )


def test_same_work_and_need_group_intervention_is_protocol_idempotent() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={"proposals": ActionProposalSet()})
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "blocking_ambiguity", "human_coverage": "none",
            "silence_risk": "high", "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "同一工作的口径仍未裁决。", "confidence": 0.9,
        },
        "interaction": {
            "action": "notify_coordination",
            "timing_basis": "blocking_clarification",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "unresolved_conflict",
            "message_draft": "请有权负责人裁决口径。", "confidence": 0.9,
        },
        "execution": [],
    })

    with pytest.raises(ValueError, match="duplicate group intervention"):
        validate_action_grounding(
            decision,
            observation,
            allowed_evidence_message_ids={"m1"},
            recent_interventions=[{
                "external_action": "group_message",
                "participation_basis": "blocking_ambiguity",
                "source_work_refs": ["intent:risk_report"],
            }],
        )


def test_suggestion_maturity_is_owned_by_action_llm() -> None:
    from test_intent_v6_architecture import _observation

    base = _observation()
    source = base.task_deltas[0].model_copy(update={
        "formation_signal": "task_proposed",
        "execution_commitment": "request_only",
    })
    observation = base.model_copy(update={"task_deltas": [source]})
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": {
            "necessity": "beneficial", "timing": "now",
            "basis": "handoff_ready", "human_coverage": "none",
            "presentation": "quiet_suggestion",
            "preferred_actions": ["suggest_agent_task"],
            "work_delta_indexes": [0], "silence_risk": "low",
            "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "工作仍在收集范围。", "confidence": 0.8,
        },
        "proposals": {
            "interaction": {
                "action": "suggest_agent_task",
                "timing_basis": "mature_unowned_work",
                "target_scope": "group", "source_delta_indexes": [0],
                "target_agent_refs": ["报告助手"],
                "evidence_message_ids": ["m1"],
                "reason_code": "premature_handoff",
                "message_draft": "建议现在交给报告助手。", "confidence": 0.8,
            },
            "state": [], "execution": [],
        },
    })

    validate_action_grounding(decision, observation)


def test_conflict_intervention_is_not_forced_by_grounding() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={"proposals": ActionProposalSet()})
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": ParticipationAssessment().model_dump(mode="json"),
        "proposals": ActionProposalSet().model_dump(mode="json"),
    })
    validate_action_grounding(
        decision,
        observation,
        action_payload={
            "collaboration_context": {
                "linked_work_facts": [{"has_unresolved_conflicts": True}],
            },
            "trusted_action_facts": {
                "actor_has_decision_authority": False,
            },
            "recent_interventions": [],
        },
    )


def test_reference_ambiguity_action_is_owned_by_action_llm() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [],
        "context_links": [
            ContextLink(
                link_type="task", link_id="task-a", task_title="激活漏斗",
                relation="asks_about", reason_codes=["context_reference"],
                confidence=0.55,
            ),
            ContextLink(
                link_type="task", link_id="task-b", task_title="付费漏斗",
                relation="asks_about", reason_codes=["context_reference"],
                confidence=0.55,
            ),
        ],
        "proposals": ActionProposalSet(),
    })
    decision = ActionDecision.model_validate({
        "message_id": "m1",
        "participation": ParticipationAssessment().model_dump(mode="json"),
        "proposals": ActionProposalSet().model_dump(mode="json"),
    })

    validate_action_grounding(decision, observation)


def test_action_context_excludes_stale_readiness_projection() -> None:
    compact = compact_work_items([{
        "type": "task",
        "id": "task-1",
        "title": "周报",
        "deliverable": "一页周报",
        "dispatch_ready": False,
        "suggestion_ready": False,
        "readiness_score": 40,
        "missing_fields": ["deadline"],
    }])

    assert compact == [{
        "type": "task",
        "id": "task-1",
        "title": "周报",
        "deliverable": "一页周报",
    }]


def test_action_context_keeps_only_observation_linked_work() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-relevant",
        "work_relation": "same_work",
    })]
    compact = compact_work_items([
        {"type": "task", "id": "task-noise", "title": "旧工作"},
        {"type": "task", "id": "task-relevant", "title": "当前工作"},
    ], observation)

    assert compact == [{
        "type": "task",
        "id": "task-relevant",
        "title": "当前工作",
    }]


def test_action_context_retrieves_non_mutating_context_linked_work() -> None:
    from test_intent_v6_architecture import _observation

    observation = _observation().model_copy(update={
        "task_deltas": [],
        "context_links": [ContextLink(
            link_type="task",
            link_id="task-relevant",
            task_title="当前工作",
            relation="asks_about",
            reason_codes=["context_reference"],
            confidence=0.9,
        )],
    })
    work_items = [
        {"type": "task", "id": "task-noise", "title": "旧工作"},
        {
            "type": "task", "id": "task-relevant", "title": "当前工作",
            "execution_owner": "报告助手",
        },
    ]

    assert compact_work_items(work_items, observation) == [{
        "type": "task",
        "id": "task-relevant",
        "title": "当前工作",
        "execution_owner": "报告助手",
    }]
    collaboration = build_collaboration_context(
        observation, work_items, {},
    )
    assert collaboration["linked_work_facts"] == [{
        "type": "task",
        "id": "task-relevant",
        "title": "当前工作",
        "execution_owner": "报告助手",
    }]


def test_action_directory_keeps_bounded_identity_context() -> None:
    compact = compact_group_directory([
        {"id": "current", "name": "当前用户", "actorType": "human"},
        {"id": "other", "name": "其他成员", "actorType": "human"},
        {
            "id": "security-owner",
            "name": "安全负责人",
            "actorType": "human",
            "role": "security_owner",
            "decision_authority": True,
        },
        {
            "id": "agent-vendor",
            "displayName": "供应商接入统筹助手",
            "actorType": "agent",
            "metadata": {"capabilities": [{
                "id": "vendor_onboarding",
                "name": "跨部门接入任务分解与验收汇总",
            }]},
        },
    ], current_actor_refs=("current",))

    assert [item["id"] for item in compact] == [
        "current", "other", "security-owner", "agent-vendor",
    ]
    assert compact[3]["capabilities"] == [{
        "id": "vendor_onboarding",
        "name": "跨部门接入任务分解与验收汇总",
    }]


def test_action_context_exposes_trusted_authority_and_owned_work() -> None:
    from test_intent_v6_architecture import _context

    context = _context(
        author="李四",
        explicit_agent_refs=("报告助手",),
        group_members=(
            {"id": "human-owner", "name": "李四", "actorType": "human"},
            {
                "id": "agent-report",
                "name": "报告助手",
                "actorType": "agent",
                "capabilities": ["report_generation"],
            },
        ),
        work_items=({
            "type": "task",
            "id": "task-owned",
            "title": "周报",
            "created_by": "李四",
        },),
    )

    facts = trusted_action_facts(context)

    assert facts["actor_has_decision_authority"] is False
    assert facts["actor_owned_work_refs"] == ["task:task-owned"]
    assert facts["explicit_agent_refs"] == ["报告助手"]


def test_execution_owner_is_a_trusted_work_owner() -> None:
    from test_intent_v6_architecture import _context

    context = _context(
        author="李四",
        group_members=(
            {"id": "human-owner", "name": "李四", "actorType": "human"},
        ),
        work_items=({
            "type": "candidate",
            "id": "candidate-owned",
            "title": "周报",
            "created_by": "王五",
            "execution_owner": "李四",
        },),
    )

    facts = trusted_action_facts(context)

    assert facts["actor_owned_work_refs"] == ["candidate:candidate-owned"]


def test_action_context_exposes_only_recent_outward_interventions() -> None:
    compact = compact_recent_interventions([
        {
            "message_id": "m0",
            "action": "silence",
            "external_action": "none",
        },
        *[
            {
                "message_id": f"m{index}",
                "action": "suggest_agent_task",
                "external_action": "suggest_agent",
                "message_draft": f"建议 {index}",
            }
            for index in range(1, 6)
        ],
    ], limit=3)

    assert [item["message_id"] for item in compact] == ["m3", "m4", "m5"]
    assert all(item["external_action"] == "suggest_agent" for item in compact)


def test_action_context_keeps_read_only_agent_invocation() -> None:
    compact = compact_recent_interventions([{
        "message_id": "m1",
        "action": "execute_agent",
        "external_action": "none",
        "execution_kind": "one_shot",
        "agent_task_ids": ["agent-task-1"],
    }])

    assert compact == [{
        "message_id": "m1",
        "action": "execute_agent",
        "external_action": "none",
        "execution_kind": "one_shot",
        "agent_task_ids": ["agent-task-1"],
    }]
