from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.action_protocol.state_compiler import derive_state_proposals
from gmagent.domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    ObservedTaskDelta,
    ParticipationAssessment,
    SemanticObservation,
    StateProposal,
    WorkReadinessAssessment,
)
from gmagent.engine import active_intent_pipeline_version
from gmagent.intent_shared.directory_projection import project_directory
from gmagent.intent_v65.contracts import V65_INTENT_OUTPUT_SCHEMA
from gmagent.intent_v65.action_grounding import validate_action_grounding
from gmagent.intent_v65.action_active_execution_consistency import (
    validate_active_execution_suggestion,
)
from gmagent.intent_v65.action_arbitration_gate import (
    action_arbitration_reason,
)
from gmagent.intent_v65.action_context import trusted_action_facts
from gmagent.intent_v65.action_revision_schema import scoped_revision_schema
from gmagent.intent_v65.action_revision_v65 import needs_action_revision
from gmagent.intent_v65.action_repeat_consistency import (
    validate_repeated_interaction,
)
from gmagent.intent_v65.action_readiness_consistency import (
    validate_readiness_evidence,
)
from gmagent.intent_v65.action_execution_coverage import (
    has_structured_human_executor,
)
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_wire_normalizer import normalize_action_wire_shape
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.action_start_consistency import validate_ready_start_coverage
from gmagent.intent_v65.action_timing_consistency import (
    validate_collaboration_timing,
)
from gmagent.intent_v65.parser import parse_v65_output
from gmagent.intent_v65.prompt import V65_INTENT_INSTRUCTIONS
from gmagent.intent_v65.semantic_schema_scope import scoped_semantic_schema
from gmagent.intent_v65.semantic_identity_recovery import (
    identity_options,
    recovery_payload,
)
from gmagent.schema import MessageAct, UserExecutionPlan, UserPlanSubtask
from gmagent.task_delta_contract import TaskFieldOperation


def test_v65_observation_contract_contains_facts_but_no_actions() -> None:
    Draft202012Validator.check_schema(V65_INTENT_OUTPUT_SCHEMA)
    serialized = json.dumps(V65_INTENT_OUTPUT_SCHEMA, ensure_ascii=False)
    assert V65_INTENT_OUTPUT_SCHEMA["properties"]["schema_version"]["enum"] == ["6.5"]
    for forbidden in (
        '"participation"', '"work_readiness"', '"interaction"',
        '"state"', '"execution"', '"execution_directive"',
    ):
        assert forbidden not in serialized
    operation = V65_INTENT_OUTPUT_SCHEMA["properties"]["message_results"][
        "items"
    ]["properties"]["task_deltas"]["items"]["properties"]["field_ops"][
        "items"
    ]
    role_fields = {
        value
        for variant in operation["anyOf"]
        for value in variant["properties"]["field"]["enum"]
    }
    assert {
        "accountable_owner", "execution_owner", "reviewers", "approvers",
        "delivery_recipients",
    }.issubset(role_fields)


def test_v65_prompt_keeps_approval_and_start_evidence_independent() -> None:
    assert "就这样推进：先通知客户" in V65_INTENT_INSTRUCTIONS
    assert "commitment_evidence 必须包含 explicit_start_request" in (
        V65_INTENT_INSTRUCTIONS
    )


def test_v65_prompt_defines_independently_cancellable_work_boundary() -> None:
    assert "能否被单独承接、审核、阻塞或撤销" in V65_INTENT_INSTRUCTIONS
    assert "事故处置/客户说明" in V65_INTENT_INSTRUCTIONS
    assert "必须单独建 child_work/independent_work" in V65_INTENT_INSTRUCTIONS
    assert "只有同一方案仍准备在依赖满足后恢复，才 block" in (
        V65_INTENT_INSTRUCTIONS
    )
    assert "泛称“数据 Agent/测试 Agent”" in V65_INTENT_INSTRUCTIONS
    assert "一句中的互斥方案也分开" in V65_INTENT_INSTRUCTIONS


def test_action_gate_skips_plain_provisional_candidate() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "formation_signal": "task_proposed",
        "commitment_evidence": ("deadline_only",),
        "execution_commitment": "request_only",
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})

    assert action_arbitration_reason(observation) is None


def test_action_gate_keeps_confirmed_and_one_shot_work() -> None:
    assert action_arbitration_reason(_observation()) == "formation_decision"
    one_shot = SemanticObservation(
        message_id="m-question",
        message_acts=(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            durability="immediate",
            evidence_message_ids=["m-question"],
        ),),
    )

    assert action_arbitration_reason(one_shot) == "one_shot_or_coordination_act"


def test_action_gate_keeps_incomplete_scheduled_service_request() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "formation_signal": "task_proposed",
        "commitment_evidence": ("approval_only",),
        "execution_commitment": "request_only",
    })
    observation = original.model_copy(update={
        "message_acts": (MessageAct(
            act_type="request",
            semantic_kind="scheduled_action",
            requested_service="work_execution",
            durability="scheduled",
            evidence_message_ids=[original.message_id],
        ),),
        "task_deltas": (delta,),
    })

    assert action_arbitration_reason(observation) == "scheduled_service_request"


def test_action_gate_lets_arbiter_audit_confirmed_human_coverage() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "event_type": "unblock",
        "commitment_evidence": ("approval_only",),
        "field_ops": tuple(
            item.model_copy(update={"value": "张三"})
            if item.field == "execution_owner" else item
            for item in original.task_deltas[0].field_ops
        ),
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{"id": "u1", "name": "张三", "actor_type": "human"}],
        "collaboration_context": {"current_exclusive_changes": []},
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_action_gate_keeps_explicit_agent_service_despite_human_owner() -> None:
    original = _observation()
    act = original.message_acts[0].model_copy(update={
        "requested_service": "agent_recommendation",
    })
    observation = original.model_copy(update={"message_acts": (act,)})
    payload = {
        "group_directory": [{"id": "u1", "name": "张三", "actor_type": "human"}],
        "collaboration_context": {"current_exclusive_changes": []},
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_action_gate_lets_arbiter_audit_human_only_state_formation() -> None:
    payload = {
        "group_directory": [{"id": "u1", "name": "张三", "actor_type": "human"}],
        "trusted_action_facts": {
            "gm_explicitly_addressed": False,
            "active_execution_work_refs": [],
            "actor_has_decision_authority": True,
        },
        "collaboration_context": {
            "current_exclusive_changes": [{"field": "scope"}],
            "coverage_facts": {},
        },
        "open_participation_obligations": [],
    }

    assert action_arbitration_reason(
        _observation(), action_payload=payload,
    ) == "formation_decision"


def test_action_gate_keeps_untrusted_human_only_exclusive_change() -> None:
    payload = {
        "group_directory": [{"id": "u1", "name": "张三", "actor_type": "human"}],
        "trusted_action_facts": {
            "gm_explicitly_addressed": False,
            "active_execution_work_refs": [],
            "actor_has_decision_authority": False,
        },
        "collaboration_context": {
            "current_exclusive_changes": [{"field": "deadline"}],
            "coverage_facts": {},
        },
        "open_participation_obligations": [],
    }

    assert action_arbitration_reason(
        _observation(), action_payload=payload,
    ) == "formation_decision"


def test_action_gate_keeps_gm_addressed_human_only_request() -> None:
    payload = {
        "group_directory": [{"id": "u1", "name": "张三", "actor_type": "human"}],
        "trusted_action_facts": {
            "gm_explicitly_addressed": True,
            "active_execution_work_refs": [],
        },
        "collaboration_context": {
            "current_exclusive_changes": [], "coverage_facts": {},
        },
        "open_participation_obligations": [],
    }

    assert action_arbitration_reason(
        _observation(), action_payload=payload,
    ) == "formation_decision"


def test_ambiguous_human_question_does_not_force_visible_interaction() -> None:
    observation = SemanticObservation(
        message_id="m-question",
        message_acts=(MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            durability="immediate",
            evidence_message_ids=["m-question"],
        ),),
        context_links=(
            {
                "link_type": "task", "link_id": "task-1",
                "task_title": "活动名单", "relation": "asks_about",
                "reason_codes": ["scope"], "confidence": 0.7,
            },
            {
                "link_type": "task", "link_id": "task-2",
                "task_title": "销售复盘", "relation": "asks_about",
                "reason_codes": ["scope"], "confidence": 0.6,
            },
        ),
    )
    schema = scoped_action_schema(observation, {
        "group_directory": [], "trusted_action_facts": {},
    })

    assert {"object", "null"} == {
        variant["type"]
        for variant in schema["properties"]["interaction"]["anyOf"]
    }


def test_action_prompt_distinguishes_ambiguous_mutation_from_human_question() -> None:
    from gmagent.intent_v65.action_arbiter_prompt_v65 import (
        ACTION_ARBITER_V65_INSTRUCTIONS,
    )

    assert "那个再加一个按地区切片" in ACTION_ARBITER_V65_INSTRUCTIONS
    assert "全量还是本城，投诉用户排不排" in ACTION_ARBITER_V65_INSTRUCTIONS
    assert "ask_clarification 只问目标是哪一项" in (
        ACTION_ARBITER_V65_INSTRUCTIONS
    )
    assert "执行者覆盖的是产出" in ACTION_ARBITER_V65_INSTRUCTIONS
    assert "error_code" in ACTION_ARBITER_V65_INSTRUCTIONS
    assert "required_closed_shape" in ACTION_ARBITER_V65_INSTRUCTIONS
    assert "action_ready_authorized_start_requires_execution" in (
        ACTION_ARBITER_V65_INSTRUCTIONS
    )
    assert "invoke_agent 只服务没有 TaskDelta" in (
        ACTION_ARBITER_V65_INSTRUCTIONS
    )


def test_repeated_mature_work_suggestion_is_rejected_by_lineage() -> None:
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "actionable",
            }),
        ),
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="suggest_agent_task",
            purpose="confirm_execution",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("a1",),
            evidence_message_ids=("m1",),
            reason_code="mature_work",
            message_draft="是否交给报告助手执行？",
            confidence=0.9,
        )),
    })
    payload = {"recent_interventions": [{
        "interaction_action": "suggest_agent_task",
        "source_work_refs": ["work:risk_report"],
    }]}

    import pytest
    with pytest.raises(
        ValueError, match="action_repeated_mature_work_suggestion",
    ):
        validate_repeated_interaction(decision, _observation(), payload)


def test_executing_collaboration_state_requires_typed_executor() -> None:
    observation = _observation()
    observation = observation.model_copy(update={
        "task_deltas": (
            observation.task_deltas[0].model_copy(update={
                "field_ops": tuple(
                    item for item in observation.task_deltas[0].field_ops
                    if item.field != "execution_owner"
                ),
            }),
        ),
    })
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "executing",
            }),
        ),
        "proposals": ActionProposalSet(),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_executing_state_requires_typed_execution_coverage",
    ):
        validate_readiness_evidence(decision, observation, {
            "trusted_action_facts": {
                "active_execution_work_refs": ["work:another_intent"],
            },
        })


def test_uncovered_integration_is_not_covered_by_historical_human_owner() -> None:
    from gmagent.intent_v65.action_execution_coverage import (
        has_structured_human_executor,
    )

    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-1",
        "work_relation": "same_work",
        "delivery_coverage": "integration_uncovered",
        "field_ops": (),
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{
            "id": "u1", "name": "张三", "actor_type": "human",
        }],
        "work_items": [{
            "type": "candidate", "id": "candidate-1", "owner": "张三",
        }],
    }

    assert not has_structured_human_executor(0, observation, payload)


def test_executing_collaboration_state_accepts_exact_active_lineage() -> None:
    observation = _observation()
    observation = observation.model_copy(update={
        "task_deltas": (
            observation.task_deltas[0].model_copy(update={
                "field_ops": tuple(
                    item for item in observation.task_deltas[0].field_ops
                    if item.field != "execution_owner"
                ),
            }),
        ),
    })
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "executing",
            }),
        ),
        "proposals": ActionProposalSet(),
    })

    validate_readiness_evidence(decision, observation, {
        "trusted_action_facts": {
            "active_execution_work_refs": ["work:risk_report"],
        },
    })


def test_action_schema_keeps_executing_for_per_delta_semantic_validation() -> None:
    observation = _observation()
    observation = observation.model_copy(update={
        "task_deltas": (
            observation.task_deltas[0].model_copy(update={
                "field_ops": tuple(
                    item for item in observation.task_deltas[0].field_ops
                    if item.field != "execution_owner"
                ),
            }),
        ),
    })
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["work:another_intent"],
        },
    })
    states = schema["properties"]["work_readiness"]["items"][
        "properties"
    ]["collaboration_state"]["enum"]

    assert "executing" in states


def test_v65_compiles_explicit_state_and_execution_without_rewriting() -> None:
    observation = _observation()
    decision = _decision()
    context = ValidationContext(
        message_id="m1",
        group_id="g1",
        author="张三",
        formation_policy="auto_authorized",
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {
                "id": "a1", "name": "报告助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "report_writing"}]},
            },
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert plan.status == "ACCEPT"
    assert plan.state_actions == decision.proposals.state
    assert plan.execution_actions == decision.proposals.execution


def test_v65_projects_state_once_from_delta_when_provider_omits_state() -> None:
    observation = _observation()
    decision = _decision().model_copy(update={
        "proposals": _decision().proposals.model_copy(update={"state": ()}),
    })
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {"id": "a1", "name": "报告助手", "actorType": "agent"},
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert [item.action for item in plan.state_actions] == ["form_task"]
    assert decision.proposals.state == ()


def test_v65_rejected_candidate_projects_one_terminal_lifecycle_action() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-unsafe",
        "work_relation": "same_work",
        "formation_signal": "task_rejected",
        "execution_commitment": "cancellation",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        work_items=({
            "type": "candidate", "id": "candidate-unsafe",
            "title": "有风险的独立方案", "status": "pending",
        },),
    )

    proposals = derive_state_proposals(observation, context)

    assert [item.action for item in proposals] == ["cancel_task"]


def test_v65_action_schema_has_no_duplicate_state_decision_and_bounds_indexes() -> None:
    schema = scoped_action_schema(SemanticObservation(message_id="instant"), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
    })
    Draft202012Validator.check_schema(schema)
    assert "state" not in schema["properties"]
    assert schema["properties"]["work_readiness"]["maxItems"] == 0
    assert schema["properties"]["interaction"]["anyOf"][0]["properties"][
        "source_delta_indexes"
    ]["maxItems"] == 0
    durable_schema = scoped_action_schema(_observation(), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
    })
    variants = durable_schema["properties"]["execution"]["items"]["anyOf"]
    durable = next(
        item for item in variants
        if "dispatch_agent" in item["properties"]["action"]["enum"]
    )
    assert durable["properties"]["instruction"] == {"type": "null"}


def test_semantic_schema_only_exposes_runtime_owned_work_ids() -> None:
    empty = scoped_semantic_schema({"work_items": []})
    Draft202012Validator.check_schema(empty)
    observation = empty["properties"]["message_results"]["items"]
    delta = observation["properties"]["task_deltas"]["items"]["properties"]
    assert delta["link_type"]["enum"] == ["new_intent"]
    assert delta["link_id"]["enum"] == [None]
    assert delta["event_type"]["enum"] == ["create"]
    assert observation["properties"]["context_links"]["maxItems"] == 0

    scoped = scoped_semantic_schema({"work_items": [
        {"type": "candidate", "id": "candidate-1"},
        {"type": "task", "id": "task-1"},
        {"type": "goal", "id": "goal-1"},
    ]})
    Draft202012Validator.check_schema(scoped)
    observation = scoped["properties"]["message_results"]["items"]
    delta = observation["properties"]["task_deltas"]["items"]["properties"]
    assert delta["link_id"]["enum"] == [None, "candidate-1", "task-1"]
    context_id = observation["properties"]["context_links"]["items"][
        "properties"
    ]["link_id"]["enum"]
    assert context_id == ["goal-1", "candidate-1", "task-1"]

    invalid = _observation().model_dump(mode="json")
    invalid["task_deltas"][0]["link_type"] = "task"
    invalid["task_deltas"][0]["link_id"] = "candidate-1"
    import pytest
    with pytest.raises(ValueError, match="semantic_provider_schema_mismatch"):
        validate_schema_data(
            invalid,
            scoped["properties"]["message_results"]["items"],
            error_prefix="semantic_provider_schema_mismatch",
        )


def test_semantic_schema_accepts_identity_from_active_work_index() -> None:
    scoped = scoped_semantic_schema({
        "work_items": [{"type": "candidate", "id": "candidate-top"}],
        "active_work_index": [
            {"type": "candidate", "id": "candidate-index"},
            {"type": "task", "id": "task-index"},
        ],
    })
    delta = scoped["properties"]["message_results"]["items"]["properties"][
        "task_deltas"
    ]["items"]["properties"]

    assert delta["link_id"]["enum"] == [
        None, "candidate-top", "candidate-index", "task-index",
    ]


def test_semantic_schema_rejects_two_current_values_for_one_scalar() -> None:
    schema = scoped_semantic_schema({"work_items": []})
    observation = _observation().model_dump(mode="json")
    observation["task_deltas"][0]["field_ops"].append({
        **observation["task_deltas"][0]["field_ops"][1],
        "value": "第二份独立交付物",
        "semantic_key": "deliverable:second",
    })

    import pytest
    with pytest.raises(ValueError, match="semantic_provider_schema_mismatch"):
        validate_schema_data(
            observation,
            schema["properties"]["message_results"]["items"],
            error_prefix="semantic_provider_schema_mismatch",
        )


def test_direct_agent_rejection_revision_requires_authorization_request() -> None:
    schema = scoped_revision_schema(_observation(), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": ["a1"]},
        "rejected_verdicts": [{
            "proposal_kind": "execution",
            "action": "dispatch_agent",
            "violations": [{
                "code": "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
            }],
        }],
    })
    Draft202012Validator.check_schema(schema)
    actions = {
        action
        for variant in schema["properties"]["execution"]["items"]["anyOf"]
        for action in variant["properties"]["action"]["enum"]
    }
    assert "dispatch_agent" not in actions
    assert "decompose_task" in actions
    interactions = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["action"]["enum"]
    assert interactions == ["request_authorization"]
    assert schema["properties"]["execution"]["maxItems"] == 0
    participation = schema["properties"]["participation"]["properties"]
    assert participation["disposition"]["enum"] == ["act_now"]
    assert participation["basis"]["enum"] == ["explicit_request"]


def test_action_schema_only_offers_authorization_for_direct_agent_or_gm_request() -> None:
    schema = scoped_action_schema(_observation(), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": [],
            "gm_explicitly_addressed": False,
        },
    })
    actions = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["action"]["enum"]
    execution_actions = {
        action
        for variant in schema["properties"]["execution"]["items"]["anyOf"]
        for action in variant["properties"]["action"]["enum"]
    }
    assert "request_authorization" not in actions
    assert "request_approval" not in execution_actions
    assert "suggest_agent_task" in actions
    assert "propose_execution_plan" not in actions


def test_v7_action_schema_hides_autonomous_suggestion_during_human_integration() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "task_fact_authority": "native_v7",
        "delivery_coverage": "integration_uncovered",
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})

    actions = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
    })["properties"]["interaction"]["anyOf"][0]["properties"][
        "action"
    ]["enum"]

    assert "suggest_agent_task" not in actions


def test_v7_action_schema_offers_autonomous_suggestion_for_uncovered_work() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "task_fact_authority": "native_v7",
        "delivery_coverage": "uncovered",
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})

    actions = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
    })["properties"]["interaction"]["anyOf"][0]["properties"][
        "action"
    ]["enum"]

    assert "suggest_agent_task" in actions


def test_v7_action_schema_keeps_explicit_agent_recommendation() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "task_fact_authority": "native_v7",
        "delivery_coverage": "integration_uncovered",
    })
    act = original.message_acts[0].model_copy(update={
        "requested_service": "agent_recommendation",
    })
    observation = original.model_copy(update={
        "message_acts": (act,), "task_deltas": (delta,),
    })

    actions = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
    })["properties"]["interaction"]["anyOf"][0]["properties"][
        "action"
    ]["enum"]

    assert "suggest_agent_task" in actions


def test_uncovered_blocker_evidence_does_not_rule_force_interaction() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "block", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {},
        "semantic_observation": observation.model_dump(mode="json"),
        "collaboration_context": {"coverage_facts": {
            "current_message_only_reports_uncovered_block": True,
            "current_block_has_committed_resolver": False,
        }},
        "recent_interventions": [],
    })

    actions = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["action"]["enum"]
    assert {"notify_coordination", "risk_reminder"}.issubset(actions)
    assert schema["properties"]["interaction"]["anyOf"][1]["type"] == "null"


def test_protected_change_evidence_does_not_rule_force_interaction() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "deadline_change", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "formation_signal": "task_proposed",
        "field_ops": [_op("deadline", "supersede", "周四", "deadline")],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "actor_has_decision_authority": False,
            "actor_owned_work_refs": [],
        },
        "semantic_observation": observation.model_dump(mode="json"),
        "collaboration_context": {
            "authority_facts": {
                "actor_has_decision_authority": False,
                "actor_owned_work_refs": [],
            },
            "current_exclusive_changes": [{
                "delta_index": 0, "work_ref": "candidate:candidate-1",
                "event_type": "deadline_change", "field": "deadline",
                "operation": "supersede", "persisted_value": "周五",
                "proposed_value": "周四",
            }],
        },
        "recent_interventions": [],
    }

    schema = scoped_action_schema(observation, payload)

    interaction = schema["properties"]["interaction"]["anyOf"][0]
    assert {"ask_clarification", "notify_coordination"}.issubset(
        interaction["properties"]["action"]["enum"]
    )
    assert schema["properties"]["interaction"]["anyOf"][1]["type"] == "null"


def test_deadline_change_evidence_does_not_rule_force_interaction() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "deadline_change", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "formation_signal": "task_proposed",
        "field_ops": [_op("deadline", "set", "周四", "deadline")],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "actor_has_decision_authority": False,
            "actor_owned_work_refs": [],
        },
        "semantic_observation": observation.model_dump(mode="json"),
        "collaboration_context": {
            "authority_facts": {
                "actor_has_decision_authority": False,
                "actor_owned_work_refs": [],
            },
            "current_exclusive_changes": [{
                "delta_index": 0, "work_ref": "candidate:candidate-1",
                "event_type": "deadline_change", "field": "deadline",
                "operation": "set", "persisted_value": "周五",
                "proposed_value": "周四",
            }],
        },
        "recent_interventions": [],
    }

    schema = scoped_action_schema(observation, payload)

    interaction = schema["properties"]["interaction"]["anyOf"][0]
    assert {"ask_clarification", "notify_coordination"}.issubset(
        interaction["properties"]["action"]["enum"]
    )
    assert schema["properties"]["interaction"]["anyOf"][1]["type"] == "null"


def test_progress_eta_does_not_become_a_protected_change_conflict() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "formation_signal": "task_proposed",
        "field_ops": [_op("deadline", "set", "周五下班前", "deadline")],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "actor_has_decision_authority": False,
            "actor_owned_work_refs": [],
        },
        "semantic_observation": observation.model_dump(mode="json"),
        "collaboration_context": {
            "authority_facts": {
                "actor_has_decision_authority": False,
                "actor_owned_work_refs": [],
            },
            "current_exclusive_changes": [{
                "delta_index": 0, "work_ref": "candidate:candidate-1",
                "event_type": "update", "field": "deadline",
                "operation": "set", "persisted_value": "周五18:00",
                "proposed_value": "周五下班前",
            }],
        },
        "recent_interventions": [],
    }

    schema = scoped_action_schema(observation, payload)

    assert "execution" not in schema["properties"] or (
        schema["properties"]["execution"].get("maxItems") != 0
    )
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    assert set(interaction["properties"]["action"]["enum"]) != {
        "ask_clarification", "notify_coordination",
    }


def test_non_owner_cannot_overwrite_candidate_deadline() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "deadline_change", "link_type": "candidate",
        "link_id": "candidate-1", "work_relation": "same_work",
        "formation_signal": "task_proposed",
        "field_ops": [_op("deadline", "supersede", "周四", "deadline")],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    context = ValidationContext(
        message_id="m1", group_id="g1", author="成员乙",
        formation_policy="auto_authorized",
        work_items=({
            "type": "candidate", "id": "candidate-1", "owner": "成员甲",
            "deadline": "周五",
        },),
        group_members=(
            {"id": "u1", "name": "成员甲", "actorType": "human"},
            {"id": "u2", "name": "成员乙", "actorType": "human"},
        ),
    )

    plan = compile_action_plan(observation, context, decision=ActionDecision(
        message_id="m1", proposals=ActionProposalSet(),
    ))

    assert plan.state_actions == ()
    assert "WORK_MUTATION_REQUIRES_AUTHORITY" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }


def test_rejected_autonomous_dispatch_revision_requires_safe_suggestion() -> None:
    observation = _observation()
    schema = scoped_revision_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
        "semantic_observation": observation.model_dump(mode="json"),
        "current_action_decision": _decision().model_dump(mode="json"),
        "rejected_verdicts": [{
            "proposal_kind": "execution", "action": "dispatch_agent",
            "resolved_agent_refs": ["a1"],
            "violations": [{
                "code": "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
            }],
        }],
    })

    interaction = schema["properties"]["interaction"]["anyOf"][0]
    assert interaction["properties"]["action"]["enum"] == [
        "suggest_agent_task",
    ]
    assert interaction["properties"]["target_agent_refs"]["items"][
        "enum"
    ] == ["a1"]
    assert schema["properties"]["execution"]["maxItems"] == 0


def test_v7_revision_cannot_reintroduce_forbidden_agent_suggestion() -> None:
    original = _observation()
    delta = original.task_deltas[0].model_copy(update={
        "task_fact_authority": "native_v7",
        "delivery_coverage": "integration_uncovered",
    })
    observation = original.model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="rejected-dispatch",
            action="dispatch_agent",
            source_delta_indexes=(0,),
            target_agent_refs=("a1",),
            effect_level="internal_reversible",
            evidence_message_ids=("m1",),
            reason_code="premature_dispatch",
            confidence=0.9,
        ),)),
    })
    schema = scoped_revision_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
        "semantic_observation": observation.model_dump(mode="json"),
        "current_action_decision": decision.model_dump(mode="json"),
        "rejected_verdicts": [{
            "proposal_kind": "execution", "action": "dispatch_agent",
            "resolved_agent_refs": ["a1"],
            "violations": [{
                "code": "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
            }],
        }],
    })

    actions = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["action"]["enum"]
    execution_actions = {
        action
        for variant in schema["properties"]["execution"]["items"]["anyOf"]
        for action in variant["properties"]["action"]["enum"]
    }
    assert "suggest_agent_task" not in actions
    assert "dispatch_agent" not in execution_actions


def test_ready_explicit_start_without_owner_cannot_silently_drop_effect() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "field_ops": tuple(
            item for item in _observation().task_deltas[0].field_ops
            if item.field not in {
                "owner", "accountable_owner", "execution_owner",
            }
        ),
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "participation": ParticipationAssessment(
            necessity="none", timing="not_applicable",
            basis="no_added_value", human_coverage="in_progress",
            presentation="none", confidence=0.9,
        ),
        "proposals": ActionProposalSet(),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_ready_explicit_start_without_owner_requires_effect",
    ):
        validate_ready_start_coverage(decision, observation, {
            "work_items": [], "recent_interventions": [],
        })


def test_ready_start_assigned_to_known_human_needs_no_gm_effect() -> None:
    delta = _observation().task_deltas[0]
    observation = _observation().model_copy(update={
        "task_deltas": (delta.model_copy(update={
            "field_ops": [
                operation.model_copy(update={"value": "SRE-方"})
                if operation.field == "execution_owner" else operation
                for operation in delta.field_ops
            ],
        }),),
    })
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "executing",
            }),
        ),
        "proposals": ActionProposalSet(),
    })

    validate_ready_start_coverage(decision, observation, {
        "work_items": [], "recent_interventions": [],
        "group_directory": [
            {"id": "u-sre", "name": "SRE-方", "actor_type": "human"},
            {"id": "a1", "name": "报告助手", "actor_type": "agent"},
        ],
        "trusted_action_facts": {"actor_has_decision_authority": True},
    })


def test_existing_owner_does_not_hide_ready_started_integration() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "participation": ParticipationAssessment(
            necessity="none", timing="not_applicable",
            basis="no_added_value", human_coverage="none",
            presentation="none", confidence=0.9,
        ),
        "proposals": ActionProposalSet(),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_ready_explicit_start_without_owner_requires_effect",
    ):
        validate_ready_start_coverage(decision, observation, {
            "work_items": [{
                "type": "task", "id": "task-1",
                "execution_owner": "数据同事",
            }],
            "recent_interventions": [],
        })


def test_one_execution_cannot_hide_an_uncovered_started_delta() -> None:
    first = _observation().task_deltas[0].model_copy(update={
        "field_ops": tuple(
            item for item in _observation().task_deltas[0].field_ops
            if item.field not in {
                "owner", "accountable_owner", "execution_owner",
            }
        ),
    })
    second = first.model_copy(update={"intent_key": "second-work"})
    observation = _observation().model_copy(update={
        "task_deltas": (first, second),
    })
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0],
            _decision().work_readiness[0].model_copy(update={
                "source_delta_index": 1,
            }),
        ),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_ready_explicit_start_without_owner_requires_effect",
    ):
        validate_ready_start_coverage(decision, observation, {
            "work_items": [], "recent_interventions": [],
        })


def test_authorized_ready_start_cannot_degrade_to_coordination_only() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "field_ops": [
            item for item in _observation().task_deltas[0].field_ops
            if item.field not in {
                "owner", "accountable_owner", "execution_owner",
            }
        ],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="notify_coordination", timing_basis="blocking_clarification",
            target_scope="group", source_delta_indexes=(0,),
            evidence_message_ids=("m1",), reason_code="unowned_integration",
            message_draft="请确认由谁收口。", confidence=0.9,
        )),
    })

    import pytest
    with pytest.raises(
        ValueError, match="action_ready_authorized_start_requires_execution",
    ):
        validate_ready_start_coverage(decision, observation, {
            "work_items": [], "recent_interventions": [],
            "group_directory": [{"id": "a1", "actor_type": "agent"}],
            "trusted_action_facts": {"actor_has_decision_authority": True},
        })


def test_graph_approval_revision_can_emit_visible_plan_confirmation() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "field_ops": [
            item for item in _observation().task_deltas[0].field_ops
            if item.field not in {"owner", "accountable_owner", "execution_owner"}
        ],
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="propose_execution_plan", purpose="preview_execution_plan",
            timing_basis="explicit_agent_handoff_confirmation",
            target_scope="group", source_delta_indexes=(0,),
            target_agent_refs=("a1",), evidence_message_ids=("m1",),
            reason_code="graph_requires_confirmation",
            message_draft="执行图已就绪，请有权者确认。", confidence=0.9,
        )),
    })

    validate_ready_start_coverage(decision, observation, {
        "work_items": [], "recent_interventions": [],
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {"actor_has_decision_authority": True},
        "rejected_verdicts": [{"violations": [{
            "code": "GRAPH_DISPATCH_REQUIRES_APPROVAL",
        }]}],
    })


def test_action_retry_context_exposes_finite_legal_affordances() -> None:
    from gmagent.intent_v65.action_retry_context import with_action_retry_context

    schema = scoped_action_schema(_observation(), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": [], "gm_explicitly_addressed": True,
        },
    })
    payload = {"semantic_observation": _observation().model_dump(mode="json")}
    repaired = with_action_retry_context(
        payload,
        ValueError("action_actionable_state_requires_action"),
        2,
        output_schema=schema,
    )

    context = repaired["action_repair_context"]
    assert context["error_code"] == "action_actionable_state_requires_action"
    assert context["delta_indexes"] == [0]
    assert context["start_evidence_delta_indexes"] == [0]
    assert context["executing_allowed_delta_indexes"] == [0]
    assert "suggest_agent_task" in context["legal_interaction_actions"]
    assert "dispatch_agent" in context["legal_execution_actions"]
    assert "structured_retry_feedback" in repaired


def test_action_retry_context_respects_empty_active_update_affordances() -> None:
    from gmagent.intent_v65.action_retry_context import with_action_retry_context

    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "semantic_observation": observation.model_dump(mode="json"),
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
    }
    schema = scoped_action_schema(observation, payload)
    repaired = with_action_retry_context(
        payload,
        ValueError("action_provider_schema_mismatch:execution expected empty"),
        2,
        output_schema=schema,
    )

    context = repaired["action_repair_context"]
    assert context["executing_allowed_delta_indexes"] == [0]
    assert "direct_answer" in context["legal_interaction_actions"]
    assert context["legal_execution_actions"] == []
    assert context["required_closed_shape"] is None


def test_dynamic_action_schema_is_enforced_locally() -> None:
    schema = scoped_action_schema(_observation(), {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": [],
            "gm_explicitly_addressed": False,
        },
    })
    data = {
        "message_id": "m1",
        "participation": {
            "disposition": "act_now", "basis": "explicit_request",
            "human_coverage": "none", "silence_risk": "medium",
            "participation_window": "now", "action_novelty": "new",
            "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "等待授权", "confidence": 0.9,
        },
            "work_readiness": [{
                "source_delta_index": 0, "status": "ready", "gaps": [],
                "collaboration_state": "actionable",
                "evidence_message_ids": ["m1"], "summary": "边界完整",
            "confidence": 0.9,
        }],
            "interaction": {
                "action": "request_authorization",
                "purpose": "request_authority",
            "timing_basis": "explicit_user_question",
            "target_scope": "group", "source_delta_indexes": [0],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "authority_required",
            "message_draft": "请有权者确认。", "confidence": 0.9,
        },
        "execution": [],
    }
    import pytest
    with pytest.raises(
        ValueError, match=r"action_provider_schema_mismatch:interaction.action:",
    ):
        validate_schema_data(
            data, schema, error_prefix="action_provider_schema_mismatch",
        )


def test_active_execution_update_hides_duplicate_execution_but_not_semantics() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
    })
    assert "anyOf" in schema["properties"]["interaction"]
    assert schema["properties"]["execution"]["maxItems"] == 0
    readiness = schema["properties"]["work_readiness"]["items"]["properties"]
    assert "executing" in readiness["collaboration_state"]["enum"]


def test_active_execution_update_is_audited_by_action_arbiter() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
        },
    }

    assert action_arbitration_reason(observation) == "formation_decision"
    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_inflight_execution_update_keeps_action_arbiter() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "refreshable_execution_work_refs": [],
        },
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_existing_owner_does_not_cover_new_required_capability() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
        "required_capabilities": ("data_analysis", "release_risk_analysis"),
        "field_ops": (_op("deliverable", "set", "发布风险汇总", "deliverable"),),
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "group_directory": [{
            "id": "u1", "name": "数据同事", "actor_type": "human",
        }, {
            "id": "a1", "name": "发布风险助手", "actor_type": "agent",
        }],
        "work_items": [{
            "type": "task", "id": "task-1", "execution_owner": "数据同事",
            "required_capabilities": ["data_analysis"],
        }],
    }

    assert has_structured_human_executor(0, observation, payload) is False
    ready = WorkReadinessAssessment(
        source_delta_index=0, status="ready", collaboration_state="human_closing",
        evidence_message_ids=("m1",), summary="旧负责人正在做旧范围", confidence=0.9,
    )
    decision = _decision().model_copy(update={
        "work_readiness": (ready,),
        "proposals": ActionProposalSet(),
    })
    import pytest
    with pytest.raises(
        ValueError, match="action_ready_explicit_start_without_owner_requires_effect",
    ):
        validate_ready_start_coverage(decision, observation, payload)


def test_mixed_execution_coverage_keeps_per_delta_executing_state() -> None:
    covered = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
        "field_ops": (_op("deliverable", "set", "更新交付", "deliverable"),),
    })
    uncovered = covered.model_copy(update={
        "link_id": "task-2", "intent_key": "second_work",
    })
    observation = _observation().model_copy(update={
        "task_deltas": (covered, uncovered),
    })
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
        },
    })
    states = schema["properties"]["work_readiness"]["items"]["properties"][
        "collaboration_state"
    ]["enum"]

    assert "executing" in states


def test_update_for_different_explicit_agent_keeps_action_arbiter() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    act = _observation().message_acts[0].model_copy(update={
        "requested_service": "agent_execution",
    })
    observation = _observation().model_copy(update={
        "message_acts": (act,), "task_deltas": (delta,),
    })
    payload = {
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "refreshable_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": ["新助手"],
        },
        "collaboration_context": {
            "linked_work_facts": [{"execution_owner": "原助手"}],
        },
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_agent_id_to_display_name_is_not_a_real_assignment_change() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    act = _observation().message_acts[0].model_copy(update={
        "requested_service": "agent_execution",
    })
    observation = _observation().model_copy(update={
        "message_acts": (act,), "task_deltas": (delta,),
    })
    payload = {
        "group_directory": [{
            "id": "agent-1", "name": "报表助手", "actor_type": "agent",
        }],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "refreshable_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": ["报表助手"],
        },
        "collaboration_context": {
            "linked_work_facts": [{"execution_owner": "报表助手"}],
            "current_exclusive_changes": [{
                "field": "execution_owner", "persisted_value": "报表助手",
                "proposed_value": "agent-1",
            }],
        },
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "formation_decision"


def test_pre_execution_approval_boundary_is_audited_by_action_arbiter() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "block", "execution_commitment": "approver_confirmation",
        "formation_signal": "task_proposed", "commitment_evidence": ("approval_only",),
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    payload = {
        "trusted_action_facts": {
            "actor_has_decision_authority": True,
            "active_execution_work_refs": [],
        },
    }

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "action_relevant_lifecycle_event"


def test_active_execution_cancel_keeps_stop_action() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "cancel", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
    })
    actions = {
        action
        for variant in schema["properties"]["execution"]["items"]["anyOf"]
        for action in variant["properties"]["action"]["enum"]
    }
    assert "stop_execution" in actions


def test_explicit_agent_update_reuses_active_execution_envelope() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    act = _observation().message_acts[0].model_copy(update={
        "requested_service": "agent_execution",
    })
    observation = _observation().model_copy(update={
        "message_acts": (act,), "task_deltas": (delta,),
    })
    schema = scoped_action_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": ["a1"], "gm_explicitly_addressed": False,
        },
    })

    assert "anyOf" in schema["properties"]["interaction"]
    from gmagent.intent_v65.action_schema_execution import execution_actions
    assert execution_actions(schema) == {"request_approval"}


def test_action_wire_normalizer_repairs_only_unambiguous_containers() -> None:
    interaction = {"action": "request_authorization"}
    normalized = normalize_action_wire_shape({
        "message_id": "m1", "interaction": [interaction], "execution": [],
    })

    assert normalized["interaction"] is interaction
    assert normalize_action_wire_shape({"interaction": []}) == {
        "interaction": [],
    }
    assert normalize_action_wire_shape({
        "interaction": [interaction, interaction],
    }) == {
        "interaction": [interaction, interaction],
    }
    assert normalize_action_wire_shape({
        "participation": '{"disposition":"silent"}',
        "work_readiness": [{"source_delta_index": 0}],
        }, task_delta_count=0) == {
            "participation": {"disposition": "silent"},
            "work_readiness": [],
        }
    assert normalize_action_wire_shape({
        "participation": "not-json",
        "work_readiness": [{"source_delta_index": 0}],
    }, task_delta_count=1)["work_readiness"] == [{"source_delta_index": 0}]


def test_only_execution_effect_satisfies_recent_start_coverage() -> None:
    from gmagent.intent_v65.active_execution_facts import (
        has_recent_effect_on_delta,
    )

    delta = _observation().task_deltas[0]
    work_ref = f"work:{delta.intent_key}"
    visible_only = {"recent_interventions": [{
        "action": "group_sync", "external_action": "group_message",
        "source_work_refs": [work_ref],
    }]}
    dispatched = {"recent_interventions": [{
        "action": "create_agent_task", "external_action": "dispatch_agent",
        "source_work_refs": [work_ref], "agent_task_ids": ["agent-task-1"],
    }]}

    assert not has_recent_effect_on_delta(delta, visible_only)
    assert has_recent_effect_on_delta(delta, dispatched)


def test_no_active_execution_hides_stop_action() -> None:
    schema = scoped_action_schema(_observation(), {
        "group_directory": [],
        "trusted_action_facts": {
            "active_execution_work_refs": [],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
    })
    assert schema["properties"]["execution"]["maxItems"] == 0


def test_suggestion_requires_actionable_collaboration_state() -> None:
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "provisional",
            }),
        ),
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="suggest_agent_task",
            purpose="confirm_execution",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("a1",),
            evidence_message_ids=("m1",),
            reason_code="wait_for_boundary",
            message_draft="边界补齐后再确认执行。",
            confidence=0.9,
        )),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_agent_suggestion_requires_actionable_collaboration_state",
    ):
        validate_collaboration_timing(decision, _observation(), {})


def test_actionable_collaboration_state_cannot_be_silent() -> None:
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "actionable",
            }),
        ),
        "proposals": ActionProposalSet(),
    })

    import pytest
    with pytest.raises(
        ValueError, match="action_actionable_state_requires_action",
    ):
        validate_collaboration_timing(decision, _observation(), {})


def test_mature_unowned_suggestion_rejects_structured_human_owner() -> None:
    observation = _observation()
    delta = observation.task_deltas[0]
    observation = observation.model_copy(update={
        "task_deltas": (delta.model_copy(update={
            "field_ops": [
                operation.model_copy(update={"value": "李四"})
                if operation.field == "execution_owner" else operation
                for operation in delta.field_ops
            ],
        }),),
    })
    decision = _decision().model_copy(update={
        "work_readiness": (
            _decision().work_readiness[0].model_copy(update={
                "collaboration_state": "actionable",
            }),
        ),
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="suggest_agent_task",
            purpose="confirm_execution",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("a1",),
            evidence_message_ids=("m1",),
            reason_code="mature_work",
            message_draft="是否交给报告助手执行？",
            confidence=0.9,
        )),
    })
    payload = {
        "group_directory": [
            {"id": "a1", "actor_type": "agent", "name": "报告助手"},
            {"id": "u2", "actor_type": "human", "name": "李四"},
        ],
    }

    import pytest
    with pytest.raises(
        ValueError,
        match="action_mature_unowned_suggestion_has_human_executor",
    ):
        validate_collaboration_timing(decision, observation, payload)


def test_identity_recovery_projects_only_exact_options() -> None:
    payload = {
        "messages": [{"message_id": "m1"}, {"message_id": "m2"}],
        "work_items": [
            {
                "type": "task", "id": "task-1", "title": "风险报告",
                "risks": ["x"],
            },
        ],
        "active_work_index": [
            {"type": "candidate", "id": "candidate-1", "title": "发布评审"},
        ],
        "formation_history": [{"id": "old", "text": "long history"}],
    }
    diagnostic = {
        "error": (
            "semantic_provider_schema_mismatch:context_links.0.link_id:"
            "None is not one of ['task-1']"
        ),
    }

    options = identity_options(payload)
    recovered = recovery_payload(payload, payload["messages"][1], diagnostic)

    assert options == [
        {"type": "task", "id": "task-1", "title": "风险报告"},
        {"type": "candidate", "id": "candidate-1", "title": "发布评审"},
    ]
    assert recovered["messages"] == [{"message_id": "m2"}]
    assert recovered["work_items"] == options
    assert recovered["active_work_index"] == []
    assert recovered["formation_history"] == []
    assert recovered["identity_repair_context"]["options"] == options


def test_rejected_user_graph_revision_requires_visible_safe_confirmation() -> None:
    plan = UserExecutionPlan(
        mode="user_defined",
        subtasks=[UserPlanSubtask(
            id="research", label="调研", deliverable="研究报告",
            assigned_agent="a1", assignment_source="explicit_user",
            assignment_policy="hard",
        )],
    )
    delta = _observation().task_deltas[0].model_copy(update={
        "user_execution_plan": plan,
        "execution_commitment": "agent_handoff",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    schema = scoped_revision_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "explicit_agent_refs": ["a1"],
            "gm_explicitly_addressed": False,
        },
        "rejected_verdicts": [{
            "proposal_kind": "execution",
            "action": "dispatch_execution_graph",
            "violations": [{"code": "GRAPH_DISPATCH_REQUIRES_APPROVAL"}],
        }],
    })
    Draft202012Validator.check_schema(schema)
    interactions = schema["properties"]["interaction"]["anyOf"]
    assert {
        item["properties"]["action"]["enum"][0] for item in interactions
    } == {"propose_execution_plan", "request_authorization"}
    propose = next(
        item for item in interactions
        if item["properties"]["action"]["enum"] == ["propose_execution_plan"]
    )
    assert propose["properties"]["target_agent_refs"]["items"]["enum"] == ["a1"]
    assert schema["properties"]["execution"]["maxItems"] == 0
    assert schema["properties"]["participation"]["properties"][
        "disposition"
    ]["enum"] == ["act_now"]


def test_rejected_user_guided_graph_cannot_switch_to_decomposition() -> None:
    plan = UserExecutionPlan(
        mode="user_guided",
        subtasks=[UserPlanSubtask(
            id="research", label="调研", deliverable="研究报告",
            assigned_agent="a1", assignment_source="explicit_user",
            assignment_policy="hard",
        )],
    )
    delta = _observation().task_deltas[0].model_copy(update={
        "user_execution_plan": plan,
        "execution_commitment": "agent_handoff",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    schema = scoped_revision_schema(observation, {
        "group_directory": [{"id": "a1", "actor_type": "agent"}],
        "trusted_action_facts": {"explicit_agent_refs": ["a1"]},
        "rejected_verdicts": [{
            "proposal_kind": "execution",
            "action": "dispatch_execution_graph",
            "violations": [{"code": "GRAPH_DISPATCH_REQUIRES_APPROVAL"}],
        }],
    })

    assert schema["properties"]["execution"]["maxItems"] == 0
    interactions = {
        item["properties"]["action"]["enum"][0]
        for item in schema["properties"]["interaction"]["anyOf"]
    }
    assert interactions == {"propose_execution_plan", "request_authorization"}


def test_active_execution_ref_rejects_a_second_agent_suggestion() -> None:
    delta = _observation().task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="suggest_agent_task",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("a1",),
            evidence_message_ids=("m1",),
            reason_code="same_work_update",
            message_draft="建议继续由报告助手处理。",
            confidence=0.9,
        )),
    })

    import pytest
    with pytest.raises(
        ValueError,
        match="action_active_execution_work_cannot_be_suggested_again",
    ):
        validate_active_execution_suggestion(decision, observation, {
            "trusted_action_facts": {
                "active_execution_work_refs": ["task:task-1"],
            },
        })


def test_active_execution_refs_are_exposed_as_trusted_runtime_facts() -> None:
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        active_execution_work_refs=("task:task-1",),
    )

    assert trusted_action_facts(context)["active_execution_work_refs"] == [
        "task:task-1",
    ]


def test_directory_budgets_do_not_let_humans_evict_agents() -> None:
    members = [
        {"id": f"u{index}", "name": f"成员{index}", "actorType": "human"}
        for index in range(20)
    ] + [
        {
            "id": f"a{index}", "name": f"助手{index}", "actorType": "agent",
            "capabilities": [f"skill_{index}"],
        }
        for index in range(5)
    ]
    projected = project_directory(
        members,
        author_refs=("成员0",),
        max_agents=5,
        max_other_humans=2,
    )
    assert [item["id"] for item in projected if item["actor_type"] == "agent"] == [
        "a0", "a1", "a2", "a3", "a4",
    ]
    assert projected[0]["id"] == "u0"


def test_v65_source_is_physically_separate_from_retired_v64(monkeypatch) -> None:
    root = Path(__file__).resolve().parents[1] / "gmagent"
    assert (root / "intent_v65" / "action_arbiter.py").is_file()
    assert (root / "legacy" / "intent_v64" / "execution_directive_review.py").is_file()
    assert not (root / "intent_v65" / "execution_directive_review.py").exists()
    assert not (root / "intent_v65" / "semantic_consistency.py").exists()
    assert not (root / "intent_v65" / "handoff_consistency.py").exists()
    assert not (root / "intent_v65" / "action_idempotency.py").exists()
    assert not (root / "intent_v65" / "execution_idempotency.py").exists()
    monkeypatch.delenv("GM_AGENT_INTENT_PIPELINE_VERSION", raising=False)
    assert active_intent_pipeline_version() == "7.0"


def test_v65_observer_facts_do_not_require_cross_field_semantic_coupling() -> None:
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "execution_commitment": "agent_handoff",
        "user_execution_plan": None,
    })
    payload = {
        "messages": [{
            "message_id": "m1",
            "current_message": {"id": "m1", "author": "张三"},
        }],
    }
    raw = json.dumps({
        "schema_version": "6.5",
        "message_results": [
            observation.model_copy(update={"task_deltas": (delta,)}).model_dump(
                mode="json"
            )
        ],
    }, ensure_ascii=False)

    parsed = parse_v65_output(raw, payload)

    assert parsed.message_results[0].task_deltas[0].execution_commitment == (
        "agent_handoff"
    )


def test_invalid_one_shot_delta_reference_is_a_protocol_verdict() -> None:
    observation = SemanticObservation(
        message_id="m1",
        message_acts=(MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            durability="immediate",
            addressed_agent_ref="a1",
            evidence_message_ids=["m1"],
        ),),
    )
    decision = ActionDecision(
        message_id="m1",
        participation=ParticipationAssessment(
            necessity="required", timing="now", basis="explicit_request",
            human_coverage="none", presentation="internal_execution",
            preferred_actions=("invoke_agent",),
            basis_evidence_message_ids=("m1",), basis_summary="点名即时请求",
        ),
        proposals=ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="invoke-1", action="invoke_agent",
            source_delta_indexes=(0,), target_agent_refs=("a1",),
            effect_level="read_only", instruction="返回当前问题的答案",
            evidence_message_ids=("m1",), reason_code="explicit_one_shot",
            confidence=0.95,
        ),)),
    )
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        explicit_agent_refs=("问答助手",),
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {"id": "a1", "name": "问答助手", "actorType": "agent"},
        ),
    )

    validate_action_grounding(
        decision, observation, allowed_evidence_message_ids={"m1"},
    )
    plan = compile_action_plan(observation, context, decision=decision)

    assert plan.execution_actions == ()
    assert "SOURCE_DELTA_INDEX_OUT_OF_RANGE" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }


def test_readiness_diagnostic_cannot_suppress_valid_one_shot_action() -> None:
    observation = SemanticObservation(
        message_id="m1",
        message_acts=(MessageAct(
            act_type="request", semantic_kind="one_shot_action",
            durability="immediate", addressed_agent_ref="a1",
            evidence_message_ids=["m1"],
        ),),
    )
    decision = ActionDecision(
        message_id="m1",
        participation=ParticipationAssessment(
            necessity="required", timing="now", basis="explicit_request",
            human_coverage="none", presentation="internal_execution",
            preferred_actions=("invoke_agent",),
            basis_evidence_message_ids=("m1",), basis_summary="点名即时请求",
        ),
        # This provider diagnostic contradicts the scoped schema, but it has
        # no action authority and must not discard the valid proposal.
        work_readiness=(WorkReadinessAssessment(
            source_delta_index=0, status="not_applicable",
            evidence_message_ids=("m1",), summary="即时请求",
        ),),
        proposals=ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="invoke-1", action="invoke_agent",
            source_delta_indexes=(), target_agent_refs=("a1",),
            effect_level="read_only", instruction="返回比较结论",
            evidence_message_ids=("m1",), reason_code="explicit_one_shot",
            confidence=0.95,
        ),)),
    )
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        explicit_agent_refs=("问答助手",),
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {"id": "a1", "name": "问答助手", "actorType": "agent"},
        ),
    )

    validate_action_grounding(
        decision, observation, allowed_evidence_message_ids={"m1"},
    )
    plan = compile_action_plan(observation, context, decision=decision)

    assert [item.action for item in plan.execution_actions] == ["invoke_agent"]


def test_calendar_execution_does_not_require_formal_task_promotion() -> None:
    delta = ObservedTaskDelta(
        intent_key="calendar-change",
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="independent_work",
        task_kind="calendar_change",
        formation_signal="task_proposed",
        execution_commitment="request_only",
        commitment_evidence=("actual_reschedule_request",),
        field_ops=[
            _op("title", "set", "调整销售复盘会议", "title"),
            _op("deadline", "set", "下周一10:30", "deadline"),
        ],
        evidence_message_ids=("m1",),
        confidence=0.95,
    )
    observation = SemanticObservation(
        message_id="m1",
        message_acts=(MessageAct(
            act_type="request", semantic_kind="scheduled_action",
            durability="scheduled", evidence_message_ids=["m1"],
        ),),
        task_deltas=(delta,),
    )
    decision = ActionDecision(
        message_id="m1",
        participation=ParticipationAssessment(
            necessity="required", timing="now", basis="explicit_request",
            human_coverage="none", presentation="internal_execution",
            preferred_actions=("dispatch_agent",), work_delta_indexes=(0,),
            basis_evidence_message_ids=("m1",), basis_summary="真实会议改期",
        ),
        work_readiness=(WorkReadinessAssessment(
            source_delta_index=0, status="ready",
            evidence_message_ids=("m1",), summary="边界完整",
        ),),
        proposals=ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="calendar-1", action="dispatch_agent",
            source_delta_indexes=(0,), target_agent_refs=("a1",),
            effect_level="external_reversible",
            evidence_message_ids=("m1",), reason_code="calendar_reschedule",
            confidence=0.95,
        ),)),
    )
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {"id": "a1", "name": "日程助手", "actorType": "agent"},
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert [item.action for item in plan.state_actions] == ["record_candidate"]
    assert [item.action for item in plan.execution_actions] == ["dispatch_agent"]


def test_authorized_start_is_independent_from_candidate_lifecycle() -> None:
    observation = _observation()
    observation = observation.model_copy(update={
        "task_deltas": (
            observation.task_deltas[0].model_copy(update={
                "formation_signal": "task_proposed",
            }),
        ),
    })
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(execution=(
            _decision().proposals.execution[0],
        )),
    })
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {
                "id": "a1", "name": "报告助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "report_writing"}]},
            },
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert [item.action for item in plan.state_actions] == ["record_candidate"]
    assert [item.action for item in plan.execution_actions] == ["dispatch_agent"]


def test_mixed_valid_and_invalid_delta_references_never_raise() -> None:
    observation = _observation()
    execution = _decision().proposals.execution[0].model_copy(update={
        "source_delta_indexes": (0, 3),
    })
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(execution=(execution,)),
    })
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {
                "id": "a1", "name": "报告助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "report_writing"}]},
            },
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert plan.execution_actions == ()
    assert "SOURCE_DELTA_INDEX_OUT_OF_RANGE" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }


def test_active_exact_work_lineage_rejects_duplicate_dispatch() -> None:
    original = _observation().task_deltas[0]
    delta = original.model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-1",
        "work_relation": "same_work",
    })
    observation = _observation().model_copy(update={"task_deltas": (delta,)})
    decision = _decision().model_copy(update={
        "proposals": ActionProposalSet(execution=(
            _decision().proposals.execution[0],
        )),
    })
    context = ValidationContext(
        message_id="m1", group_id="g1", author="张三",
        formation_policy="auto_authorized",
        active_execution_work_refs=("task:task-1",),
        work_items=({
            "type": "task", "id": "task-1", "title": "客户风险报告",
            "owner": "张三", "status": "active",
        },),
        group_members=(
            {"id": "u1", "name": "张三", "actorType": "human"},
            {
                "id": "a1", "name": "报告助手", "actorType": "agent",
                "metadata": {"capabilities": [{"id": "report_writing"}]},
            },
        ),
    )

    plan = compile_action_plan(observation, context, decision=decision)

    assert [item.action for item in plan.state_actions] == ["update_task"]
    assert plan.execution_actions == ()
    assert "DUPLICATE_ACTIVE_EXECUTION" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }
    assert needs_action_revision(plan) is False


def _observation() -> SemanticObservation:
    delta = ObservedTaskDelta(
        intent_key="risk_report",
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="independent_work",
        task_kind="document_generation",
        required_capabilities=["report_writing"],
        formation_signal="task_confirmed",
        execution_commitment="request_only",
        commitment_evidence=["explicit_start_request"],
        field_ops=[
            _op("title", "set", "客户风险报告", "title"),
            _op("deliverable", "set", "一份客户风险报告", "deliverable"),
            _op(
                "acceptance_criteria", "add", "包含风险等级和证据",
                "acceptance:risk",
            ),
            _op("deadline", "set", "今天18:00", "deadline"),
            _op("accountable_owner", "set", "张三", "accountable_owner"),
            _op("execution_owner", "set", "报告助手", "execution_owner"),
            _op(
                "delivery_recipients", "add", "风控负责人",
                "recipient:risk",
            ),
        ],
        evidence_message_ids=["m1"],
        reason_codes=["explicit_request"],
        reason_summary="明确请求现在产出",
        confidence=0.96,
    )
    return SemanticObservation(
        message_id="m1",
        message_acts=(MessageAct(
            act_type="request",
            semantic_kind="durable_work",
            durability="durable",
            evidence_message_ids=["m1"],
            confidence=0.96,
        ),),
        task_deltas=(delta,),
    )


def _decision() -> ActionDecision:
    return ActionDecision(
        message_id="m1",
        participation=ParticipationAssessment(
            necessity="required",
            timing="now",
            basis="explicit_request",
            human_coverage="none",
            presentation="internal_execution",
            preferred_actions=("dispatch_agent",),
            work_delta_indexes=(0,),
            silence_risk="high",
            interruption_cost="low",
            basis_evidence_message_ids=("m1",),
            basis_summary="用户要求现在产出",
            confidence=0.95,
        ),
        work_readiness=(WorkReadinessAssessment(
            source_delta_index=0,
            status="ready",
            evidence_message_ids=("m1",),
            summary="边界完整",
            confidence=0.95,
        ),),
        proposals=ActionProposalSet(
            state=(StateProposal(
                proposal_id="state-1",
                action="form_task",
                source_delta_indexes=(0,),
                evidence_message_ids=("m1",),
                reason_code="confirmed_trackable_work",
                confidence=0.95,
            ),),
            execution=(ExecutionProposal(
                proposal_id="exec-1",
                action="dispatch_agent",
                source_delta_indexes=(0,),
                target_agent_refs=("报告助手",),
                required_capabilities=("report_writing",),
                effect_level="internal_reversible",
                evidence_message_ids=("m1",),
                reason_code="ready_start_request",
                confidence=0.95,
            ),),
        ),
    )


def _op(field: str, operation: str, value: str, semantic_key: str) -> TaskFieldOperation:
    return TaskFieldOperation(
        field=field,
        operation=operation,
        value=value,
        semantic_key=semantic_key,
        evidence_message_ids=["m1"],
    )
