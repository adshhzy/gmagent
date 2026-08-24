from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    ExecutionProposal,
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
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.parser import parse_v65_output
from gmagent.schema import MessageAct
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
    assert active_intent_pipeline_version() == "6.5"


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
