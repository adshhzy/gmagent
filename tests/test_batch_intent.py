from __future__ import annotations

import asyncio
import json

import pytest

from gmagent.batch_intent import (
    BATCH_TASK_DELTA_OUTPUT_SCHEMA,
    BatchIntentResult,
    BatchIntentValidationError,
    _repair_common_batch_json_syntax,
    _parse_batch_intent_output,
    _parse_batch_task_delta_output,
    run_batch_intent_skill,
    validate_batch_intent_result,
)
from gmagent.engine import (
    _bind_batch_goal_target,
    _reconcile_batch_task_target,
    _repair_batch_adjacent_answer_links,
    _repair_adjacent_goal_context_link,
)
from gmagent.schema import (
    ChatMessage,
    MessageAct,
    StructuredTaskDescription,
    TaskEvent,
    empty_intent_result,
)


def _payload() -> dict:
    return {
        "recent_messages": [{"id": "history-1"}],
        "messages": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "current_message": {"id": "msg-1"},
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "current_message": {"id": "msg-2"},
            },
        ],
    }


def test_required_task_projection_is_a_semantic_batch_invariant() -> None:
    payload = _payload()
    payload["task_projection_required_message_ids"] = ["msg-1"]
    result = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": empty_intent_result("missing"),
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": empty_intent_result("none"),
            },
        ],
    })

    with pytest.raises(
        BatchIntentValidationError,
        match="required_task_projection_missing:msg-1",
    ):
        validate_batch_intent_result(payload, result)


def test_batch_task_delta_v3_adapts_each_message_without_fact_duplication() -> None:
    nested = {
        "schema_version": "3.0",
        "is_task_related": True,
        "message_role_in_task": "new_task",
        "task_deltas": [{
            "event_type": "create",
            "operation": "propose_update",
            "link_type": "new_intent",
            "link_id": None,
            "formation_signal": "task_proposed",
            "field_ops": [{
                "field": "title",
                "operation": "set",
                "value": "周报任务",
                "semantic_key": "title",
                "conflict_key": None,
                "target_fact_ids": [],
                "evidence_message_ids": ["msg-1"],
                "reason": "明确任务",
            }],
            "user_execution_plan": None,
            "evidence_message_ids": ["msg-1"],
            "reason_codes": ["explicit_task_request"],
            "reason_summary": "明确周报需求",
            "confidence": 0.9,
        }],
        "context_links": [],
        "collaboration_signal": {
            "kind": "none", "target_user": None,
            "target_scope": "agent_only", "urgency": "low",
            "reason_codes": [], "reason": "", "confidence": 1,
        },
        "execution_decision": {
            "action": "skip", "request_target": "unspecified",
            "addressing_basis": "none", "kind": "none",
            "context_mode": "full_context", "retrieval_scope": "current_scope",
            "retrieval_query": "", "reason_codes": [], "reason": "",
            "confidence": 1,
        },
    }
    raw = json.dumps({
        "schema_version": "4.0",
        "message_results": [{
            "message_id": "msg-1",
            "sequence": 1,
            "event_intent_keys": ["weekly"],
            "intent_result": nested,
        }],
    }, ensure_ascii=False)

    parsed = _parse_batch_task_delta_output(raw)
    event = parsed.message_results[0].intent_result.task_events[0]
    assert event.task_description.title == "周报任务"
    assert parsed.message_results[0].intent_result.canonical_task_deltas
    delta_schema = (
        BATCH_TASK_DELTA_OUTPUT_SCHEMA["properties"]["message_results"]
        ["items"]["properties"]["intent_result"]["properties"]
        ["task_deltas"]["items"]["properties"]
    )
    assert "task_description" not in delta_schema
    assert "field_ops" in delta_schema


def test_batch_validator_requires_exact_message_order_and_coverage() -> None:
    result = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": empty_intent_result().model_dump(),
            },
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": empty_intent_result().model_dump(),
            },
        ],
    })

    with pytest.raises(
        BatchIntentValidationError,
        match="message_coverage_or_order_mismatch",
    ):
        validate_batch_intent_result(_payload(), result)


def test_batch_skill_retries_once_before_serial_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_structured(payload, **kwargs):
        captured.update(kwargs)
        return BatchIntentResult.model_validate({
            "schema_version": "3.0",
            "message_results": [
                {
                    "message_id": item["message_id"],
                    "sequence": item["sequence"],
                    "event_intent_keys": [],
                    "intent_result": empty_intent_result().model_dump(),
                }
                for item in payload["messages"]
            ],
        }), {}

    monkeypatch.setattr("gmagent.batch_intent.run_structured_skill", fake_structured)
    asyncio.run(run_batch_intent_skill(_payload(), force_mock=False, model="test"))

    assert captured["retry_limit"] == 1


def test_batch_skill_restores_server_owned_sequence_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_structured(payload, **_kwargs):
        return BatchIntentResult.model_validate({
            "schema_version": "3.0",
            "message_results": [
                {
                    "message_id": "msg-2",
                    "sequence": 2,
                    "event_intent_keys": [],
                    "intent_result": empty_intent_result().model_dump(),
                },
                {
                    "message_id": "msg-1",
                    "sequence": 2,
                    "event_intent_keys": [],
                    "intent_result": empty_intent_result().model_dump(),
                },
            ],
        }), {}

    monkeypatch.setattr("gmagent.batch_intent.run_structured_skill", fake_structured)
    result, meta = asyncio.run(
        run_batch_intent_skill(_payload(), force_mock=False, model="test")
    )

    assert [item.message_id for item in result.message_results] == ["msg-1", "msg-2"]
    assert [item.sequence for item in result.message_results] == [1, 2]
    assert "batch_intent_envelope:restored_input_order" in meta["schema_repairs"]
    assert "batch_intent_envelope:restored_sequence:msg-1" in meta["schema_repairs"]


def test_batch_skill_restores_current_message_event_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_structured(payload, **_kwargs):
        first_intent = empty_intent_result().model_copy(deep=True)
        first_intent.is_task_related = True
        first_intent.task_events = [TaskEvent(
            event_type="update",
            operation="propose_update",
            affected_fields=["risk"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(
                title="支付事故",
                risks=["失败率仍在上升"],
            ),
            # Provider retained useful prior evidence but omitted the envelope's
            # current message, which is server-owned provenance.
            evidence_message_ids=["history-1"],
            reason_codes=["risk_or_blocker"],
            confidence=0.9,
        )]
        return BatchIntentResult.model_validate({
            "schema_version": "3.0",
            "message_results": [
                {
                    "message_id": "msg-1",
                    "sequence": 1,
                    "event_intent_keys": ["payment-incident"],
                    "intent_result": first_intent.model_dump(),
                },
                {
                    "message_id": "msg-2",
                    "sequence": 2,
                    "event_intent_keys": [],
                    "intent_result": empty_intent_result().model_dump(),
                },
            ],
        }), {}

    monkeypatch.setattr("gmagent.batch_intent.run_structured_skill", fake_structured)
    result, meta = asyncio.run(
        run_batch_intent_skill(_payload(), force_mock=False, model="test")
    )

    evidence = result.message_results[0].intent_result.task_events[0].evidence_message_ids
    assert evidence == ["history-1", "msg-1"]
    assert (
        "batch_intent_envelope:restored_current_event_evidence:msg-1:1"
        in meta["schema_repairs"]
    )


def test_batch_skill_deduplicates_only_equivalent_provider_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_structured(payload, **_kwargs):
        first = {
            "message_id": "msg-1",
            "sequence": 1,
            "event_intent_keys": [],
            "intent_result": empty_intent_result().model_dump(),
        }
        return BatchIntentResult.model_validate({
            "schema_version": "3.0",
            "message_results": [
                first,
                {**first, "sequence": 999},
                {
                    "message_id": "msg-2",
                    "sequence": 2,
                    "event_intent_keys": [],
                    "intent_result": empty_intent_result().model_dump(),
                },
            ],
        }), {}

    monkeypatch.setattr("gmagent.batch_intent.run_structured_skill", fake_structured)
    result, meta = asyncio.run(
        run_batch_intent_skill(_payload(), force_mock=False, model="test")
    )

    assert [item.message_id for item in result.message_results] == ["msg-1", "msg-2"]
    assert "batch_intent_envelope:deduplicated_equivalent_result:msg-1" in (
        meta["schema_repairs"]
    )


def test_batch_goal_key_alias_is_bound_to_generated_runtime_id() -> None:
    act = MessageAct(
        act_type="inform",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id="payment-incident",
        goal_key="payment-incident",
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )

    repair = _bind_batch_goal_target(
        act,
        target_goal_id="goal_runtime_123",
        message_id="msg-2",
    )

    assert act.link_id == "goal_runtime_123"
    assert repair == {
        "message_id": "msg-2",
        "goal_key": "payment-incident",
        "target_goal_id": "goal_runtime_123",
        "repair": "semantic_goal_key_to_runtime_id",
    }


def test_batch_goal_spelling_alias_is_bound_but_runtime_conflict_is_rejected() -> None:
    alias = MessageAct(
        act_type="inform",
        semantic_kind="durable_work",
        operation="refine",
        link_type="goal",
        link_id="goal_checkout_pay_incident",
        goal_key="checkout-pay-incident",
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )

    repair = _bind_batch_goal_target(
        alias,
        target_goal_id="goal_runtime_123",
        message_id="msg-2",
    )

    assert alias.link_id == "goal_runtime_123"
    assert repair["repair"] == "semantic_goal_alias_to_runtime_id"

    missing = alias.model_copy(update={"link_id": None})
    missing_repair = _bind_batch_goal_target(
        missing,
        target_goal_id="goal_runtime_123",
        message_id="msg-2b",
    )
    assert missing.link_id == "goal_runtime_123"
    assert missing_repair["repair"] == "missing_goal_link_id_to_runtime_id"

    conflict = alias.model_copy(update={
        "link_id": "goal_1234567890abcdef",
    })
    with pytest.raises(
        BatchIntentValidationError,
        match="batch_goal_target_conflict",
    ):
        _bind_batch_goal_target(
            conflict,
            target_goal_id="goal_runtime_123",
            message_id="msg-3",
        )

    runtime_target = conflict.model_copy(deep=True)
    runtime_repair = _bind_batch_goal_target(
        runtime_target,
        target_goal_id="goal_runtime_123",
        valid_runtime_goal_ids={"goal_1234567890abcdef"},
        message_id="msg-3-runtime",
    )
    assert runtime_target.link_id == "goal_1234567890abcdef"
    assert runtime_repair["repair"] == "preserved_explicit_runtime_goal_target"

    adjacent_runtime_target = conflict.model_copy(deep=True)
    adjacent_runtime_repair = _bind_batch_goal_target(
        adjacent_runtime_target,
        target_goal_id="goal_runtime_123",
        valid_runtime_goal_ids={"goal_1234567890abcdef"},
        message_id="msg-3-adjacent-runtime",
        prefer_batch_target=True,
    )
    assert adjacent_runtime_target.link_id == "goal_runtime_123"
    assert adjacent_runtime_repair["repair"] == (
        "adjacent_batch_response_to_runtime_id"
    )

    adjacent_response = conflict.model_copy(deep=True)
    adjacent_repair = _bind_batch_goal_target(
        adjacent_response,
        target_goal_id="goal_runtime_123",
        message_id="msg-3",
        prefer_batch_target=True,
    )
    assert adjacent_response.link_id == "goal_runtime_123"
    assert adjacent_repair["repair"] == (
        "adjacent_batch_response_to_runtime_id"
    )


def test_batch_task_target_prefers_valid_runtime_identity_over_semantic_alias() -> None:
    event = TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["deadline"],
        link_type="task",
        link_id="task_incident_parent",
        task_description=StructuredTaskDescription(
            title="Incident package",
            deadline="10:00",
        ),
        evidence_message_ids=["msg-2"],
        reason_codes=["existing_task_match"],
        confidence=0.9,
    )

    resolved, reconciliation = _reconcile_batch_task_target(
        event,
        semantic_target=("candidate", "candidate_customer_update"),
        valid_runtime_targets={("task", "task_incident_parent")},
        message_id="msg-2",
        intent_key="customer_update_timeline",
    )

    assert resolved == ("task", "task_incident_parent")
    assert reconciliation["resolution"] == "preserved_explicit_runtime_target"
    assert event.link_id == "task_incident_parent"

    event.link_type = "candidate"
    event.link_id = "customer-comms"
    resolved, reconciliation = _reconcile_batch_task_target(
        event,
        semantic_target=("candidate", "candidate_runtime_123"),
        valid_runtime_targets={("candidate", "candidate_runtime_123")},
        message_id="msg-2",
        intent_key="customer_comms",
    )
    assert resolved == ("candidate", "candidate_runtime_123")
    assert event.link_id == "candidate_runtime_123"
    assert reconciliation["resolution"] == "semantic_intent_alias_to_runtime_id"

    event.link_type = "task"
    event.link_id = "candidate_data_migration"
    resolved, reconciliation = _reconcile_batch_task_target(
        event,
        semantic_target=("candidate", "candidate_runtime_456"),
        valid_runtime_targets=set(),
        message_id="msg-2-alias",
        intent_key="data-migration",
    )
    assert resolved == ("candidate", "candidate_runtime_456")
    assert event.link_type == "candidate"
    assert event.link_id == "candidate_runtime_456"
    assert reconciliation["resolution"] == "semantic_intent_alias_to_runtime_id"

    event.link_type = "task"
    event.link_id = "recovery-package-001"
    resolved, reconciliation = _reconcile_batch_task_target(
        event,
        semantic_target=("candidate", "candidate_recovery_runtime"),
        valid_runtime_targets=set(),
        message_id="recovery-006",
        intent_key="recovery_package",
    )
    assert resolved == ("candidate", "candidate_recovery_runtime")
    assert event.link_type == "candidate"
    assert event.link_id == "candidate_recovery_runtime"
    assert reconciliation["resolution"] == "semantic_intent_alias_to_runtime_id"

    event.link_type = "task"
    event.link_id = "task_invented"
    with pytest.raises(
        BatchIntentValidationError,
        match="batch_intent_target_conflict",
    ):
        _reconcile_batch_task_target(
            event,
            semantic_target=("candidate", "candidate_customer_update"),
            valid_runtime_targets={("task", "task_incident_parent")},
            message_id="msg-2",
            intent_key="customer_update_timeline",
        )


def test_batch_task_target_fills_server_owned_runtime_id_when_provider_omits_it() -> None:
    event = TaskEvent(
        event_type="update",
        operation="propose_update",
        affected_fields=["risk"],
        link_type="candidate",
        link_id=None,
        task_description=StructuredTaskDescription(
            title="供应链恢复包",
            risks=["华东仓仍有积压"],
        ),
        evidence_message_ids=["recovery-007"],
        reason_codes=["existing_candidate_match", "risk_or_blocker"],
        confidence=0.9,
    )

    resolved, reconciliation = _reconcile_batch_task_target(
        event,
        semantic_target=("candidate", "candidate_recovery_runtime"),
        valid_runtime_targets={("candidate", "candidate_recovery_runtime")},
        message_id="recovery-007",
        intent_key="recovery_pkg",
    )

    assert resolved == ("candidate", "candidate_recovery_runtime")
    assert event.link_type == "candidate"
    assert event.link_id == "candidate_recovery_runtime"
    assert reconciliation["resolution"] == "missing_runtime_target_id_to_ordered_batch_target"


def test_batch_validator_rejects_future_message_evidence() -> None:
    eventful = empty_intent_result().model_copy(deep=True)
    eventful.is_task_related = True
    from gmagent.schema import StructuredTaskDescription, TaskEvent

    eventful.task_events = [
        TaskEvent(
            event_type="create",
            operation="propose_update",
            affected_fields=["title"],
            link_type="new_intent",
            task_description=StructuredTaskDescription(title="风险报告"),
            evidence_message_ids=["msg-1", "msg-2"],
            reason_codes=["explicit_task_request"],
            reason_summary="future evidence must not alter an earlier message",
            confidence=0.8,
        )
    ]
    result = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": ["risk-report"],
                "intent_result": eventful.model_dump(),
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": empty_intent_result().model_dump(),
            },
        ],
    })

    with pytest.raises(
        BatchIntentValidationError,
        match="future_evidence_not_allowed",
    ):
        validate_batch_intent_result(_payload(), result)


def test_batch_parser_reuses_single_message_schema_repairs() -> None:
    nested = empty_intent_result().model_dump()
    nested["is_task_related"] = True
    nested["task_events"] = [{
        "event_type": "create",
        "operation": "propose_update",
        "affected_fields": ["dependencies"],
        "link_type": "new_intent",
        "task_description": {"title": "风险报告", "dependencies": ["销售数据"]},
        "field_mutations": [{
            "field": "deliverable",
            "operation": "add",
            "semantic_key": "deliverable",
            "value_mode": "exclusive",
            "value": "风险报告 PDF",
            "evidence_message_ids": ["msg-1"],
        }],
        "evidence_message_ids": ["msg-1"],
        "reason_codes": ["explicit_task_request", "deliverable_change"],
        "reason_summary": "测试常见 Provider 别名",
        "confidence": 0.9,
    }]
    repairs: list[str] = []

    result = _parse_batch_intent_output(
        json.dumps({
            "schema_version": "3.0",
            "message_results": [{
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": ["risk-report"],
                "intent_result": nested,
            }],
        }),
        repairs,
    )

    event = result.message_results[0].intent_result.task_events[0]
    assert "dependency" in event.affected_fields
    assert event.task_description.deliverable == "风险报告 PDF"
    assert event.field_mutations == []
    assert event.reason_codes == ["explicit_task_request"]
    assert "moved_scalar_field_mutation:deliverable" in repairs


def test_task_event_schema_canonicalizes_storage_field_aliases() -> None:
    event = TaskEvent.model_validate({
        "affected_fields": [
            "dependencies",
            "risks",
            "user_execution_plan",
            "unknown_provider_field",
        ],
        "task_description": {
            "title": "incident package",
            "dependencies": ["customer list"],
            "risks": ["duplicate charge"],
            "user_execution_plan": {
                "mode": "user_guided",
                "subtasks": [{
                    "id": "review",
                    "label": "review incident evidence",
                    "objective": "validate the evidence",
                    "required_capabilities": ["risk_review"],
                }],
            },
        },
    })

    assert set(event.affected_fields) == {
        "title",
        "execution_plan",
        "dependency",
        "risk",
    }


def test_batch_parser_repairs_unescaped_quote_and_missing_separator() -> None:
    raw = (
        '{"schema_version":"3.0" '
        '"message_results":[{"message_id":"msg-1","sequence":1,'
        '"event_intent_keys":[],"intent_result":'
        + json.dumps(empty_intent_result().model_dump(), ensure_ascii=False)
        .replace(
            '"reason": ""',
            '"reason": "关联版本 "8.14" 仍待确认"',
        )
        .replace(
            '"is_task_related": false,',
            '"is_task_related": false ',
        )
        + '}],}'
    )
    repairs: list[str] = []

    result = _parse_batch_intent_output(raw, repairs)

    assert result.message_results[0].message_id == "msg-1"
    assert "repaired_common_batch_json_syntax" in repairs


def test_common_json_repair_does_not_change_valid_json() -> None:
    raw = '{"message_results":[],"schema_version":"3.0"}'
    assert _repair_common_batch_json_syntax(raw) == raw


def test_common_json_repair_inserts_missing_message_result_separator() -> None:
    raw = (
        '{"schema_version":"3.0","message_results":['
        '{"message_id":"msg-1","sequence":1} '
        '{"message_id":"msg-2","sequence":2}]}'
    )

    repaired = _repair_common_batch_json_syntax(raw)

    parsed = json.loads(repaired)
    assert [item["message_id"] for item in parsed["message_results"]] == [
        "msg-1",
        "msg-2",
    ]


def test_common_json_repair_restores_missing_message_result_closing_brace() -> None:
    payload = {
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": message_id,
                "sequence": sequence,
                "event_intent_keys": [],
                "intent_result": empty_intent_result().model_dump(),
            }
            for sequence, message_id in enumerate(("msg-1", "msg-2"), 1)
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False)
    boundary = '}}, {"message_id": "msg-2"'
    assert boundary in raw
    malformed = raw.replace(boundary, '}, {"message_id": "msg-2"', 1)

    repaired = _repair_common_batch_json_syntax(malformed)

    parsed = json.loads(repaired)
    assert [item["message_id"] for item in parsed["message_results"]] == [
        "msg-1",
        "msg-2",
    ]


def test_common_json_repair_reopens_premature_batch_root() -> None:
    malformed = (
        '{"schema_version":"3.0","message_results":['
        '{"message_id":"msg-1","intent_result":'
        '{"gm_agent_decision":{"confidence":0.75}}]}, '
        '{"message_id":"msg-2"}]}'
    )

    repaired = _repair_common_batch_json_syntax(malformed)

    assert [item["message_id"] for item in json.loads(repaired)["message_results"]] == [
        "msg-1",
        "msg-2",
    ]


def test_common_json_repair_closes_truncated_root_delimiters() -> None:
    raw = (
        '{"schema_version":"3.0","message_results":['
        '{"message_id":"msg-1","sequence":1}'
    )

    repaired = _repair_common_batch_json_syntax(raw)

    parsed = json.loads(repaired)
    assert parsed["message_results"][0]["message_id"] == "msg-1"


def test_common_json_repair_removes_extra_task_event_closing_brace() -> None:
    raw = (
        '{"task_events":['
        '{"event_type":"update","confidence":0.7}},'
        '{"event_type":"create","confidence":0.85}'
        ']}'
    )

    repaired = _repair_common_batch_json_syntax(raw)

    assert json.loads(repaired)["task_events"][1]["event_type"] == "create"


def test_common_json_repair_restores_task_event_array_before_context_links() -> None:
    malformed = (
        '{"task_events":['
        '{"event_type":"update","confidence":0.85}}, '
        '{"context_links":[],"message_acts":[]}'
    )

    repaired = _repair_common_batch_json_syntax(malformed)
    parsed = json.loads(repaired)

    assert parsed["task_events"][0]["event_type"] == "update"
    assert parsed["context_links"] == []


def test_common_json_repair_normalizes_fullwidth_structural_punctuation_only() -> None:
    malformed = '{"gm_agent_decision":{"action":"静默观察"， "confidence"：0.9}}'

    repaired = _repair_common_batch_json_syntax(malformed)
    parsed = json.loads(repaired)

    assert parsed["gm_agent_decision"]["action"] == "静默观察"
    assert parsed["gm_agent_decision"]["confidence"] == 0.9


def test_batch_parser_normalizes_null_default_list_before_schema_validation() -> None:
    nested = empty_intent_result().model_copy(deep=True)
    nested.is_task_related = True
    nested.task_events = [TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title", "execution_plan"],
        link_type="new_intent",
        task_description=StructuredTaskDescription.model_validate({
            "title": "Enterprise onboarding",
            "user_execution_plan": {
                "origin": "user",
                "mode": "user_guided",
                "preserve_topology": True,
                "subtasks": [{
                    "id": "security",
                    "label": "Security review",
                    "acceptance_criteria": [],
                }],
            },
        }),
        evidence_message_ids=["msg-1"],
        reason_codes=["explicit_task_request"],
        confidence=0.9,
    )]
    payload = {
        "schema_version": "3.0",
        "message_results": [{
            "message_id": "msg-1",
            "sequence": 1,
            "event_intent_keys": ["enterprise-onboarding"],
            "intent_result": nested.model_dump(),
        }],
    }
    payload["message_results"][0]["intent_result"]["task_events"][0][
        "task_description"
    ]["user_execution_plan"]["subtasks"][0]["acceptance_criteria"] = None
    repairs: list[str] = []

    parsed = _parse_batch_intent_output(
        json.dumps(payload, ensure_ascii=False),
        repairs,
    )

    subtask = parsed.message_results[0].intent_result.task_events[0].task_description.user_execution_plan.subtasks[0]
    assert subtask.acceptance_criteria == []
    assert any(
        item.endswith("user_execution_plan.subtasks[0].acceptance_criteria")
        for item in repairs
    )


@pytest.mark.parametrize(
    "malformed",
    [
        (
            '{"task_events":[{"event_type":"update","confidence":0.8}}],'
            '"context_links":[]}'
        ),
        (
            '{"task_events":[{"event_type":"update","confidence":0.8}},'
            '"context_links":[]}'
        ),
    ],
)
def test_common_json_repair_restores_task_event_array_boundary(
    malformed: str,
) -> None:
    repaired = _repair_common_batch_json_syntax(malformed)

    parsed = json.loads(repaired)
    assert parsed["task_events"] == [{
        "event_type": "update",
        "confidence": 0.8,
    }]
    assert parsed["context_links"] == []


def test_batch_parser_generates_message_local_key_when_provider_omits_one() -> None:
    nested = empty_intent_result().model_copy(deep=True)
    nested.is_task_related = True
    nested.task_events = [TaskEvent(
        event_type="create",
        operation="propose_update",
        affected_fields=["title"],
        link_type="new_intent",
        task_description=StructuredTaskDescription(title="支付事故排查"),
        evidence_message_ids=["msg-1"],
        reason_codes=["explicit_task_request"],
        confidence=0.9,
    )]
    repairs: list[str] = []

    parsed = _parse_batch_intent_output(json.dumps({
        "schema_version": "3.0",
        "message_results": [{
            "message_id": "msg-1",
            "sequence": 1,
            "event_intent_keys": [],
            "intent_result": nested.model_dump(),
        }],
    }), repairs)

    assert parsed.message_results[0].event_intent_keys == [
        "msg-1:local-event:1"
    ]
    assert "repaired_event_intent_key_count:msg-1" in repairs


def test_adjacent_short_answer_is_relinked_to_batch_question() -> None:
    question_result = empty_intent_result().model_copy(deep=True)
    question_result.message_acts = [MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="release_version_query",
        goal="昨天是否发布了 8.13",
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-1"],
        confidence=0.94,
    )]
    answer_result = empty_intent_result().model_copy(deep=True)
    answer_result.message_acts = [MessageAct(
        act_type="correct",
        semantic_kind="none",
        operation="none",
        link_type="goal",
        link_id="older-incident-goal",
        goal_key="incident",
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": question_result.model_dump(),
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": answer_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="msg-1",
            groupId="batch-test",
            author="Alice",
            text="昨天是不是发了 8.13？",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-2",
            groupId="batch-test",
            author="Bob",
            text="不是 8.13，是 8.12 晚上的灰度。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    answer = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-2"]
    assert answer.semantic_kind == "informational_query"
    assert answer.operation == "resolve"
    assert answer.link_type == "new_goal"
    assert answer.goal_key == "release_version_query"


def test_adjacent_factual_inform_is_promoted_to_answer_and_relinked() -> None:
    question_result = empty_intent_result().model_copy(deep=True)
    question_result.message_acts = [MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="uat_approver",
        goal="确认 UAT 验收人是否为林老师",
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-1"],
        confidence=0.9,
    )]
    answer_result = empty_intent_result().model_copy(deep=True)
    answer_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="different_goal",
        goal="确认签字人与演示人",
        fact_updates=[{"key": "approver", "value": "林老师签字"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": question_result.model_dump(),
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": answer_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="msg-1",
            groupId="batch-test",
            author="QA",
            text="UAT 验收人还是林老师吗？",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-2",
            groupId="batch-test",
            author="CS",
            text="对，林老师签字，陈总只看演示。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    answer = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-2"]
    assert answer.act_type == "answer"
    assert answer.operation == "resolve"
    assert answer.goal_key == "uat_approver"


def test_adjacent_diagnostic_context_is_relinked_without_marking_resolved() -> None:
    question_result = empty_intent_result().model_copy(deep=True)
    question_result.message_acts = [MessageAct(
        act_type="question",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="coupon_inventory_landing_page_issue",
        goal="Find owners for coupon inventory and landing page publishing",
        fact_updates=[
            {"key": "landing_page_issue", "value": "The page is stale"},
        ],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-1"],
        confidence=0.9,
    )]
    context_result = empty_intent_result().model_copy(deep=True)
    context_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="diagnostic_request",
        operation="refine",
        link_type="goal",
        link_id="unrelated-goal",
        goal_key="poster_resize",
        goal="Resize a poster",
        fact_updates=[
            {"key": "landing_page_owner", "value": "Tang is away"},
            {"key": "permission_issue", "value": "No production access"},
        ],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-2"],
        confidence=0.85,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": question_result.model_dump(),
            },
            {
                "message_id": "msg-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": context_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="msg-1",
            groupId="batch-test",
            author="Ops",
            text="Who owns coupon inventory and landing page publishing?",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-2",
            groupId="batch-test",
            author="Marketing",
            text="Tang is away today and I have no production permission.",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    context = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-2"]
    assert context.act_type == "inform"
    assert context.operation == "refine"
    assert context.link_type == "new_goal"
    assert context.goal_key == "coupon_inventory_landing_page_issue"


def test_adjacent_business_lookup_request_accepts_owner_context() -> None:
    request_result = empty_intent_result().model_copy(deep=True)
    request_result.message_acts = [MessageAct(
        act_type="request",
        semantic_kind="business_lookup",
        operation="open",
        link_type="new_goal",
        goal_key="coupon_inventory_landing_page_issue",
        goal="检查优惠券库存和落地页发布问题",
        fact_updates=[{"key": "landing_page_issue", "value": "仍指向旧活动"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-1"],
        confidence=0.9,
    )]
    context_result = empty_intent_result().model_copy(deep=True)
    context_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="business_lookup",
        operation="refine",
        link_type="goal",
        link_id="old-poster-goal",
        goal_key="poster_resize",
        goal="调整海报",
        fact_updates=[
            {"key": "landing_page_owner", "value": "小唐今天请假"},
            {"key": "publish_access", "value": "没有正式环境权限"},
        ],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {"message_id": "msg-1", "sequence": 1, "event_intent_keys": [],
             "intent_result": request_result.model_dump()},
            {"message_id": "msg-2", "sequence": 2, "event_intent_keys": [],
             "intent_result": context_result.model_dump()},
        ],
    })
    messages = [
        ChatMessage(id="msg-1", groupId="batch-test", author="Ops",
                    text="优惠券库存谁配？落地页还是旧活动。",
                    timestamp="2026-08-01T09:00:00+08:00"),
        ChatMessage(id="msg-2", groupId="batch-test", author="Marketing",
                    text="落地页是小唐负责，但她今天请假，我没有正式环境权限。",
                    timestamp="2026-08-01T09:00:01+08:00"),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    context = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-2"]
    assert context.goal_key == "coupon_inventory_landing_page_issue"
    assert context.operation == "refine"


def test_adjacent_budget_correction_resolves_lookup_opened_in_same_batch() -> None:
    question_result = empty_intent_result().model_copy(deep=True)
    question_result.message_acts = [MessageAct(
        act_type="question",
        semantic_kind="business_lookup",
        operation="open",
        link_type="new_goal",
        goal_key="campaign_budget",
        goal="核定活动最终预算",
        fact_updates=[{"key": "budget_conflict", "value": "8万或6万"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-budget-question"],
        confidence=0.9,
    )]
    correction_result = empty_intent_result().model_copy(deep=True)
    correction_result.message_acts = [MessageAct(
        act_type="correct",
        semantic_kind="durable_work",
        operation="correct",
        link_type="goal",
        link_id="stale-campaign-goal",
        goal_key="campaign_launch",
        goal="形成活动上线方案",
        fact_updates=[{"key": "approved_budget", "value": "6万"}],
        requested_effect="reversible",
        durability="durable",
        evidence_message_ids=["msg-budget-answer"],
        confidence=0.92,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-budget-question",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": question_result.model_dump(),
            },
            {
                "message_id": "msg-budget-answer",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": correction_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="msg-budget-question",
            groupId="batch-test",
            author="Marketing",
            text="你们现在按8万做方案吗？我表里看到预算是6万。",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-budget-answer",
            groupId="batch-test",
            author="Finance",
            text="昨天口头8万，但财务最终批6万，以6万预算为准。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    correction = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-budget-answer"]
    assert correction.act_type == "correct"
    assert correction.operation == "resolve"
    assert correction.link_type == "new_goal"
    assert correction.link_id is None
    assert correction.goal_key == "campaign_budget"


def test_adjacent_factual_inform_with_none_operation_resolves_query() -> None:
    question_result = empty_intent_result().model_copy(deep=True)
    question_result.message_acts = [MessageAct(
        act_type="question",
        semantic_kind="informational_query",
        operation="open",
        link_type="new_goal",
        goal_key="mall_event_channel_attribution",
        goal="比较小红书和公众号的到店与成交归因",
        fact_updates=[{"key": "compare_channels", "value": "小红书 vs 公众号"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-channel-question"],
        confidence=0.9,
    )]
    answer_result = empty_intent_result().model_copy(deep=True)
    answer_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="business_lookup",
        operation="none",
        link_type="none",
        goal_key="business_lookup_message_2",
        fact_updates=[
            {"key": "store_scan_channel", "value": "到店扫码小红书高"},
            {"key": "conversion_channel", "value": "成交中公众号老客更多"},
            {"key": "attribution_method", "value": "按渠道和客单拆分"},
        ],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["msg-channel-answer"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "msg-channel-question",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": question_result.model_dump(),
            },
            {
                "message_id": "msg-channel-answer",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": answer_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="msg-channel-question",
            groupId="batch-test",
            author="Marketing",
            text="去年商场那场是小红书带人多，还是公众号？",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-channel-answer",
            groupId="batch-test",
            author="Data",
            text="到店扫码小红书高，但成交里公众号老客更多，应该按渠道和客单拆开。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    answer = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-channel-answer"]
    assert answer.act_type == "answer"
    assert answer.operation == "resolve"
    assert answer.link_type == "new_goal"
    assert answer.goal_key == "mall_event_channel_attribution"


def test_adjacent_safety_constraint_is_relinked_to_new_risk_goal() -> None:
    observation_result = empty_intent_result().model_copy(deep=True)
    observation_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="safety",
        operation="open",
        link_type="new_goal",
        goal_key="kv_image_authorization",
        goal="核验 KV 乐队现场图的商业使用授权范围",
        fact_updates=[{
            "key": "authorization_issue",
            "value": "没有看到图片授权范围",
        }],
        requested_effect="read_only",
        durability="immediate",
        required_capabilities=["marketing_compliance"],
        evidence_message_ids=["msg-1"],
        confidence=0.9,
    )]
    constraint_result = empty_intent_result().model_copy(deep=True)
    constraint_result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="safety",
        operation="refine",
        link_type="goal",
        link_id="stale-channel-attribution-goal",
        fact_updates=[
            {
                "key": "authorization_requirement",
                "value": "需确认商业使用、线上线下渠道和期限",
            },
            {"key": "print_hold", "value": "未确认前不要下印"},
        ],
        requested_effect="read_only",
        durability="immediate",
        required_capabilities=["marketing_compliance"],
        evidence_message_ids=["msg-2"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {"message_id": "msg-1", "sequence": 1, "event_intent_keys": [],
             "intent_result": observation_result.model_dump()},
            {"message_id": "msg-2", "sequence": 2, "event_intent_keys": [],
             "intent_result": constraint_result.model_dump()},
        ],
    })
    messages = [
        ChatMessage(
            id="msg-1",
            groupId="batch-test",
            author="Design",
            text="KV 乐队现场图没有看到授权范围。",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="msg-2",
            groupId="batch-test",
            author="Legal",
            text="这句话不算授权，至少要确认商业使用渠道和期限，未确认前不要下印。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    constraint = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["msg-2"]
    assert constraint.act_type == "inform"
    assert constraint.operation == "refine"
    assert constraint.link_type == "new_goal"
    assert constraint.link_id is None
    assert constraint.goal_key == "kv_image_authorization"


def test_serial_adjacent_context_repairs_stale_runtime_goal_link() -> None:
    from gmagent.state_merger import TaskStateStore

    store = TaskStateStore()
    previous = ChatMessage(
        id="msg-landing",
        groupId="batch-test",
        author="Ops",
        text="优惠券库存谁配？落地页还是旧活动。",
        timestamp="2026-08-01T09:00:00+08:00",
    )
    current = ChatMessage(
        id="msg-owner",
        groupId="batch-test",
        author="Marketing",
        text="落地页是小唐负责，但她请假了，我没有正式环境权限。",
        timestamp="2026-08-01T09:00:01+08:00",
    )
    store.add_message(previous)
    store.add_message(current)
    store.goal_tracks = [
        {
            "id": "goal-poster",
            "semantic_key": "poster_resize",
            "semantic_kind": "one_shot_action",
            "goal": "调整海报尺寸和二维码",
            "facts": {"target_size": "1080x1440"},
            "evidence_message_ids": ["msg-old"],
            "status": "queued",
        },
        {
            "id": "goal-landing",
            "semantic_key": "landing_page_issue",
            "semantic_kind": "business_lookup",
            "goal": "检查优惠券库存和落地页发布问题",
            "facts": {"landing_page_issue": "仍指向旧活动"},
            "evidence_message_ids": [previous.id],
            "status": "waiting",
        },
    ]
    result = empty_intent_result().model_copy(deep=True)
    result.message_acts = [MessageAct(
        act_type="inform",
        # Reproduce the provider label seen in realistic long-chat batches:
        # this is a factual answer to the prior ownership lookup, not an
        # update to the unrelated poster Goal copied into ``link_id``.
        semantic_kind="task_update",
        operation="refine",
        link_type="goal",
        link_id="goal-poster",
        goal_key="poster_resize",
        goal="调整海报尺寸和二维码",
        fact_updates=[{"key": "landing_page_owner", "value": "小唐请假"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[current.id],
        confidence=0.9,
    )]
    meta: dict[str, object] = {}

    _repair_adjacent_goal_context_link(result, current, store, meta)

    assert result.message_acts[0].link_id == "goal-landing"
    assert str(meta["link_repairs"][0]).startswith("adjacent_goal_context:")


def test_batch_adjacent_context_uses_explicit_previous_message_id() -> None:
    from gmagent.state_merger import TaskStateStore

    store = TaskStateStore()
    previous = ChatMessage(
        id="msg-landing-batch",
        groupId="batch-test",
        author="Ops",
        text="优惠券库存谁配？落地页还是旧活动。",
        timestamp="2026-08-01T09:00:00+08:00",
    )
    current = ChatMessage(
        id="msg-owner-batch",
        groupId="batch-test",
        author="Marketing",
        text="落地页是小唐负责，但她请假了，我没有正式环境权限。",
        timestamp="2026-08-01T09:00:01+08:00",
    )
    future = ChatMessage(
        id="msg-already-hydrated",
        groupId="batch-test",
        author="Other",
        text="另一个已经入库的消息",
        timestamp="2026-08-01T09:00:02+08:00",
    )
    store.add_message(previous)
    store.add_message(current)
    store.add_message(future)
    store.goal_tracks = [
        {
            "id": "goal-poster",
            "semantic_key": "poster_resize",
            "semantic_kind": "business_lookup",
            "goal": "调整海报尺寸和二维码",
            "facts": {"target_size": "1080x1440"},
            "evidence_message_ids": ["msg-old"],
            "status": "queued",
        },
        {
            "id": "goal-landing",
            "semantic_key": "landing_page_issue",
            "semantic_kind": "business_lookup",
            "goal": "检查优惠券库存和落地页发布问题",
            "facts": {"landing_page_issue": "仍指向旧活动"},
            "evidence_message_ids": [previous.id],
            "status": "waiting",
        },
    ]
    result = empty_intent_result().model_copy(deep=True)
    result.message_acts = [MessageAct(
        act_type="inform",
        semantic_kind="business_lookup",
        operation="refine",
        link_type="goal",
        link_id="goal-poster",
        goal_key="poster_resize",
        goal="调整海报尺寸和二维码",
        fact_updates=[{"key": "landing_page_owner", "value": "小唐请假"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=[current.id],
        confidence=0.9,
    )]
    meta = {"adjacent_previous_message_id": previous.id}

    _repair_adjacent_goal_context_link(result, current, store, meta)

    assert result.message_acts[0].link_id == "goal-landing"
    assert str(meta["link_repairs"][0]).startswith("adjacent_goal_context:")
def test_adjacent_partial_confirmation_relinks_without_closing_diagnostic() -> None:
    request_result = empty_intent_result().model_copy(deep=True)
    request_result.message_acts = [MessageAct(
        act_type="request",
        semantic_kind="diagnostic_request",
        operation="open",
        link_type="new_goal",
        goal_key="asset_license",
        goal="核实活动素材的商业授权范围",
        fact_updates=[{"key": "asset", "value": "乐队现场图"}],
        requested_effect="read_only",
        durability="session",
        evidence_message_ids=["asset-1"],
        confidence=0.9,
    )]
    reply_result = empty_intent_result().model_copy(deep=True)
    reply_result.message_acts = [MessageAct(
        act_type="confirm",
        semantic_kind="diagnostic_request",
        operation="refine",
        link_type="goal",
        link_id="stale-channel-goal",
        goal_key="asset_license",
        goal="未确认授权前不要下印",
        fact_updates=[
            {"key": "required_authorization", "value": "需确认商业使用和期限"},
            {"key": "hold_print", "value": "未确认前不要下印"},
        ],
        requested_effect="reversible",
        durability="session",
        evidence_message_ids=["asset-2"],
        confidence=0.9,
    )]
    batch = BatchIntentResult.model_validate({
        "schema_version": "3.0",
        "message_results": [
            {
                "message_id": "asset-1",
                "sequence": 1,
                "event_intent_keys": [],
                "intent_result": request_result.model_dump(),
            },
            {
                "message_id": "asset-2",
                "sequence": 2,
                "event_intent_keys": [],
                "intent_result": reply_result.model_dump(),
            },
        ],
    })
    messages = [
        ChatMessage(
            id="asset-1",
            groupId="batch-test",
            author="Design",
            text="这张乐队现场图没看到授权范围，之前活动都这么用。",
            timestamp="2026-08-01T09:00:00+08:00",
        ),
        ChatMessage(
            id="asset-2",
            groupId="batch-test",
            author="Legal",
            text="这不算授权，需确认商业使用和期限，未确认前不要下印。",
            timestamp="2026-08-01T09:00:01+08:00",
        ),
    ]

    repaired = _repair_batch_adjacent_answer_links(batch, messages)

    act = batch.message_results[1].intent_result.message_acts[0]
    assert repaired == ["asset-2"]
    assert act.goal_key == "asset_license"
    assert act.link_type == "new_goal"
    assert act.link_id is None
    assert act.operation == "refine"
