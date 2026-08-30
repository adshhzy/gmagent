from __future__ import annotations

import json

import pytest

from gmagent.intent_v65.action_wire_v69 import (
    project_sparse_action,
    scoped_sparse_action_schema,
)
from gmagent.intent_v65.action_grounding import validate_action_grounding
from gmagent.intent_v65.action_provider_payload_v691 import (
    compact_action_provider_payload,
)
from gmagent.intent_v65.output_budget import (
    action_output_budget,
    semantic_output_budget,
)
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_v69 import (
    build_sparse_semantic_schema,
    parse_sparse_semantic_output,
)
from gmagent.intent_v65.semantic_provider_payload_v692 import (
    compact_semantic_provider_payload,
)
from gmagent.intent_v65.semantic_wire_projection_v69 import project_sparse_observation


def _payload(*message_ids: str, with_work: bool = False) -> dict:
    work_items = (
        [{"type": "candidate", "id": "candidate-1", "title": "发布检查"}]
        if with_work else []
    )
    return {
        "messages": [
            {"message_id": item, "current_message": {"id": item}}
            for item in message_ids
        ],
        "recent_messages": [],
        "formation_history": [],
        "work_items": work_items,
        "active_work_index": [],
    }


def _wire_observation(message_index: int = 0) -> dict:
    return {
        "message_index": message_index,
        "message_acts": [{
            "act_type": "request",
            "semantic_kind": "durable_work",
            "requested_service": "work_execution",
            "durability": "durable",
        }],
        "task_deltas": [{
            "event_type": "create",
            "link_type": "new_intent",
            "link_id": None,
            "parent": None,
            "task_kind": "general",
            "required_capabilities": [],
            "formation_signal": "task_confirmed",
            "execution_commitment": "approver_confirmation",
            "commitment_evidence": ["explicit_start_request"],
            "delivery_coverage": "uncovered",
            "field_ops": [
                {
                    "field": "title", "operation": "set", "value": "整理发布清单",
                },
                {
                    "field": "constraints",
                    "operation": "add",
                    "value": "只使用公开资料",
                },
            ],
            "user_execution_plan": None,
            "prior_evidence_message_ids": [],
            "confidence": 0.95,
            "intent_key": "release-checklist",
        }],
        "context_links": [],
    }


def test_sparse_semantic_schema_removes_repeated_metadata() -> None:
    schema = build_sparse_semantic_schema(_payload("m1", "m2"))
    results = schema["properties"]["message_results"]
    assert results["minItems"] == results["maxItems"] == 2
    delta = results["items"]["properties"]["task_deltas"]["items"]
    assert "operation" not in delta["properties"]
    assert "work_relation" not in delta["properties"]
    assert "reason_codes" not in delta["properties"]
    assert "reason_summary" not in delta["properties"]
    operation = delta["properties"]["field_ops"]["items"]["properties"]
    assert "conflict_key" not in operation
    assert "reason" not in operation
    assert "evidence_message_ids" not in operation
    assert "schema_version" not in schema["properties"]
    assert "message_id" not in results["items"]["properties"]
    assert "execution_followup" not in results["items"]["properties"]
    assert set(results["items"]["required"]) == set(
        results["items"]["properties"]
    )
    assert "semantic_key" not in operation
    assert "target_fact_ids" not in operation
    scalar_rule = delta["properties"]["field_ops"]["items"]["allOf"][0]
    assert "add" not in scalar_rule["then"]["properties"]["operation"]["enum"]
def test_sparse_semantic_projection_restores_only_technical_metadata() -> None:
    payload = _payload("m1")
    schema = build_sparse_semantic_schema(payload)
    wire = {"message_results": [_wire_observation()]}
    validate_schema_data(wire, schema, error_prefix="test_sparse_semantic")

    result = parse_sparse_semantic_output(
        json.dumps(wire, ensure_ascii=False), payload, schema,
    )
    observation = result.message_results[0]
    delta = observation.task_deltas[0]
    assert observation.execution_followup == "none"
    assert delta.delivery_coverage == "uncovered"
    assert delta.operation == "propose_update"
    assert delta.work_relation == "independent_work"
    assert delta.evidence_message_ids == ["m1"]
    assert delta.reason_summary == ""
    assert delta.field_ops[0].semantic_key == "title"
    assert delta.field_ops[0].conflict_key == "scalar:title"
    assert delta.field_ops[0].reason == ""
    assert delta.field_ops[1].semantic_key == "constraints"
    assert observation.message_acts[0].evidence_message_ids == ["m1"]


def test_unlinked_session_refinement_cannot_create_durable_state() -> None:
    payload = _payload("m1")
    payload["session_agent_executions"] = [{
        "message_id": "old", "status": "ready_to_dispatch",
        "title": "比较两个方案",
    }]
    schema = build_sparse_semantic_schema(payload)
    item = _wire_observation()
    item["message_acts"][0].update({
        "semantic_kind": "task_update", "requested_service": "work_change",
        "durability": "session",
    })

    with pytest.raises(ValueError, match="is expected to be empty"):
        validate_schema_data(
            {"message_results": [item]}, schema,
            error_prefix="session_refinement_must_remain_ephemeral",
        )


def test_session_execution_is_a_typed_context_link_not_a_work_identity() -> None:
    payload = _payload("m2")
    payload["session_agent_executions"] = [{
        "message_id": "m1", "status": "ready_to_dispatch",
        "title": "比较两个方案",
    }]
    schema = build_sparse_semantic_schema(payload)
    item = _wire_observation()
    item["task_deltas"] = []
    item["context_links"] = [{
        "link_type": "session_execution", "link_id": "m1",
        "relation": "references", "confidence": 1.0,
    }]

    validate_schema_data(
        {"message_results": [item]}, schema, error_prefix="session_link",
    )
    observation = project_sparse_observation(item, payload)
    assert observation.context_links[0].link_type == "session_execution"
    assert observation.context_links[0].task_title == "比较两个方案"


def test_agent_execution_linked_to_session_cannot_create_new_work() -> None:
    payload = _payload("m2")
    payload["session_agent_executions"] = [{"message_id": "m1", "title": "比较"}]
    schema = build_sparse_semantic_schema(payload)
    item = _wire_observation()
    item["message_acts"][0].update({
        "semantic_kind": "one_shot_action", "requested_service": "agent_execution",
        "durability": "session",
    })
    item["context_links"] = [{
        "link_type": "session_execution", "link_id": "m1",
        "relation": "references", "confidence": 1.0,
    }]

    with pytest.raises(ValueError, match="is expected to be empty"):
        validate_schema_data(
            {"message_results": [item]}, schema,
            error_prefix="linked_agent_execution_must_remain_ephemeral",
        )


def test_sparse_semantic_projection_preserves_prior_cancellation_evidence() -> None:
    payload = _payload("m2", with_work=True)
    item = _wire_observation()
    item["task_deltas"] = [{
        **item["task_deltas"][0],
        "event_type": "cancel",
        "link_type": "candidate",
        "link_id": "candidate-1",
        "formation_signal": "task_rejected",
        "execution_commitment": "cancellation",
        "commitment_evidence": ["none"],
        "field_ops": [],
        "prior_evidence_message_ids": ["m1"],
    }]
    payload["recent_messages"] = [{"id": "m1"}]
    schema = build_sparse_semantic_schema(payload)
    wire = {"message_results": [item]}
    result = parse_sparse_semantic_output(
        json.dumps(wire, ensure_ascii=False), payload, schema,
    )
    assert result.message_results[0].task_deltas[0].evidence_message_ids == [
        "m2", "m1",
    ]


def test_sparse_action_schema_and_projection_remove_audit_mirrors() -> None:
    payload = _payload("m1")
    semantic_schema = build_sparse_semantic_schema(payload)
    semantic = parse_sparse_semantic_output(
        json.dumps({
            "message_results": [_wire_observation()],
        }, ensure_ascii=False),
        payload,
        semantic_schema,
    ).message_results[0]
    action_schema = scoped_sparse_action_schema(semantic, {
        "group_directory": [{"id": "human-1", "actor_type": "human"}],
        "trusted_action_facts": {},
    })
    participation = action_schema["properties"]["participation"]["properties"]
    assert set(participation) == {
        "disposition", "basis", "human_coverage", "silence_risk",
        "participation_window", "action_novelty", "interruption_cost",
        "basis_summary",
    }
    assert participation["basis_summary"]["maxLength"] == 180
    readiness = action_schema["properties"]["work_readiness"]["items"][
        "properties"
    ]
    assert "summary" not in readiness
    assert "evidence_message_ids" not in readiness
    assert "confidence" not in readiness

    raw = {
        "participation": {
            "disposition": "silent",
            "basis": "no_added_value",
            "human_coverage": "covered_by_human",
            "participation_window": "already_satisfied",
            "action_novelty": "duplicate",
            "silence_risk": "none",
            "interruption_cost": "low",
            "basis_summary": "已有明确的人类执行者。",
        },
        "work_readiness": [{
            "source_delta_index": 0,
            "status": "ready",
            "collaboration_state": "executing",
            "gaps": [],
        }],
        "interaction": None,
        "execution": [],
    }
    validate_schema_data(raw, action_schema, error_prefix="test_sparse_action")
    decision = project_sparse_action(raw, semantic)
    assert decision.message_id == "m1"
    assert decision.participation.necessity == "none"
    assert decision.participation.presentation == "none"
    assert decision.participation.basis_summary == "已有明确的人类执行者。"
    assert decision.work_readiness[0].evidence_message_ids == ("m1",)
    assert not decision.proposals.execution


def test_sparse_action_preserves_one_bounded_decision_basis() -> None:
    payload = _payload("m1")
    schema = build_sparse_semantic_schema(payload)
    observation = parse_sparse_semantic_output(
        json.dumps({
            "message_results": [_wire_observation()],
        }, ensure_ascii=False),
        payload,
        schema,
    ).message_results[0]
    decision = project_sparse_action({
        "participation": {
            "disposition": "act_now",
            "basis": "urgent_risk",
            "human_coverage": "none",
            "participation_window": "now",
            "action_novelty": "new",
            "silence_risk": "high",
            "interruption_cost": "low",
            "basis_summary": "风险尚无人处理，需要立即提醒回滚边界。",
        },
        "work_readiness": [{
            "source_delta_index": 0,
            "status": "ready",
            "collaboration_state": "actionable",
            "gaps": [],
        }],
        "interaction": {
            "action": "risk_reminder",
            "purpose": "warn_risk",
            "timing_basis": "urgent_risk",
            "target_scope": "group",
            "source_delta_indexes": [0],
            "target_agent_refs": [],
            "message_draft": "请先确认回滚边界。",
        },
        "execution": [],
    }, observation)

    assert decision.participation.basis_summary == (
        "风险尚无人处理，需要立即提醒回滚边界。"
    )
    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids={"m1"},
    )


def test_v691_action_payload_is_cache_ordered_and_removes_mirrors() -> None:
    payload = {
        "current_message": {
            "id": "m1", "text": "请处理", "revision": 7,
        },
        "group_directory": [{"id": "agent-1", "actor_type": "agent"}],
        "policy_context": {"formation_policy": "auto_authorized"},
        "trusted_action_facts": {"actor_has_decision_authority": True},
        "work_items": [{"type": "task", "id": "t1", "title": "检查"}],
        "collaboration_context": {
            "message_signals": [{"act_type": "request"}],
            "work_milestones": [{"delta_index": 0}],
            "linked_work_facts": [{"id": "t1"}],
            "authority_facts": {"actor_has_decision_authority": True},
            "coverage_facts": {"linked_execution_owner_present": False},
            "execution_coverage_by_delta": [{
                "delta_index": 0,
                "structured_execution_coverage": False,
            }],
            "current_exclusive_changes": [],
        },
        "semantic_observation": {
            "message_id": "m1",
            "message_acts": [{
                "act_type": "request", "semantic_kind": "durable_work",
                "requested_service": "work_execution", "durability": "durable",
                "confidence": 0.9, "evidence_message_ids": ["m1"],
            }],
            "task_deltas": [{
                "event_type": "create", "operation": "propose_update",
                "link_type": "new_intent", "link_id": None,
                "work_relation": "independent_work", "task_kind": "general",
                "required_capabilities": [], "formation_signal": "task_proposed",
                "execution_commitment": "request_only",
                "commitment_evidence": ["none"], "user_execution_plan": None,
                "intent_key": "check", "evidence_message_ids": ["m1"],
                "reason_codes": [], "reason_summary": "",
                "field_ops": [{
                    "field": "title", "operation": "set", "value": "检查",
                    "semantic_key": "title", "conflict_key": "scalar:title",
                    "target_fact_ids": [], "evidence_message_ids": ["m1"],
                    "reason": "",
                }],
            }],
            "context_links": [],
        },
        "recent_messages": [],
        "recent_interventions": [],
        "open_participation_obligations": [],
    }
    compact = compact_action_provider_payload(payload)
    assert list(compact)[:2] == ["policy_context", "group_directory"]
    assert list(compact)[-1] == "current_message"
    assert "revision" not in compact["current_message"]
    context = compact["collaboration_context"]
    assert "message_signals" not in context
    assert "linked_work_facts" not in context
    assert "execution_coverage_by_delta" in context
    delta = compact["semantic_observation"]["task_deltas"][0]
    assert "operation" not in delta
    assert "reason_summary" not in delta
    assert "semantic_key" not in delta["field_ops"][0]


def test_v692_semantic_payload_is_cache_ordered_and_deduplicated() -> None:
    payload = {
        "skill": "technical-only",
        "contract_version": "6.5",
        "context_limits": {"max_work_items": 3},
        "policy_context": {"formation_policy": "auto_authorized"},
        "external_facts": {"timezone": "Asia/Shanghai"},
        "group_directory": [{"id": "agent-1", "name": "报告助手"}],
        "work_items": [{"type": "candidate", "id": "c1", "title": "报告"}],
        "active_work_index": [
            {"type": "candidate", "id": "c1", "title": "报告"},
            {"type": "task", "id": "t2", "title": "发布"},
        ],
        "session_agent_executions": [{
            "message_id": "old", "status": "ready_to_dispatch",
            "target_agent": "报告助手", "title": "整理报告",
        }],
        "recent_messages": [{"id": "old", "text": "前文"}],
        "formation_history": [],
        "messages": [{
            "message_id": "long-message-id",
            "current_message": {
                "id": "long-message-id", "author": "小周", "text": "请整理",
                "mentions": [], "thread_id": None,
            },
            "candidate_work_refs": ["candidate:c1", "task:t2"],
            "matched_work_refs": ["candidate:c1"],
            "candidate_work_matches": [{
                "work_ref": "candidate:c1", "reasons": ["exact_title"],
            }],
        }],
        "structured_retry_feedback": {"failure_category": "invalid_json"},
    }

    compact = compact_semantic_provider_payload(payload)

    assert list(compact)[:3] == [
        "policy_context", "external_facts", "group_directory",
    ]
    assert list(compact)[-1] == "structured_retry_feedback"
    assert "skill" not in compact and "context_limits" not in compact
    assert compact["active_work_index"] == [
        {"type": "task", "id": "t2", "title": "发布"},
    ]
    assert compact["session_agent_executions"][0]["message_id"] == "old"
    message = compact["messages"][0]
    assert message["message_index"] == 0
    assert message["current_message"]["id"] == "long-message-id"
    assert message["work_candidates"] == [
        {"ref": "candidate:c1", "matched": True, "match_reasons": ["exact_title"]},
        {"ref": "task:t2"},
    ]


def test_v692_semantic_payload_hides_unrecalled_active_identities() -> None:
    payload = _payload("m1")
    payload["active_work_index"] = [
        {"type": "task", "id": "unrelated", "title": "其他工作"},
    ]
    payload["messages"][0]["candidate_work_refs"] = []

    compact = compact_semantic_provider_payload(payload)

    assert "active_work_index" not in compact


def test_sparse_output_budgets_are_bounded_and_configurable(monkeypatch) -> None:
    assert semantic_output_budget(_payload("m1")) == 2_304
    assert action_output_budget({"semantic_observation": {"task_deltas": []}}) == 1_408
    monkeypatch.setenv("GM_AGENT_SEMANTIC_MAX_OUTPUT_TOKENS", "900")
    monkeypatch.setenv("GM_AGENT_ACTION_MAX_OUTPUT_TOKENS", "700")
    assert semantic_output_budget(_payload("m1")) == 900
    assert action_output_budget({}) == 700
