from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skip(reason="V6.4 snapshot; replaced by test_intent_v65_architecture")

from gmagent.action_protocol import ValidationContext, compile_action_plan
from gmagent.action_protocol.contracts import ReplyEligibilityFacts
from gmagent.action_protocol.reply_eligibility import (
    derive_reply_eligibility_facts,
)
from gmagent.core_service import GMAgentCoreService
from gmagent.engine import GMAgentEngine, active_intent_pipeline_version
from gmagent.intent_application_service import GMAgentEngineV6
from gmagent.intent_v6.contracts import (
    ACTION_ENVELOPE_SCHEMA,
    ACTION_PROPOSAL_SET_SCHEMA,
    ActionProposalSet,
    ExecutionProposal,
    InteractionProposal,
    ObservedTaskDelta,
    StateProposal,
    UnifiedMessageObservationV6,
    V6_INTENT_OUTPUT_SCHEMA,
)
from gmagent.intent_v6.prompt import V6_INTENT_INSTRUCTIONS
from gmagent.intent_v6.extractor import parse_v6_output
from gmagent.legacy.intent_v64.semantic_consistency import validate_semantic_consistency
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import (
    ChatMessage,
    IntentResult,
    MessageAct,
    UserExecutionPlan,
    UserPlanSubtask,
)
from gmagent.task_delta_contract import TaskFieldOperation


def _delta(
    *,
    title: str = "整理客户风险报告",
    commitment: str = "agent_handoff",
    kind: str = "document_generation",
) -> ObservedTaskDelta:
    return ObservedTaskDelta(
        intent_key="risk_report",
        event_type="create",
        operation="propose_update",
        link_type="new_intent",
        link_id=None,
        work_relation="independent_work",
        parent_link_type=None,
        parent_link_id=None,
        task_kind=kind,
        required_capabilities=["report_writing"],
        formation_signal="task_confirmed",
        execution_commitment=commitment,
        field_ops=[TaskFieldOperation(
            field="title",
            operation="set",
            value=title,
            semantic_key="title",
            evidence_message_ids=["m1"],
        )],
        evidence_message_ids=["m1"],
        reason_codes=["agent_handoff_requested"],
        reason_summary="用户明确交给 Agent。",
        confidence=0.96,
    )


def _members() -> tuple[dict, ...]:
    return ({
        "id": "agent-report",
        "name": "报告助手",
        "actorType": "agent",
        "metadata": {"capabilities": [{"id": "report_writing"}]},
    }, {
        "id": "human-owner",
        "name": "张三",
        "actorType": "human",
        "decisionAuthority": True,
    })


def _observation(
    *,
    target_agent: str = "报告助手",
    effect_level: str = "internal_reversible",
    execution_action: str = "dispatch_agent",
) -> UnifiedMessageObservationV6:
    delta = _delta()
    return UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="transformation_request",
            requested_effect="reversible",
            durability="durable",
            addressed_agent_ref=target_agent,
            evidence_message_ids=["m1"],
            confidence=0.96,
        )],
        task_deltas=[delta],
        context_links=[],
        proposals=ActionProposalSet(
            interaction=None,
            execution=(ExecutionProposal(
                proposal_id="exec-1",
                action=execution_action,
                source_delta_indexes=(0,),
                target_agent_refs=(target_agent,),
                required_capabilities=("report_writing",),
                effect_level=effect_level,
                evidence_message_ids=("m1",),
                reason_code="explicit_agent_handoff",
                confidence=0.95,
            ),),
        ),
    )


def _context(**overrides) -> ValidationContext:
    values = {
        "message_id": "m1",
        "group_id": "g1",
        "author": "张三",
        "author_type": "human",
        "formation_policy": "assisted",
        "group_members": _members(),
        "explicit_agent_refs": ("报告助手",),
    }
    values.update(overrides)
    return ValidationContext(**values)


def test_v6_schema_replaces_redundant_decision_contracts():
    serialized = json.dumps(V6_INTENT_OUTPUT_SCHEMA, ensure_ascii=False)
    assert '"proposals"' not in serialized
    assert '"gm_agent_decision"' not in serialized
    assert '"execution_decision"' not in serialized
    assert '"collaboration_signal"' not in serialized
    message_act_schema = V6_INTENT_OUTPUT_SCHEMA["properties"][
        "message_results"
    ]["items"]["properties"]["message_acts"]["items"]
    assert "semantic_kind" in message_act_schema["properties"]
    assert "operation" not in message_act_schema["properties"]
    assert "durability" in message_act_schema["properties"]
    assert "durability" in message_act_schema["required"]
    interaction_schema = ACTION_PROPOSAL_SET_SCHEMA["properties"][
        "interaction"
    ]
    assert {item.get("type") for item in interaction_schema["anyOf"]} == {
        "object", "null",
    }
    interaction_actions = interaction_schema["anyOf"][0]["properties"][
        "action"
    ]["enum"]
    assert "silence" not in interaction_actions
    assert "acknowledge" not in interaction_actions
    proposal_properties = ACTION_PROPOSAL_SET_SCHEMA["properties"]
    assert proposal_properties["state"]["maxItems"] == 0
    execution_schema = proposal_properties["execution"]["items"]
    assert "target_work_ref" not in execution_schema["properties"]
    assert "authorization_claim" not in execution_schema["properties"]
    participation_schema = ACTION_ENVELOPE_SCHEMA["properties"][
        "participation"
    ]["properties"]
    assert "deferred_action" not in participation_schema
    assert "deferred_delta_indexes" not in participation_schema


def test_v6_provider_schema_keeps_every_referenced_definition() -> None:
    serialized = json.dumps(V6_INTENT_OUTPUT_SCHEMA, ensure_ascii=False)
    assert '"$ref"' not in serialized
    assert '"$defs"' not in serialized
    assert len(V6_INTENT_INSTRUCTIONS) + len(serialized) < 15_000


def test_one_message_rejects_duplicate_task_delta_identity():
    observation = _observation()

    with pytest.raises(ValueError, match="duplicate work identity"):
        observation.model_copy(update={
            "task_deltas": [
                observation.task_deltas[0],
                observation.task_deltas[0],
            ],
        }).__class__.model_validate(
            observation.model_copy(update={
                "task_deltas": [
                    observation.task_deltas[0],
                    observation.task_deltas[0],
                ],
            }).model_dump(mode="json")
        )


def test_one_message_rejects_same_intent_key_across_new_and_existing_work():
    observation = _observation()
    linked = observation.task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "task", "link_id": "task-a",
        "work_relation": "same_work",
    })

    with pytest.raises(ValueError, match="duplicate intent_key"):
        observation.__class__.model_validate(
            observation.model_copy(update={
                "task_deltas": [observation.task_deltas[0], linked],
            }).model_dump(mode="json")
        )


def test_v6_parser_ignores_unknown_root_fields_but_keeps_nested_contract_strict():
    payload = {"messages": [{"message_id": "m1"}]}
    raw = json.dumps({
        "schema_version": "6.0",
        "message_results": [{
            "message_id": "m1",
            "message_acts": [],
            "task_deltas": [],
            "context_links": [],
        }],
        "execution_decision": {"action": "dispatch_agent"},
    })

    result = parse_v6_output(raw, payload)

    assert [item.message_id for item in result.message_results] == ["m1"]
    assert result.message_results[0].proposals.execution == ()


def test_v6_parser_repairs_only_missing_json_property_separator():
    payload = {"messages": [{"message_id": "m1"}]}
    raw = (
        '{"schema_version":"6.0","message_results":[{'
        '"message_id":"m1","message_acts":[] '
        '"task_deltas":[],"context_links":[]}]}'
    )

    result = parse_v6_output(raw, payload)

    assert [item.message_id for item in result.message_results] == ["m1"]
    assert result.message_results[0].task_deltas == []


def test_v6_parser_rejects_self_owner_without_self_commitment():
    payload = {"messages": [{
        "message_id": "m1",
        "current_message": {"id": "m1", "author": "负责人-娟姐"},
    }]}
    item = _observation().model_copy(update={
        "message_id": "m1",
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "durable_work",
        })],
        "task_deltas": [_observation().task_deltas[0].model_copy(update={
            "execution_commitment": "approver_confirmation",
            "field_ops": [
                TaskFieldOperation(
                    field="title", operation="set", value="客户复盘",
                    semantic_key="title", evidence_message_ids=["m1"],
                ),
                TaskFieldOperation(
                    field="owner", operation="set", value="负责人-娟姐",
                    semantic_key="owner", evidence_message_ids=["m1"],
                ),
            ],
            "evidence_message_ids": ["m1"],
        })],
    })
    raw = json.dumps({
        "schema_version": "6.0",
        "message_results": [item.model_dump(mode="json")],
    }, ensure_ascii=False)

    with pytest.raises(Exception, match="self_owner_requires_proposer_commitment"):
        parse_v6_output(raw, payload)


def test_v6_allows_immediate_report_to_form_durable_incident_state() -> None:
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="inform",
            semantic_kind="diagnostic_request",
            durability="immediate",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[_delta(commitment="request_only", kind="incident_response")],
    )

    validate_semantic_consistency({}, observation)


@pytest.mark.parametrize(
    ("semantic_kind", "durability"),
    [
        ("one_shot_action", "durable"),
        ("durable_work", "immediate"),
    ],
)
def test_v6_message_act_lifecycle_does_not_override_task_delta_authority(
    semantic_kind: str,
    durability: str,
) -> None:
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind=semantic_kind,
            durability=durability,
            evidence_message_ids=["m1"],
            confidence=0.95,
        )],
    )

    validate_semantic_consistency({}, observation)


def test_v6_new_work_cannot_claim_existing_work_relation() -> None:
    payload = _observation().task_deltas[0].model_dump(mode="json")
    payload["work_relation"] = "same_work"

    with pytest.raises(ValueError, match="new_intent cannot claim same_work"):
        ObservedTaskDelta.model_validate(payload)


def test_v6_first_persisted_work_can_materialize_from_a_task_update() -> None:
    observation = _observation().model_copy(update={
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "task_update",
        })],
        "task_deltas": [_observation().task_deltas[0].model_copy(update={
            "execution_commitment": "request_only",
        })],
    })

    validate_semantic_consistency({}, observation)


def test_v6_new_calendar_effect_accepts_scheduled_semantics() -> None:
    observation = _observation().model_copy(update={
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "scheduled_action", "durability": "scheduled",
        })],
        "task_deltas": [_observation().task_deltas[0].model_copy(update={
            "task_kind": "calendar_change",
            "execution_commitment": "request_only",
        })],
    })

    validate_semantic_consistency({}, observation)


def test_v6_session_task_update_label_without_delta_is_non_effecting() -> None:
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="inform",
            semantic_kind="task_update",
            durability="session",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[],
    )

    validate_semantic_consistency({}, observation)


def test_v6_explicit_agent_handoff_requires_lossless_user_plan() -> None:
    observation = _observation().model_copy(update={
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "durable_work",
        })],
        "task_deltas": [_delta().model_copy(update={
            "user_execution_plan": None,
        })],
    })

    with pytest.raises(ValueError, match="requires_user_execution_plan"):
        validate_semantic_consistency({}, observation)


def test_v6_user_plan_cannot_downgrade_explicit_handoff() -> None:
    observation = _observation().model_copy(update={
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "durable_work",
        })],
        "task_deltas": [_delta().model_copy(update={
            "execution_commitment": "request_only",
            "user_execution_plan": UserExecutionPlan(
                mode="user_defined",
                subtasks=[UserPlanSubtask(
                    id="report",
                    label="整理报告",
                    assigned_agent="报告助手",
                    assignment_source="explicit_user",
                    assignment_policy="hard",
                    assignment_evidence_message_ids=["m1"],
                )],
            ),
        })],
    })

    with pytest.raises(ValueError, match="requires_agent_handoff"):
        validate_semantic_consistency({}, observation)


def test_v6_multiple_agent_handoffs_require_one_atomic_plan() -> None:
    observation = _observation().model_copy(update={
        "message_acts": [_observation().message_acts[0].model_copy(update={
            "semantic_kind": "durable_work",
        })],
        "task_deltas": [
            _delta(title="需求清单"),
            _delta(title="前端方案").model_copy(update={
                "intent_key": "frontend_plan",
            }),
        ],
    })

    with pytest.raises(ValueError, match="require_atomic_user_plan"):
        validate_semantic_consistency({}, observation)


def test_v6_is_the_default_and_legacy_requires_explicit_version(monkeypatch):
    monkeypatch.delenv("GM_AGENT_INTENT_PIPELINE_VERSION", raising=False)
    engine = GMAgentEngine()
    assert active_intent_pipeline_version() == "6"
    assert isinstance(engine, GMAgentEngineV6)

    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "5")
    rollback = GMAgentEngine()
    assert type(rollback).__module__ == "gmagent.legacy.intent_v5.engine"


def test_clean_v6_process_does_not_import_legacy_implementation():
    environment = dict(os.environ)
    environment["GM_AGENT_INTENT_PIPELINE_VERSION"] = "6"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, gmagent; "
                "print(any(name.startswith('gmagent.legacy.intent_v5') "
                "for name in sys.modules))"
            ),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "False"


def test_explicit_agent_handoff_is_accepted_without_action_rewrite():
    observation = _observation()
    plan = compile_action_plan(observation, _context())
    assert plan.status == "ACCEPT"
    assert [item.action for item in plan.execution_actions] == ["dispatch_agent"]
    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.resolved_agent_refs == ("报告助手",)


def test_explicit_user_graph_handoff_does_not_require_management_deadline():
    graph = UserExecutionPlan(
        mode="user_defined",
        subtasks=[
            UserPlanSubtask(
                id="market",
                label="市场分析",
                deliverable="市场空间和商业建议",
                assigned_agent="报告助手",
                assignment_source="explicit_user",
                assignment_policy="hard",
                assignment_evidence_message_ids=["m1"],
            ),
            UserPlanSubtask(
                id="technology",
                label="技术分析",
                deliverable="技术趋势和验证架构",
                assigned_agent="工程助手",
                assignment_source="explicit_user",
                assignment_policy="hard",
                assignment_evidence_message_ids=["m1"],
            ),
        ],
    )
    delta = _delta(kind="multi_agent_project").model_copy(update={
        "user_execution_plan": graph,
        "field_ops": [
            TaskFieldOperation(
                field="title", operation="set", value="云桌面方向评估",
                semantic_key="title", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deliverable", operation="set",
                value="一份合并报告与决策摘要",
                semantic_key="deliverable", evidence_message_ids=["m1"],
            ),
        ],
    })
    observation = _observation().model_copy(update={
        "task_deltas": [delta],
        "proposals": ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="graph-1",
            action="dispatch_execution_graph",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手", "工程助手"),
            effect_level="internal_reversible",
            evidence_message_ids=("m1",),
            reason_code="explicit_user_graph",
            confidence=0.96,
        ),)),
    })
    members = (*_members(), {
        "id": "agent-engineering",
        "name": "工程助手",
        "actorType": "agent",
        "metadata": {"capabilities": [{"id": "architecture_design"}]},
    })

    compiled = compile_action_plan(observation, _context(
        group_members=members,
        explicit_agent_refs=("报告助手", "工程助手"),
    ))

    assert compiled.status == "ACCEPT"
    assert [item.action for item in compiled.execution_actions] == [
        "dispatch_execution_graph",
    ]


def test_user_graph_cannot_be_flattened_into_single_agent_dispatch():
    observation = _observation()
    graph = UserExecutionPlan(
        mode="user_defined",
        subtasks=[UserPlanSubtask(
            id="research", label="调研", deliverable="调研结论",
            assigned_agent="报告助手", assignment_source="explicit_user",
            assignment_policy="hard", assignment_evidence_message_ids=["m1"],
        )],
    )
    delta = observation.task_deltas[0].model_copy(update={
        "task_kind": "multi_agent_project",
        "user_execution_plan": graph,
    })
    flattened = observation.proposals.execution[0].model_copy(update={
        "action": "dispatch_agent",
    })
    plan = compile_action_plan(observation.model_copy(update={
        "task_deltas": [delta],
        "proposals": ActionProposalSet(execution=(flattened,)),
    }), _context())

    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert plan.status == "NEEDS_REVISION"
    assert {item.code for item in verdict.violations} == {
        "USER_GRAPH_REQUIRES_GRAPH_DISPATCH",
    }


def test_existing_user_graph_requires_source_execution_authority():
    graph = UserExecutionPlan(
        mode="user_defined",
        subtasks=[
            UserPlanSubtask(
                id="market", label="市场分析", deliverable="市场结论",
                assigned_agent="报告助手", assignment_source="explicit_user",
                assignment_policy="hard",
                assignment_evidence_message_ids=["m1"],
            ),
            UserPlanSubtask(
                id="technology", label="技术分析", deliverable="技术结论",
                assigned_agent="工程助手", assignment_source="explicit_user",
                assignment_policy="hard",
                assignment_evidence_message_ids=["m1"],
            ),
        ],
    )
    delta = _delta(kind="multi_agent_project").model_copy(update={
        "event_type": "update", "link_type": "candidate",
        "link_id": "candidate-research", "work_relation": "same_work",
        "user_execution_plan": graph,
    })
    observation = _observation().model_copy(update={
        "task_deltas": [delta],
        "proposals": ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="graph-unauthorized",
            action="dispatch_execution_graph",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手", "工程助手"),
            effect_level="internal_reversible",
            evidence_message_ids=("m1",),
            reason_code="explicit_user_graph",
            confidence=0.96,
        ),)),
    })
    members = (*_members(), {
        "id": "agent-engineering", "name": "工程助手",
        "actorType": "agent",
        "metadata": {"capabilities": [{"id": "architecture_design"}]},
    })
    plan = compile_action_plan(observation, _context(
        author="普通成员", group_members=members,
        explicit_agent_refs=("报告助手", "工程助手"),
        work_items=({
            "type": "candidate", "id": "candidate-research",
            "created_by": "负责人", "owner": "负责人",
        },),
    ))

    verdict = next(
        item for item in plan.verdicts
        if item.proposal_id == "graph-unauthorized"
    )
    assert plan.status == "NEEDS_APPROVAL"
    assert {item.code for item in verdict.violations} == {
        "GRAPH_DISPATCH_REQUIRES_APPROVAL",
    }


def test_user_guided_topology_is_refined_instead_of_claiming_handoff():
    from gmagent.legacy.intent_v64.handoff_consistency import (
        validate_handoff_consistency,
    )

    observation = _observation()
    guided = UserExecutionPlan(
        mode="user_guided",
        subtasks=[UserPlanSubtask(
            id="review", label="评审", deliverable="评审结论",
            assigned_agent=None, assignment_source="unassigned",
            assignment_policy="auto",
        )],
    )
    delta = observation.task_deltas[0].model_copy(update={
        "task_kind": "multi_agent_project",
        "execution_commitment": "request_only",
        "execution_directive": "proceed_now",
        "user_execution_plan": guided,
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable", operation="set", value="评审结论",
                semantic_key="deliverable", evidence_message_ids=["m1"],
            ),
        ],
    })
    decomposition = observation.proposals.execution[0].model_copy(update={
        "action": "decompose_task", "target_agent_refs": (),
    })
    guided_observation = observation.model_copy(update={
        "task_deltas": [delta],
        "proposals": ActionProposalSet(execution=(decomposition,)),
    })

    validate_handoff_consistency(guided_observation)
    plan = compile_action_plan(guided_observation, _context())
    assert plan.status == "ACCEPT"
    assert [item.action for item in plan.execution_actions] == [
        "decompose_task",
    ]

    direct = decomposition.model_copy(update={
        "action": "dispatch_execution_graph",
        "target_agent_refs": ("报告助手",),
    })
    rejected = compile_action_plan(guided_observation.model_copy(update={
        "proposals": ActionProposalSet(execution=(direct,)),
    }), _context())
    verdict = next(item for item in rejected.verdicts if item.proposal_id == "exec-1")
    assert "USER_GUIDED_PLAN_REQUIRES_DECOMPOSITION" in {
        item.code for item in verdict.violations
    }


def test_decomposition_cannot_bypass_existing_work_authority():
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "event_type": "update", "link_type": "candidate",
        "link_id": "candidate-research", "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
    })
    decomposition = observation.proposals.execution[0].model_copy(update={
        "action": "decompose_task", "target_agent_refs": (),
    })
    proposed = observation.model_copy(update={
        "task_deltas": [delta],
        "proposals": ActionProposalSet(execution=(decomposition,)),
    })

    rejected = compile_action_plan(proposed, _context(
        author="普通成员",
        work_items=({
            "type": "candidate", "id": "candidate-research",
            "created_by": "负责人", "owner": "负责人",
        },),
    ))
    verdict = next(
        item for item in rejected.verdicts if item.proposal_id == "exec-1"
    )
    assert "DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY" in {
        item.code for item in verdict.violations
    }


def test_unassigned_confirmed_work_forms_without_rule_based_second_guessing():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria",
                operation="add",
                value="包含风险等级与证据链接",
                semantic_key="acceptance:risk_evidence",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="周五 18:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })

    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))

    assert [item.action for item in plan.state_actions] == ["form_task"]
    assert "llm_confirmed_new_work" in plan.state_actions[0].reason_code


def test_confirmed_candidate_promotes_from_llm_semantic_decision():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        formation_policy="assisted",
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "张三",
            "status": "pending",
        },),
    ))

    assert [item.action for item in plan.state_actions] == ["form_task"]
    assert "llm_confirmed_candidate" in plan.state_actions[0].reason_code


def test_auto_authorized_approver_promotes_agent_relevant_candidate():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
    })]
    observation.proposals = ActionProposalSet(interaction=None)
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "李四",
            "status": "pending",
        },),
    ))

    assert [item.action for item in plan.state_actions] == ["form_task"]


def test_auto_authorized_approver_can_dispatch_unique_matching_agent():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria",
                operation="add",
                value="包含风险等级与证据链接",
                semantic_key="acceptance:risk_evidence",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="周五 18:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    assert [item.action for item in plan.execution_actions] == [
        "dispatch_agent",
    ]


def test_low_risk_action_model_dispatch_is_not_rejudged_from_directive():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "request_only",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    assert [item.action for item in plan.execution_actions] == ["dispatch_agent"]
    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.verdict == "ACCEPT"


def test_protocol_does_not_rejudge_action_model_scope_update() -> None:
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "execution_directive": "permission_only",
        "field_ops": [TaskFieldOperation(
            field="scope", operation="add", value="按首次付费口径",
            semantic_key="scope:first_payment",
            evidence_message_ids=["m1"],
        )],
    })]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
        work_items=({
            "type": "task", "id": "task-a", "title": "增长周报",
            "deliverable": "一页周报", "deadline": "今天 17:00",
            "acceptance_criteria": ["复盘可直接使用"],
            "status": "active", "has_unresolved_conflicts": False,
            "evidence_message_ids": ["m0"],
        },),
    ))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_calendar_change_can_use_one_bounded_scope_for_readiness():
    observation = _observation(target_agent="报告助手")
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "task_kind": "calendar_change",
        "required_capabilities": ["report_writing"],
        "execution_commitment": "request_only",
        "execution_directive": "proceed_now",
        "field_ops": [
            observation.task_deltas[0].field_ops[0],
            TaskFieldOperation(
                field="scope",
                operation="set",
                value="今天 15:00 改到明天 10:30，地点和参会人不变",
                semantic_key="calendar_change_scope",
                evidence_message_ids=["m1"],
            ),
        ],
    })]

    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
    ))

    assert [item.action for item in plan.execution_actions] == [
        "dispatch_agent",
    ]


def test_autonomous_access_dispatch_requires_typed_safety_constraint():
    observation = _observation()
    base = observation.task_deltas[0]
    observation.task_deltas = [base.model_copy(update={
        "task_kind": "access_operation",
        "execution_commitment": "request_only",
        "execution_directive": "proceed_now",
        "field_ops": [
            base.field_ops[0],
            TaskFieldOperation(
                field="deliverable", operation="set",
                value="403 排查结论与接入说明", semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="scope", operation="add", value="测试租户权限",
                semantic_key="scope:test_tenant", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria", operation="add",
                value="403 原因定位且接入说明可复用",
                semantic_key="acceptance:resolved",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline", operation="set", value="今天下班前",
                semantic_key="deadline", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="dependency", operation="add", value="账号配置可读取",
                semantic_key="dependency:account_config",
                evidence_message_ids=["m1"],
            ),
        ],
    })]

    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized", explicit_agent_refs=(),
    ))

    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.verdict == "NEEDS_REVISION"
    assert verdict.violations[0].code == "AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE"

    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="constraints", operation="add",
                value="request id 私下传，群内不得出现完整 token",
                semantic_key="constraint:secret_handling",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    accepted = compile_action_plan(observation, _context(
        formation_policy="auto_authorized", explicit_agent_refs=(),
    ))
    assert [item.action for item in accepted.execution_actions] == [
        "dispatch_agent",
    ]


def test_confirmed_human_work_can_form_without_group_agent():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
    })]
    observation.proposals = ActionProposalSet(interaction=None)
    human_only = tuple(
        member for member in _members()
        if member.get("actorType") == "human"
    )
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        group_members=human_only,
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "李四",
            "status": "pending",
        },),
    ))

    assert [item.action for item in plan.state_actions] == ["form_task"]


def test_model_handoff_label_does_not_control_formation_semantics():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "agent_handoff",
    })]
    observation.proposals = ActionProposalSet(interaction=None)
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "李四",
            "owner": "李四",
            "status": "pending",
        },),
    ))

    assert [item.action for item in plan.state_actions] == ["form_task"]


def test_confirmed_candidate_with_agent_transition_crosses_boundary():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = ActionProposalSet(interaction=InteractionProposal(
        action="suggest_agent_task",
        timing_basis="explicit_agent_recommendation_request",
        target_scope="group",
        source_delta_indexes=(0,),
        target_agent_refs=("报告助手",),
        evidence_message_ids=("m1",),
        reason_code="matching_agent_available",
        message_draft="建议由报告助手承接。",
        confidence=0.9,
    ))
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "deliverable": "客户风险报告文档",
            "created_by": "张三",
            "status": "pending",
        },),
    ))

    assert [item.action for item in plan.state_actions] == ["form_task"]


def test_direct_answer_does_not_interrupt_explicit_human_addressee():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(interaction=InteractionProposal(
            action="direct_answer",
            target_scope="group",
            evidence_message_ids=("m1",),
            reason_code="answer_question",
            message_draft="这是答案。",
            confidence=0.9,
        )),
    )
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        reply_eligibility=ReplyEligibilityFacts(
            explicit_human_refs=("张三",),
        ),
    ))

    assert plan.interaction is None
    assert "REPLY_RESERVED_FOR_HUMAN_ADDRESSEE" in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }


def test_gm_address_overrides_human_thread_suppression():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(interaction=InteractionProposal(
            action="direct_answer",
            target_scope="group",
            evidence_message_ids=("m1",),
            reason_code="answer_gm_question",
            message_draft="这是答案。",
            confidence=0.9,
        )),
    )
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        reply_eligibility=ReplyEligibilityFacts(
            explicit_human_refs=("张三",),
            gm_explicitly_addressed=True,
            reply_target_author="李四",
            reply_target_author_type="human",
        ),
    ))

    assert plan.interaction is not None
    assert plan.interaction.action == "direct_answer"


def test_unaddressed_query_is_not_reclassified_by_a_timing_rule():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="informational_query",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(interaction=InteractionProposal(
            action="direct_answer",
            target_scope="group",
            evidence_message_ids=("m1",),
            reason_code="answer_question",
            message_draft="这是答案。",
            confidence=0.9,
        )),
    )
    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))

    assert plan.interaction is not None
    assert plan.interaction.action == "direct_answer"


def test_unaddressed_diagnostic_request_remains_reply_eligible():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="question",
            semantic_kind="diagnostic_request",
            evidence_message_ids=["m1"],
            confidence=0.9,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(interaction=InteractionProposal(
            action="direct_answer",
            target_scope="group",
            evidence_message_ids=("m1",),
            reason_code="diagnostic_help",
            message_draft="先检查权限范围和租户配置。",
            confidence=0.9,
        )),
    )
    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))

    assert plan.interaction is not None
    assert plan.interaction.action == "direct_answer"


def test_reply_facts_only_contain_immutable_im_addressing():
    message = ChatMessage(
        id="m3",
        groupId="g1",
        author="张三",
        text="十点客户会在哪间？",
        timestamp="2026-08-18T09:35:00+08:00",
    )
    facts = derive_reply_eligibility_facts(
        message,
        _members(),
        [{
            "id": "m1",
            "author": "李四",
            "authorType": "human",
            "text": "打印机好了",
            "timestamp": "2026-08-18T09:11:00+08:00",
        }, {
            "id": "m2",
            "author": "王五",
            "authorType": "human",
            "text": "知道了",
            "timestamp": "2026-08-18T09:12:00+08:00",
        }],
    )

    assert set(facts.model_dump()) == {
        "explicit_human_refs",
        "gm_explicitly_addressed",
        "reply_target_author",
        "reply_target_author_type",
    }


def test_human_ownership_does_not_override_llm_agent_suggestion():
    observation = _observation()
    delta = observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
        ],
    })
    observation.task_deltas = [delta]
    observation.proposals = ActionProposalSet(
        interaction=InteractionProposal(
            action="suggest_agent_task",
            timing_basis="explicit_agent_recommendation_request",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手",),
            evidence_message_ids=("m1",),
            reason_code="matching_agent_available",
            message_draft="建议由报告助手承接。",
            confidence=0.9,
        ),
    )
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "deliverable": "客户风险报告文档",
            "owner": "张三",
            "created_by": "张三",
            "status": "pending",
        },),
    ))

    assert plan.interaction == observation.proposals.interaction
    assert "TASK_SUGGESTION_AFTER_HUMAN_OWNERSHIP" not in {
        violation.code
        for verdict in plan.verdicts
        for violation in verdict.violations
    }


def test_v6_call_record_keeps_evaluator_compatibility_and_usage():
    store = RuntimeStateStore(group_members=list(_members()))
    message = ChatMessage(
        id="m1",
        groupId="g1",
        author="张三",
        authorId="human-owner",
        text="@报告助手 整理客户风险报告",
        timestamp="2026-08-18T09:00:00Z",
    )
    store.add_message(message)
    observation = _observation()
    plan = compile_action_plan(observation, _context())

    execute_action_plan(
        store,
        message,
        observation,
        observation.to_compatibility_intent_result(),
        plan,
        {
            "provider": "volcengine",
            "model": "deepseek-v4-flash-ga-260731",
            "latency_ms": 123,
            "attempt_count": 1,
            "retry_count": 0,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
                "cache_read_tokens": 80,
            },
        },
    )

    call = store.llm_calls[-1]
    assert call["intent_result"]["message_role_in_task"] == "new_task"
    assert call["gm_action"] == "create_agent_task"
    assert call["llm_action"] == "silence"
    assert call["effective_action"] == "create_agent_task"
    assert call["llm_proposal"] == observation.proposals.model_dump(mode="json")
    assert call["validated_plan"]["action_plan_id"] == plan.action_plan_id
    assert call["effective_outcome"]["execution_effects"]
    assert call["task_changes"][0]["task_created"] is True
    assert call["input_tokens"] == 100
    assert call["total_tokens"] == 120


def test_unknown_agent_requires_revision_and_is_not_replaced_by_suggestion():
    observation = _observation(target_agent="不存在的助手")
    plan = compile_action_plan(observation, _context())
    assert plan.status == "NEEDS_REVISION"
    assert plan.execution_actions == ()
    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.action == "dispatch_agent"
    assert verdict.verdict == "NEEDS_REVISION"
    assert {item.code for item in verdict.violations} == {
        "TARGET_AGENT_NOT_FOUND",
    }


def test_high_risk_dispatch_requires_approval_without_becoming_another_action():
    observation = _observation(effect_level="destructive")
    plan = compile_action_plan(observation, _context())
    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.action == "dispatch_agent"
    assert verdict.verdict == "NEEDS_APPROVAL"
    assert plan.execution_actions == ()


def test_approval_request_cannot_be_silent_and_disappear():
    observation = _observation()
    approval = observation.proposals.execution[0].model_copy(update={
        "action": "request_approval",
        "target_agent_refs": (),
        "required_capabilities": (),
        "effect_level": "privileged",
    })
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (approval,),
    })
    plan = compile_action_plan(observation, _context())
    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.verdict == "NEEDS_REVISION"
    assert "APPROVAL_REQUEST_REQUIRES_VISIBLE_INTERACTION" in {
        item.code for item in verdict.violations
    }


def test_state_proposal_cannot_repeat_a_second_work_identity():
    payload = {
        "proposal_id": "state-1",
        "action": "update_task",
        "source_delta_indexes": [0],
        "target_work_ref": "task:task-b",
        "evidence_message_ids": ["m1"],
        "reason_code": "update",
        "confidence": 0.9,
    }
    try:
        StateProposal.model_validate(payload)
    except Exception as exc:
        assert "target_work_ref" in str(exc)
    else:
        raise AssertionError("redundant state target_work_ref must be rejected")


def test_state_identity_is_derived_only_from_the_task_delta():
    delta = _delta().model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
    })
    observation = _observation()
    observation.task_deltas = [delta]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    context = _context(work_items=(
        {"type": "task", "id": "task-a", "owner": "张三"},
        {"type": "task", "id": "task-b", "owner": "张三"},
    ))
    plan = compile_action_plan(observation, context)
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.verdict == "ACCEPT"
    assert verdict.resolved_work_ref == "task:task-a"


def test_coordination_project_uses_profile_scope_without_duplicate_gate():
    observation = _observation()
    base = observation.task_deltas[0]
    observation.task_deltas = [base.model_copy(update={
        "task_kind": "coordination_project",
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
        "field_ops": [
            base.field_ops[0],
            TaskFieldOperation(
                field="scope", operation="set",
                value="素材、名单、法务结论和回滚联系人",
                semantic_key="package_scope", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline", operation="set", value="明天 16:00",
                semantic_key="deadline", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria", operation="add",
                value="形成能照着执行的完整包",
                semantic_key="acceptance:executable_package",
                evidence_message_ids=["m1"],
            ),
        ],
    })]

    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized", explicit_agent_refs=(),
    ))

    verdict = next(item for item in plan.verdicts if item.proposal_id == "exec-1")
    assert verdict.verdict == "ACCEPT"


def test_exact_work_id_wins_over_redundant_llm_link_type_drift():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
    })]
    observation.proposals = ActionProposalSet(interaction=None)
    plan = compile_action_plan(observation, _context(
        explicit_agent_refs=(),
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "张三",
            "status": "pending",
        },),
    ))

    assert plan.status == "ACCEPT"
    assert [item.action for item in plan.state_actions] == ["form_task"]


def test_form_task_requires_confirmed_formation_signal():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "formation_signal": "task_candidate",
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context())
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.action == "record_candidate"
    assert verdict.verdict == "ACCEPT"


def test_confirmed_task_registration_does_not_require_execution_readiness():
    observation = _observation()
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context())
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.action == "form_task"
    assert verdict.verdict == "ACCEPT"
    assert not any(
        item.code == "TASK_FORMATION_NOT_READY"
        for item in verdict.violations
    )


def test_same_batch_new_intent_reference_resolves_without_guessing_runtime_id():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "work_relation": "same_work",
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(
        work_items=({
            "type": "task",
            "id": "task-runtime-1",
            "owner": "张三",
        },),
        batch_work_refs={"risk_report": "task:task-runtime-1"},
    ))
    assert plan.status == "ACCEPT"
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.resolved_work_ref == "task:task-runtime-1"


def test_block_event_deterministically_compiles_to_block_action():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "block",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(work_items=({
        "type": "task", "id": "task-a", "owner": "张三",
    },)))
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.action == "block_task"


def test_collaborator_block_report_preserves_reversible_dependency_state():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "block",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "field_ops": [TaskFieldOperation(
            field="dependency",
            operation="add",
            value="安全白名单尚未配置",
            semantic_key="security_allowlist",
            evidence_message_ids=["m1"],
        )],
    })]
    observation.proposals = ActionProposalSet()

    plan = compile_action_plan(observation, _context(
        author="李四",
        explicit_agent_refs=(),
        work_items=({
            "type": "task", "id": "task-a", "owner": "张三",
        },),
    ))

    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.action == "block_task"
    assert verdict.verdict == "ACCEPT"


def test_recalled_message_makes_every_proposal_stale():
    plan = compile_action_plan(
        _observation(),
        _context(message_active=False, message_revision=2),
    )
    assert plan.status == "STALE"
    assert all(item.verdict == "STALE" for item in plan.verdicts)


def test_interaction_is_not_rejected_from_redundant_message_act_labels():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="social",
            semantic_kind="none",
            evidence_message_ids=["m1"],
            confidence=1,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(
            interaction=InteractionProposal(
                action="direct_answer",
                target_scope="group",
                evidence_message_ids=("m1",),
                reason_code="social",
                message_draft="你好。",
                confidence=1,
            ),
        ),
    )
    plan = compile_action_plan(observation, _context())
    assert plan.status == "ACCEPT"
    assert plan.interaction is not None


def test_null_interaction_is_the_only_canonical_silence_path():
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="social",
            semantic_kind="none",
            evidence_message_ids=["m1"],
            confidence=1,
        )],
        task_deltas=[],
        context_links=[],
        proposals=ActionProposalSet(interaction=None),
    )
    plan = compile_action_plan(observation, _context())
    assert plan.status == "ACCEPT"
    assert plan.interaction is None
    verdict = next(
        item for item in plan.verdicts
        if item.proposal_kind == "interaction"
    )
    assert verdict.action == "silence"
    assert verdict.verdict == "ACCEPT"


def test_confirmed_unowned_work_may_trigger_an_agent_suggestion():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-existing",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="周五 18:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "interaction": InteractionProposal(
            action="suggest_agent_task",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手",),
            evidence_message_ids=("m1",),
            reason_code="confirmed_work_has_matching_agent",
            message_draft="建议由报告助手承接，确认后可以派发。",
            confidence=0.9,
        ),
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(work_items=({
        "type": "task",
        "id": "task-existing",
        "title": "整理客户风险报告",
        "status": "active",
    },)))
    assert plan.status == "ACCEPT"
    assert plan.interaction is not None
    assert plan.interaction.action == "suggest_agent_task"
    verdict = next(
        item for item in plan.verdicts
        if item.proposal_kind == "interaction"
    )
    assert verdict.resolved_agent_refs == ("报告助手",)


def test_unknown_suggested_agent_is_rejected_by_identity_boundary():
    observation = _observation()
    observation.proposals = ActionProposalSet(interaction=InteractionProposal(
        action="suggest_agent_task",
        timing_basis="explicit_agent_recommendation_request",
        target_scope="group",
        source_delta_indexes=(0,),
        target_agent_refs=("不存在的助手",),
        evidence_message_ids=("m1",),
        reason_code="agent_recommendation",
        message_draft="建议由不存在的助手承接。",
        confidence=0.9,
    ))

    plan = compile_action_plan(observation, _context())

    assert plan.interaction is None
    assert any(
        violation.code == "SUGGESTED_AGENT_NOT_FOUND"
        for verdict in plan.verdicts
        for violation in verdict.violations
    )


def test_collaborator_may_add_descriptive_task_facts_without_state_authority():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "formation_signal": "none",
        "execution_commitment": "none",
        "field_ops": [TaskFieldOperation(
            field="constraints",
            operation="add",
            value="测试不得连接生产环境",
            semantic_key="test_environment",
            evidence_message_ids=["m1"],
        )],
    })]
    observation.proposals = ActionProposalSet()
    plan = compile_action_plan(observation, _context(
        author="李四",
        explicit_agent_refs=(),
        work_items=({
            "type": "task",
            "id": "task-a",
            "title": "自动化采集项目",
            "created_by": "张三",
            "status": "active",
        },),
    ))

    state_verdict = next(
        item for item in plan.verdicts if item.proposal_kind == "state"
    )
    assert state_verdict.verdict == "ACCEPT"


def test_collaborator_cannot_change_protected_deadline_without_authority():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "deadline_change",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "formation_signal": "none",
        "execution_commitment": "none",
        "field_ops": [TaskFieldOperation(
            field="deadline",
            operation="set",
            value="明天",
            semantic_key="deadline",
            evidence_message_ids=["m1"],
        )],
    })]
    observation.proposals = ActionProposalSet()
    plan = compile_action_plan(observation, _context(
        author="李四",
        explicit_agent_refs=(),
        work_items=({
            "type": "task",
            "id": "task-a",
            "title": "自动化采集项目",
            "created_by": "张三",
            "status": "active",
        },),
    ))

    assert any(
        violation.code == "WORK_MUTATION_REQUIRES_AUTHORITY"
        for verdict in plan.verdicts
        for violation in verdict.violations
    )


def test_cancelling_a_candidate_projects_ignored_lifecycle_state():
    candidate = {
        "id": "candidate-a",
        "title": "待评估方案",
        "status": "pending",
        "created_by": "张三",
        "revision": 1,
        "evidence_message_ids": ["m0"],
        "required_capabilities": [],
        "participants": [],
        "scope": [],
        "inputs": [],
        "execution_steps": [],
        "acceptance_criteria": [],
        "constraints": [],
        "dependencies": [],
        "risks": [],
        "history": [],
    }
    delta = _delta(commitment="cancellation").model_copy(update={
        "event_type": "cancel",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "formation_signal": "task_rejected",
        "field_ops": [],
        "reason_codes": ["explicit_cancellation"],
    })
    observation = UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="cancel",
            evidence_message_ids=["m1"],
            confidence=0.95,
        )],
        task_deltas=[delta],
        context_links=[],
        proposals=ActionProposalSet(),
    )
    context = _context(
        explicit_agent_refs=(),
        work_items=({"type": "candidate", **candidate},),
    )
    plan = compile_action_plan(observation, context)
    store = RuntimeStateStore(group_members=list(_members()))
    store.candidates.append(candidate)
    message = ChatMessage(
        id="m1",
        groupId="g1",
        author="张三",
        text="这项先取消。",
        timestamp="2026-08-19T10:00:00+08:00",
    )

    execute_action_plan(
        store,
        message,
        observation,
        observation.to_compatibility_intent_result(),
        plan,
        {"provider_call_count": 0, "usage": {}},
    )

    assert store.candidates[0]["status"] == "ignored"
    assert store.candidates[0]["is_runnable"] is False
    assert store.candidates[0]["suggestion_ready"] is False
    assert store.candidates[0]["dispatch_ready"] is False


def test_compiler_does_not_reinterpret_suggestion_maturity():
    observation = _observation()
    observation.proposals = observation.proposals.model_copy(update={
        "interaction": InteractionProposal(
            action="suggest_agent_task",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手",),
            evidence_message_ids=("m1",),
            reason_code="too_early",
            message_draft="建议由报告助手承接。",
            confidence=0.9,
        ),
        "execution": (),
    })
    plan = compile_action_plan(observation, _context())

    assert plan.interaction is not None
    assert plan.interaction.action == "suggest_agent_task"


def test_explicit_handoff_confirmation_does_not_require_deadline():
    observation = _observation()
    observation.proposals = observation.proposals.model_copy(update={
        "interaction": InteractionProposal(
            action="suggest_agent_task",
            timing_basis="explicit_agent_handoff_confirmation",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手",),
            evidence_message_ids=("m1",),
            reason_code="await_authority_confirmation",
            message_draft="建议由报告助手承接，待有权限成员确认。",
            confidence=0.9,
        ),
        "execution": (),
    })

    plan = compile_action_plan(observation, _context())

    assert plan.interaction is not None
    assert plan.interaction.action == "suggest_agent_task"


def test_compiler_does_not_invent_action_for_final_approval():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告文档",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="周五 18:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = ActionProposalSet()
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    assert plan.status == "ACCEPT"
    assert plan.interaction is None
    assert plan.execution_actions == ()


def test_compiler_does_not_invent_action_for_explicit_handoff():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="客户风险报告",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = ActionProposalSet()

    plan = compile_action_plan(observation, _context(work_items=({
        "type": "task",
        "id": "task-a",
        "title": "客户风险报告",
        "deliverable": "客户风险报告",
        "created_by": "李四",
        "status": "active",
    },)))

    assert plan.status == "ACCEPT"
    assert plan.interaction is None
    assert plan.execution_actions == ()


def test_research_suggestion_semantics_are_owned_by_the_llm():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-research",
        "work_relation": "same_work",
        "task_kind": "research",
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="竞品调研表",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="周五 18:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "interaction": InteractionProposal(
            action="suggest_agent_task",
            timing_basis="mature_unowned_work",
            target_scope="group",
            source_delta_indexes=(0,),
            target_agent_refs=("报告助手",),
            evidence_message_ids=("m1",),
            reason_code="research_ready",
            message_draft="建议由报告助手承接。",
            confidence=0.9,
        ),
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(work_items=({
        "type": "task",
        "id": "task-research",
        "title": "竞品调研",
        "status": "active",
    },)))
    assert plan.interaction is not None
    assert plan.interaction.action == "suggest_agent_task"


def test_unauthorized_research_dispatch_is_not_rewritten_by_rules():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "task_kind": "research",
        "execution_commitment": "approver_confirmation",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable",
                operation="set",
                value="一页竞品调研表",
                semantic_key="deliverable",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline",
                operation="set",
                value="明天 12:00",
                semantic_key="deadline",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="constraints",
                operation="add",
                value="只使用公开来源",
                semantic_key="constraints:public",
                evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria",
                operation="add",
                value="每项附链接",
                semantic_key="acceptance:links",
                evidence_message_ids=["m1"],
            ),
        ],
    })]
    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))
    assert plan.status == "NEEDS_APPROVAL"
    assert plan.execution_actions == ()
    assert plan.interaction is None
    assert next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    ).verdict == "NEEDS_APPROVAL"


def test_authorized_research_dispatch_is_not_blocked_by_task_kind():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "task_kind": "research",
        "execution_commitment": "approver_confirmation",
        "execution_directive": "proceed_now",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable", operation="set", value="竞品调研表",
                semantic_key="deliverable", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline", operation="set", value="周五 18:00",
                semantic_key="deadline", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria", operation="add",
                value="每项结论附公开来源链接",
                semantic_key="acceptance:public_source",
                evidence_message_ids=["m1"],
            ),
        ],
    })]

    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_research_capability_cannot_bypass_handoff_guard_via_document_kind():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "task_kind": "document_generation",
        "required_capabilities": ["conference_research", "content_brief"],
        "execution_commitment": "approver_confirmation",
    })]

    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict in {"NEEDS_APPROVAL", "NEEDS_REVISION"}
    assert "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY" in {
        item.code for item in verdict.violations
    }


def test_model_claimed_handoff_without_trusted_agent_mention_cannot_dispatch():
    observation = _observation()
    plan = compile_action_plan(observation, _context(explicit_agent_refs=()))
    assert plan.execution_actions == ()
    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "NEEDS_APPROVAL"
    assert "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY" in {
        item.code for item in verdict.violations
    }


def test_exact_agent_mention_does_not_let_bystander_dispatch_existing_work():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
    })]
    members = (*_members(), {
        "id": "human-intern",
        "name": "李四",
        "actorType": "human",
    })
    plan = compile_action_plan(observation, _context(
        author="李四",
        group_members=members,
        work_items=({
            "type": "candidate",
            "id": "candidate-a",
            "title": "整理客户风险报告",
            "created_by": "张三",
            "status": "pending",
        },),
    ))
    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "NEEDS_APPROVAL"
    assert "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY" in {
        item.code for item in verdict.violations
    }
    state_verdict = next(
        item for item in plan.verdicts if item.proposal_kind == "state"
    )
    # Recording the confirmed work is safe and auditable; executing it is the
    # separate privileged effect that remains blocked.
    assert state_verdict.verdict == "ACCEPT"


def test_non_authority_may_handoff_a_new_request_they_just_created():
    observation = _observation()
    members = (*_members(), {
        "id": "human-requester",
        "name": "李四",
        "actorType": "human",
    })
    plan = compile_action_plan(observation, _context(
        author="李四",
        group_members=members,
    ))
    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_auto_authorized_actor_may_dispatch_even_if_handoff_was_implicit():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "execution_directive": "proceed_now",
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="deliverable", operation="set", value="客户风险报告",
                semantic_key="deliverable", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="deadline", operation="set", value="周五 18:00",
                semantic_key="deadline", evidence_message_ids=["m1"],
            ),
            TaskFieldOperation(
                field="acceptance_criteria", operation="add",
                value="覆盖高风险客户并附证据",
                semantic_key="acceptance:risk_evidence",
                evidence_message_ids=["m1"],
            ),
        ],
    })]

    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
    ))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_auto_authorized_requester_may_dispatch_own_low_risk_new_work():
    observation = _observation()
    delta_data = observation.task_deltas[0].model_dump(mode="json")
    delta_data.update({
        "execution_commitment": "request_only",
        "execution_triggers": ["explicit_start"],
        "field_ops": [
            *delta_data["field_ops"],
            {
                "field": "deliverable",
                "operation": "set",
                "value": "客户风险报告",
                "semantic_key": "deliverable",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
                "reason": "用户明确请求报告交付",
            },
            {
                "field": "deadline",
                "operation": "set",
                "value": "周五 18:00",
                "semantic_key": "deadline",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
                "reason": "用户给出交付时间",
            },
            {
                "field": "acceptance_criteria",
                "operation": "add",
                "value": "覆盖高风险客户并附证据",
                "semantic_key": "acceptance:risk_evidence",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["m1"],
                "reason": "用户给出验收边界",
            },
        ],
    })
    observation.task_deltas = [ObservedTaskDelta.model_validate(delta_data)]
    members = (*_members(), {
        "id": "human-requester",
        "name": "李四",
        "actorType": "human",
    })

    plan = compile_action_plan(observation, _context(
        author="李四",
        formation_policy="auto_authorized",
        group_members=members,
        explicit_agent_refs=(),
    ))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_agent_handoff_cannot_execute_before_task_is_confirmed():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "formation_signal": "task_proposed",
    })]
    plan = compile_action_plan(observation, _context())
    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "NEEDS_REVISION"
    assert "EXECUTION_NOT_READY" in {
        item.code for item in verdict.violations
    }


def test_explicit_no_wait_can_execute_independent_part_of_blocked_work():
    observation = _observation()
    delta_data = observation.task_deltas[0].model_dump(mode="json")
    delta_data.update({
        "event_type": "update",
        "link_type": "task",
        "link_id": "task-a",
        "work_relation": "same_work",
        "execution_commitment": "approver_confirmation",
        "execution_trigger": "explicit_no_wait",
    })
    observation.task_deltas = [ObservedTaskDelta.model_validate(delta_data)]
    plan = compile_action_plan(observation, _context(
        formation_policy="auto_authorized",
        explicit_agent_refs=(),
        work_items=({
            "type": "task",
            "id": "task-a",
            "task_kind": "document_generation",
            "title": "整理客户风险报告",
            "deliverable": "可转发的客户更新",
            "deadline": "周五 18:00",
            "acceptance_criteria": ["覆盖高风险客户并附证据"],
            "status": "blocked",
            "evidence_message_ids": ["m0"],
            "has_unresolved_conflicts": False,
        },),
    ))

    verdict = next(
        item for item in plan.verdicts if item.proposal_id == "exec-1"
    )
    assert verdict.verdict == "ACCEPT"


def test_pending_candidate_accepts_collaborative_fact_updates():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
        "formation_signal": "task_proposed",
        "execution_commitment": "none",
    })]
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (),
    })
    plan = compile_action_plan(observation, _context(work_items=({
        "type": "candidate",
        "id": "candidate-a",
        "title": "整理客户风险报告",
        "status": "pending",
    },)))
    verdict = next(item for item in plan.verdicts if item.proposal_kind == "state")
    assert verdict.verdict == "ACCEPT"


def test_effect_executor_materializes_task_and_agent_task_once():
    observation = _observation()
    plan = compile_action_plan(observation, _context())
    store = RuntimeStateStore(group_members=list(_members()))
    message = ChatMessage(
        id="m1",
        groupId="g1",
        author="张三",
        text="请报告助手整理客户风险报告",
        timestamp="2026-08-18T10:00:00+08:00",
    )
    first = execute_action_plan(
        store,
        message,
        observation,
        IntentResult(),
        plan,
        {"provider": "test", "model": "test"},
    )
    second = execute_action_plan(
        store,
        message,
        observation,
        IntentResult(),
        plan,
        {"provider": "test", "model": "test"},
    )
    assert len(store.tasks) == 1
    assert len(store.agent_tasks) == 1
    assert store.agent_tasks[0]["status"] == "ready_to_dispatch"
    assert first["decision"]["action"] == "create_agent_task"
    assert second["duplicate"] is True


def test_agent_task_keeps_candidate_revision_after_promotion():
    observation = _observation()
    observation.task_deltas = [observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "candidate",
        "link_id": "candidate-a",
        "work_relation": "same_work",
    })]
    candidate = {
        "id": "candidate-a",
        "type": "candidate",
        "title": "整理客户风险报告",
        "created_by": "张三",
        "status": "pending",
        "revision": 3,
        "history": [],
        "evidence_message_ids": [],
    }
    plan = compile_action_plan(observation, _context(work_items=(candidate,)))
    store = RuntimeStateStore(group_members=list(_members()))
    store.candidates.append(dict(candidate))
    message = ChatMessage(
        id="m1", groupId="g1", author="张三",
        text="@报告助手 整理客户风险报告",
        timestamp="2026-08-18T10:00:00+08:00",
    )
    execute_action_plan(
        store, message, observation, IntentResult(), plan,
        {"provider": "test", "model": "test"},
    )
    assert store.agent_tasks[0]["source_track_id"] == "candidate-a"
    assert store.agent_tasks[0]["source_track_revision"] == 3


def test_source_revision_change_refreshes_pending_agent_task():
    observation = _observation()
    first_plan = compile_action_plan(observation, _context())
    store = RuntimeStateStore(group_members=list(_members()))
    first_message = ChatMessage(
        id="m1", groupId="g1", author="张三",
        text="@报告助手 整理客户风险报告",
        timestamp="2026-08-18T10:00:00+08:00",
    )
    execute_action_plan(
        store, first_message, observation, IntentResult(), first_plan,
        {"provider": "test", "model": "test"},
    )
    task = next(iter(store.tasks.values()))
    assert store.agent_tasks[0]["status"] == "ready_to_dispatch"

    next_operation = TaskFieldOperation(
        field="deadline",
        operation="set",
        value="明天 12:00",
        semantic_key="deadline",
        evidence_message_ids=["m2"],
    )
    next_delta = observation.task_deltas[0].model_copy(update={
        "event_type": "update",
        "link_type": "task",
        "link_id": task["id"],
        "work_relation": "same_work",
        "execution_commitment": "none",
        "field_ops": [next_operation],
        "evidence_message_ids": ["m2"],
    })
    next_observation = observation.model_copy(update={
        "message_id": "m2",
        "message_acts": [observation.message_acts[0].model_copy(update={
            "evidence_message_ids": ["m2"],
        })],
        "task_deltas": [next_delta],
        "proposals": ActionProposalSet(interaction=None),
    })
    next_plan = compile_action_plan(next_observation, _context(
        message_id="m2",
        work_items=({**task, "type": "task"},),
        explicit_agent_refs=(),
    ))
    next_message = ChatMessage(
        id="m2", groupId="g1", author="张三", text="截止改成明天中午",
        timestamp="2026-08-18T10:01:00+08:00",
    )
    execute_action_plan(
        store, next_message, next_observation, IntentResult(), next_plan,
        {"provider": "test", "model": "test"},
    )
    assert store.agent_tasks[0]["status"] == "ready_to_dispatch"
    assert store.agent_tasks[0]["dispatch_ready"] is True
    assert store.agent_tasks[0]["source_task_revision"] == task["revision"]
    assert store.agent_tasks[0]["deadline"] == "明天 12:00"


def test_decomposition_proposal_creates_planning_envelope():
    observation = _observation(execution_action="decompose_task")
    enriched_delta = observation.task_deltas[0].model_copy(update={
        "field_ops": [
            *observation.task_deltas[0].field_ops,
            TaskFieldOperation(
                field="objective",
                operation="set",
                value="形成可交付的客户风险报告",
                semantic_key="objective",
                evidence_message_ids=["m1"],
            ),
        ],
    })
    observation.task_deltas = [enriched_delta]
    execution = observation.proposals.execution[0].model_copy(update={
        "target_agent_refs": (),
    })
    observation.proposals = observation.proposals.model_copy(update={
        "execution": (execution,),
    })
    plan = compile_action_plan(observation, _context())
    assert plan.status == "ACCEPT"
    store = RuntimeStateStore(group_members=list(_members()))
    message = ChatMessage(
        id="m1", groupId="g1", author="张三", text="复杂任务",
        timestamp="2026-08-18T10:00:00+08:00",
    )
    execute_action_plan(
        store, message, observation, IntentResult(), plan,
        {"provider": "test", "model": "test"},
    )
    assert store.agent_tasks[0]["status"] == "ready_to_plan"
    assert store.agent_tasks[0]["planning_ready"] is True


def test_engine_v6_deterministic_query_replies_without_legacy_merger():
    engine = GMAgentEngineV6()
    result = asyncio.run(engine.ingest_message({
        "id": "m-date",
        "groupId": "g1",
        "author": "张三",
        "text": "今天是星期几",
        "timestamp": "2026-08-18T10:00:00+08:00",
    }, force_mock=True))
    assert result["action_plan"]["status"] == "ACCEPT"
    assert result["merge_result"]["decision"]["action"] == "direct_answer"
    assert result["model"]["state_merger_executed"] is False
    assert result["model"]["legacy_postprocessors_executed"] == 0
    assert result["model"]["provider_call_count"] == 0
    assert result["merge_result"]["llm_call"]["provider_call_count"] == 0


def test_v6_core_service_persists_and_relays_a_deterministic_reply(monkeypatch):
    monkeypatch.setenv("GM_AGENT_INTENT_PIPELINE_VERSION", "6")
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        event = {
            "eventId": "evt-v6",
            "tenantId": "tenant-v6",
            "platform": "test-im",
            "conversation": {"id": "group-v6", "name": "V6 测试群"},
            "messageId": "m-v6",
            "sender": {"id": "u1", "displayName": "张三"},
            "content": {"text": "今天是星期几"},
            "timestamp": "2026-08-18T10:00:00+08:00",
        }
        from gmagent.integration_schema import IMMessageEvent

        response = asyncio.run(core.ingest_im_event(
            IMMessageEvent.model_validate(event)
        ))
        analysis = response["analysis"]
        assert analysis["merge_result"]["decision"]["action"] == "direct_answer"
        assert analysis["snapshot"]["schemaVersion"] == "6.0"
        assert analysis["model"]["legacy_postprocessors_executed"] == 0
        assert response["emittedOutboxIds"]
