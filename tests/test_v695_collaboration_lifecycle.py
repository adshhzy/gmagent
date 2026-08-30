from __future__ import annotations

import json

import pytest

from gmagent.application.execution_envelope import execution_envelopes
from gmagent.action_protocol.contracts import ValidationContext
from gmagent.action_protocol.state_compiler import derive_state_proposals
from gmagent.action_protocol.validators.readiness import validate_readiness
from gmagent.action_protocol.validators.risk import validate_risk
from gmagent.action_protocol.validators.execution_authority import (
    validate_execution_authority,
)
from gmagent.domain_contracts import ExecutionProposal
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from gmagent.intent_v65.action_envelope import parse_action_envelope_data
from gmagent.intent_v65.answer_grounding import validate_answer_grounding
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_wire_v69 import scoped_sparse_action_schema
from gmagent.intent_v65.contracts import SemanticObservation
from gmagent.intent_v65.execution_envelope_scope import scoped_runtime_facts
from gmagent.intent_v65.semantic_wire_v69 import (
    build_sparse_semantic_schema,
    parse_sparse_semantic_output,
)
from gmagent.intent_v65.action_revision_suggestion import (
    constrain_safe_suggestion,
)
from gmagent.runtime.agent_task_lifecycle import cancel_linked_agent_tasks


class _Store:
    candidates: list[dict] = []
    agent_tasks = [
        {
            "id": "agt-running", "source_task_id": "task-1",
            "status": "running", "execution_status": "running",
            "target_agent": "数据分析助手", "revision": 3,
            "execution_progress": 0.62,
            "execution_summary": "正在校验风险标签",
            "updated_at": "2026-08-28T09:00:00Z",
        },
        {
            "id": "agt-failed", "source_task_id": "task-2",
            "status": "failed", "execution_status": "failed",
            "target_agent": "研发诊断助手", "revision": 2,
            "execution_error": "访问令牌缺少只读权限",
            "updated_at": "2026-08-28T08:00:00Z",
        },
        {
            "id": "agt-complete", "source_task_id": "task-3",
            "status": "completed", "execution_status": "completed",
            "target_agent": "内容写作助手", "revision": 4,
            "execution_result": {
                "summary": "报告已交付", "artifact_url": "artifact://report-v4",
            },
            "updated_at": "2026-08-28T07:00:00Z",
        },
    ]


def _payload() -> dict:
    return {
        "messages": [{"message_id": "m1", "current_message": {"id": "m1"}}],
        "recent_messages": [], "formation_history": [],
        "work_items": [{"type": "task", "id": "task-1", "title": "风险日报"}],
        "active_work_index": [],
    }


def _observation(
    *, coverage: str = "uncovered", followup: str = "none",
    event_type: str = "update",
):
    payload = _payload()
    raw = {"message_results": [{
        "message_index": 0,
        "execution_followup": followup,
        "message_acts": [{
            "act_type": "request", "semantic_kind": "task_update",
            "requested_service": "work_execution", "durability": "durable",
        }],
        "task_deltas": [{
            "event_type": event_type, "link_type": "task", "link_id": "task-1",
            "parent": None, "task_kind": "general", "required_capabilities": [],
            "formation_signal": "task_confirmed",
            "execution_commitment": "approver_confirmation",
            "commitment_evidence": ["explicit_start_request"],
            "delivery_coverage": coverage,
            "field_ops": [{
                "field": "deliverable", "operation": "set", "value": "风险日报",
            }],
            "user_execution_plan": None, "prior_evidence_message_ids": [],
            "confidence": 0.95, "intent_key": "risk-daily",
        }],
        "context_links": [],
    }]}
    schema = build_sparse_semantic_schema(payload)
    return parse_sparse_semantic_output(
        json.dumps(raw, ensure_ascii=False), payload, schema,
    ).message_results[0]


def _execution_actions(schema: dict) -> set[str]:
    return {
        action
        for variant in schema["properties"]["execution"]["items"]["anyOf"]
        for action in variant["properties"]["action"]["enum"]
    }


def test_semantic_human_coverage_is_decided_by_action_arbiter() -> None:
    facts = {
        "trusted_action_facts": {
            "gm_explicitly_addressed": False, "explicit_agent_refs": [],
        },
        "collaboration_context": {"current_exclusive_changes": []},
    }
    assert action_arbitration_reason(
        _observation(coverage="fully_covered"), action_payload=facts,
    ) == "formation_decision"
    assert action_arbitration_reason(
        _observation(coverage="integration_uncovered"), action_payload=facts,
    ) == "formation_decision"


def test_execution_followup_keeps_queries_and_replacement_in_typed_action_lane() -> None:
    running = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
            "actor_has_decision_authority": True,
        },
    }
    query = _observation(followup="status_query")
    assert action_arbitration_reason(query, action_payload=running) == (
        "execution_followup:status_query"
    )
    assert scoped_action_schema(query, running)["properties"]["execution"][
        "maxItems"
    ] == 0

    cancel = _observation(followup="cancel", event_type="cancel")
    assert _execution_actions(scoped_action_schema(cancel, running)) == {
        "stop_execution",
    }
    reassign = _observation(followup="reassign")
    reassign_schema = scoped_action_schema(reassign, running)
    assert "dispatch_agent" in _execution_actions(reassign_schema)
    assert "anyOf" in reassign_schema["properties"]["interaction"]
    destructive = _observation(followup="destructive_change")
    assert _execution_actions(scoped_action_schema(destructive, running)) == {
        "decompose_task", "stop_execution",
    }


def test_ambiguous_active_work_change_wakes_the_arbiter_without_text_rules() -> None:
    base = _observation(followup="none").model_copy(update={
        "task_deltas": [],
    })
    act = base.message_acts[0].model_copy(update={
        "act_type": "refine", "semantic_kind": "task_update",
        "requested_service": "work_change",
    })
    link = base.context_links
    if not link:
        from gmagent.task_delta_contract import IntentContextLink
        link = (
            IntentContextLink(
                link_type="task", link_id="task-1", task_title="任务一",
                relation="references", reason_codes=(), confidence=1.0,
            ),
            IntentContextLink(
                link_type="task", link_id="task-2", task_title="任务二",
                relation="references", reason_codes=(), confidence=1.0,
            ),
        )
    observation = base.model_copy(update={
        "message_acts": [act], "context_links": link,
    })
    payload = {"trusted_action_facts": {
        "active_execution_work_refs": ["task:task-1", "task:task-2"],
    }}

    assert action_arbitration_reason(
        observation, action_payload=payload,
    ) == "ambiguous_active_execution_reference"


def test_runtime_envelope_is_a_live_source_for_a_lifecycle_answer() -> None:
    observation = _observation(followup="status_query").model_copy(update={
        "message_acts": [
            _observation().message_acts[0].model_copy(update={
                "act_type": "question", "semantic_kind": "realtime_query",
                "requested_service": "information",
            }),
        ],
        "task_deltas": [],
    })
    decision = parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "necessity": "required", "timing": "now",
            "basis": "answerable_question", "human_coverage": "none",
            "presentation": "brief", "preferred_actions": ["direct_answer"],
            "work_delta_indexes": [], "silence_risk": "high",
            "interruption_cost": "low", "basis_evidence_message_ids": ["m1"],
            "basis_summary": "用户追问运行进度。", "confidence": 1.0,
        },
        "work_readiness": [],
        "interaction": {
            "action": "direct_answer", "timing_basis": "explicit_user_question",
            "target_scope": "group", "source_delta_indexes": [],
            "target_agent_refs": [], "evidence_message_ids": ["m1"],
            "reason_code": "answer_request", "message_draft": "当前进度 62%。",
            "confidence": 1.0,
        },
        "execution": [],
    })

    validate_answer_grounding(decision, observation, {
        "trusted_action_facts": {
            "execution_envelopes": [{"status": "running", "progress": 0.62}],
        },
    })


def test_explicit_agent_service_sparse_schema_is_json_serializable() -> None:
    """Sequential capability scopes must not create a self-reference."""

    observation = SemanticObservation.model_validate({
        "message_id": "m-query",
        "execution_followup": "none",
        "message_acts": [{
            "act_type": "request",
            "semantic_kind": "one_shot_action",
            "requested_service": "agent_execution",
            "durability": "immediate",
            "evidence_message_ids": ["m-query"],
        }],
        "task_deltas": [],
        "context_links": [],
    })
    payload = {
        "group_directory": [{
            "actor_id": "agent-query", "actor_type": "agent",
        }],
        "trusted_action_facts": {
            "explicit_agent_refs": ["agent-query"],
        },
    }

    schema = scoped_sparse_action_schema(observation, payload)
    encoded = json.loads(json.dumps(schema))

    variants = encoded["properties"]["execution"]["items"]["anyOf"]
    assert [
        action
        for variant in variants
        for action in variant["properties"]["action"]["enum"]
    ] == ["invoke_agent"]


def test_compatible_update_does_not_erase_an_independent_child_execution() -> None:
    observation = _observation(followup="compatible_update")
    # One existing update alone is still mechanically quiet when it can
    # refresh an exact pending envelope; the lifecycle enum itself must leave
    # actions available so the later all-delta scope can distinguish a mixed
    # message containing a second new child.
    payload = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": [],
            "refreshable_execution_work_refs": [],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
    }
    assert "dispatch_agent" in _execution_actions(
        scoped_action_schema(observation, payload)
    )


def test_empty_existing_update_is_an_action_source_not_a_state_revision() -> None:
    observation = _observation(followup="compatible_update")
    empty_delta = observation.task_deltas[0].model_copy(update={
        "field_ops": (),
    })
    observation = observation.model_copy(update={
        "task_deltas": (empty_delta,),
    })
    context = ValidationContext(
        message_id="m1", group_id="g1", author="项目负责人林岚",
        work_items=({"type": "task", "id": "task-1", "title": "风险日报"},),
    )
    assert derive_state_proposals(observation, context) == ()

    payload = {
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "trusted_action_facts": {
            "active_execution_work_refs": ["task:task-1"],
            "refreshable_execution_work_refs": ["task:task-1"],
            "explicit_agent_refs": [], "gm_explicitly_addressed": False,
        },
        "collaboration_context": {"current_exclusive_changes": []},
    }
    readiness = scoped_action_schema(observation, payload)["properties"][
        "work_readiness"
    ]["items"]
    assert "allOf" not in readiness
    assert "executing" in readiness["properties"]["collaboration_state"]["enum"]


def test_execution_envelope_exposes_only_bounded_authoritative_runtime_facts() -> None:
    values = execution_envelopes(_Store())
    by_id = {item["agent_task_id"]: item for item in values}
    assert by_id["agt-running"]["available_operations"] == [
        "status_query", "compatible_update", "cancel", "reassign",
        "destructive_change",
    ]
    assert by_id["agt-failed"]["failure"] == "访问令牌缺少只读权限"
    assert by_id["agt-complete"]["result"]["artifact_url"] == (
        "artifact://report-v4"
    )
    scoped = scoped_runtime_facts(
        _observation(followup="status_query"), {"execution_envelopes": values},
    )
    assert [item["agent_task_id"] for item in scoped["execution_envelopes"]] == [
        "agt-running"
    ]


def test_cancelled_work_mechanically_cancels_linked_nonterminal_agent_task() -> None:
    tasks = [dict(_Store.agent_tasks[0]), dict(_Store.agent_tasks[2])]
    cancel_linked_agent_tasks(
        tasks, source_kind="task", source_id="task-1", message_id="m1",
        updated_at="2026-08-28T10:00:00Z",
    )
    assert tasks[0]["status"] == tasks[0]["execution_status"] == "cancelled"
    assert tasks[1]["status"] == "completed"


def test_revision_suggestion_respects_a_lifecycle_closed_interaction_lane() -> None:
    schema = {
        "properties": {
            "interaction": {"type": "null"},
            "execution": {"type": "array", "maxItems": 0},
            "participation": {"properties": {}},
        },
    }

    constrain_safe_suggestion(schema, {"rejected_verdicts": []})

    assert schema["properties"]["interaction"] == {"type": "null"}


def _execution_proposal(
    action: str = "dispatch_agent", effect_level: str = "internal_reversible",
) -> ExecutionProposal:
    return ExecutionProposal(
        proposal_id="exec-1", action=action, source_delta_indexes=(0,),
        target_agent_refs=("agent-engineering",), required_capabilities=(),
        effect_level=effect_level, instruction=None, evidence_message_ids=("m1",),
        reason_code="lifecycle_test", confidence=1.0,
    )


def test_authorized_stop_is_not_forced_into_a_second_approval_loop() -> None:
    assert validate_risk(
        _execution_proposal("stop_execution", "destructive")
    ) == ()


def test_failed_exact_execution_envelope_is_readiness_for_retry_only() -> None:
    observation = _observation(followup="retry")
    context = ValidationContext(
        message_id="m1", group_id="g1", author="项目负责人林岚",
        execution_envelopes=({
            "agent_task_id": "agt-failed",
            "source_work_refs": ["task:task-1"],
            "status": "failed", "available_operations": ["retry"],
        },),
    )
    proposal = _execution_proposal()
    assert validate_readiness(
        proposal, list(observation.task_deltas), context,
        execution_followup="retry", resolved_work_ref="task:task-1",
    ) == ()
    assert validate_readiness(
        proposal, list(observation.task_deltas), context,
        execution_followup="retry", resolved_work_ref="task:other",
    )


def test_authorized_retry_does_not_depend_on_a_singular_commitment_label() -> None:
    observation = _observation(followup="retry")
    context = ValidationContext(
        message_id="m1", group_id="g1", author="项目负责人林岚",
        group_members=({
            "name": "项目负责人林岚", "role": "decision_maker",
            "decision_authority": True,
        },),
        work_items=({"type": "task", "id": "task-1"},),
        execution_envelopes=({
            "source_work_refs": ["task:task-1"],
            "status": "failed", "available_operations": ["retry"],
        },),
    )

    assert validate_execution_authority(
        _execution_proposal(), context,
        source_commitments=("proposer_commitment",),
        source_deltas=tuple(observation.task_deltas),
        resolved_work_ref="task:task-1", execution_followup="retry",
    ) == ()


def test_authorized_destructive_revision_can_stop_exact_active_envelope() -> None:
    observation = _observation(followup="destructive_change")
    context = ValidationContext(
        message_id="m1", group_id="g1", author="项目负责人林岚",
        group_members=({
            "name": "项目负责人林岚", "role": "decision_maker",
            "decision_authority": True,
        },),
        execution_envelopes=({
            "agent_task_id": "agt-running",
            "source_work_refs": ["task:task-1"],
            "status": "running",
            "available_operations": ["destructive_change"],
        },),
    )
    assert validate_execution_authority(
        _execution_proposal("stop_execution"), context,
        source_commitments=("approver_confirmation",),
        source_deltas=tuple(observation.task_deltas),
        resolved_work_ref="task:task-1",
        execution_followup="destructive_change",
    ) == ()


def test_new_work_explicit_start_cannot_remain_only_proposed() -> None:
    observation = _observation()
    delta = observation.task_deltas[0]
    with pytest.raises(ValueError, match="explicit current start"):
        type(delta).model_validate({
            **delta.model_dump(mode="json"),
            "link_type": "new_intent", "link_id": None,
            "event_type": "create", "work_relation": "independent_work",
            "formation_signal": "task_proposed",
            "commitment_evidence": ["explicit_start_request"],
            "field_ops": [{
                "field": "title", "operation": "set", "value": "新任务",
                "semantic_key": "title", "conflict_key": "scalar:title",
                "target_fact_ids": [], "evidence_message_ids": ["m1"],
                "reason": "",
            }],
        })
