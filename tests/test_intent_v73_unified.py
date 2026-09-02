from __future__ import annotations

import json
from copy import deepcopy

from jsonschema import Draft202012Validator

from gmagent.intent_v7.embedded_contract import (
    materialize_embedded_native_contracts,
)
from gmagent.intent_v7.unified_contract import UnifiedNativeContractBodyV73
from gmagent.intent_v7.unified_projection import parse_unified_native_output
from gmagent.intent_v7.unified_schema import build_unified_native_schema
from gmagent.intent_v7.unified_transport import normalize_empty_channels
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason


def _payload() -> dict:
    return {
        "messages": [{
            "message_id": "m1",
            "current_message": {
                "id": "m1", "author": "张三", "text": "请生成发布报告",
            },
        }],
        "group_directory": [],
        "work_items": [],
        "active_work_index": [],
        "current_native_contracts": [],
        "recent_messages": [],
        "formation_history": [],
    }


def _new_work_output(*, include_title: bool = True) -> dict:
    contract = {
        "deliverables": ["发布报告"],
        "requirements": [], "prerequisites": [], "risks": [],
    }
    if include_title:
        contract["title"] = "发布报告"
    return {"message_results": [{
        "message_index": 0,
        "ephemeral_events": [],
        "reference_resolution": "not_applicable",
        "human_followup_state": "none",
        "new_work_events": [{
            "act": {
                "act_type": "request",
                "semantic_kind": "durable_work",
                "requested_service": "work_execution",
                "durability": "durable",
            },
            "parent_work_ref": None,
            "delta": {
                "task_kind": "document_generation",
                "required_capabilities": ["report_generation"],
                "lifecycle_commitment": "explicit_start_request",
                "delivery_coverage": "uncovered",
                "user_execution_plan": None,
                "prior_evidence_message_ids": [],
                "confidence": 0.9,
                "intent_key": "release_report",
                "native_contract": contract,
            },
        }],
    }]}


def test_v73_schema_uses_mutually_exclusive_named_fact_channels() -> None:
    schema = build_unified_native_schema(_payload())
    Draft202012Validator.check_schema(schema)
    encoded = json.dumps(schema, ensure_ascii=False)
    assert "field_ops" not in encoded
    event = schema["properties"]["message_results"]["items"][
        "properties"
    ]["new_work_events"]["items"]
    assert "native_contract" in event["properties"]["delta"]["properties"]
    contract = schema["$defs"]["UnifiedNativeContractBodyV73"]
    assert "facts" not in contract["properties"]
    assert "supersede_facts" not in contract["properties"]
    assert "execution_owner" in contract["properties"]
    assert set((
        "deliverables", "participants", "reviewers", "approvers",
        "delivery_recipients", "scopes", "inputs", "execution_steps",
        "requirements", "prerequisites", "risks", "classification_ambiguities",
        "remove_fact_ids",
    )).issubset(contract["properties"])
    prior = event["properties"]["delta"]["properties"][
        "prior_evidence_message_ids"
    ]
    assert prior["items"]["enum"] == ["m1"]


def test_v73_schema_allows_recalled_native_fact_evidence_lineage() -> None:
    payload = _payload()
    payload["current_native_contracts"] = [{
        "work_ref": "candidate:c1",
        "facts": [{
            "fact_id": "f1", "kind": "title", "value": "发布报告",
            "evidence_message_ids": ["old-m1"],
        }],
    }]
    schema = build_unified_native_schema(payload)
    event = schema["properties"]["message_results"]["items"][
        "properties"
    ]["new_work_events"]["items"]
    allowed = event["properties"]["delta"]["properties"][
        "prior_evidence_message_ids"
    ]["items"]["enum"]
    assert allowed == ["m1", "old-m1"]


def test_v73_schema_places_message_controls_before_event_channels() -> None:
    payload = _payload()
    payload["work_items"] = [{"type": "task", "id": "t1", "title": "任务"}]
    properties = build_unified_native_schema(payload)["properties"][
        "message_results"
    ]["items"]["properties"]
    keys = list(properties)
    assert keys.index("execution_followup") < keys.index("new_work_events")


def test_v73_parser_emits_native_fact_authority_in_one_result() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    result = parse_unified_native_output(
        json.dumps(_new_work_output(), ensure_ascii=False), payload, schema,
    )
    assert result.invalid_message_results == []
    observation = result.message_results[0]
    assert observation.task_deltas[0].field_ops == []
    assert observation.task_deltas[0].task_fact_authority == "native_v7"
    assert observation.task_deltas[0].formation_signal == "task_confirmed"
    assert observation.task_deltas[0].execution_commitment == "request_only"
    assert observation.task_deltas[0].commitment_evidence == (
        "explicit_start_request",
    )
    assert observation.reference_resolution == "not_applicable"
    assert observation.human_followup_state == "none"
    assert [
        fact.kind for fact in observation.native_task_contracts[0].facts
    ] == ["title", "deliverable"]


def test_v73_parser_rejects_new_work_without_native_title() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    result = parse_unified_native_output(
        json.dumps(_new_work_output(include_title=False), ensure_ascii=False),
        payload,
        schema,
    )
    assert result.message_results == []
    assert "v73_create_requires_native_title" in str(
        result.invalid_message_results[0]["error"]
    )


def test_v73_lifecycle_commitment_projects_without_illegal_combinations() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    output = deepcopy(_new_work_output())
    delta = output["message_results"][0]["new_work_events"][0]["delta"]
    delta["lifecycle_commitment"] = "unknown_combination"
    result = parse_unified_native_output(
        json.dumps(output, ensure_ascii=False), payload, schema,
    )
    assert result.message_results == []
    assert "unknown_combination" in str(
        result.invalid_message_results[0]["error"]
    )


def test_v73_embedded_contract_materializes_without_second_llm() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    observation = parse_unified_native_output(
        json.dumps(_new_work_output(), ensure_ascii=False), payload, schema,
    ).message_results[0]
    meta = {}
    result = materialize_embedded_native_contracts(
        message=type("Message", (), {"id": "m1"})(),
        observation=observation,
        meta=meta,
        native_states={},
        native_aliases={},
    )
    assert result.observation.task_deltas[0].field_ops
    assert set(result.after_states) == {0}
    assert meta["separate_task_contract_compiler_applied"] is False
    assert meta["semantic_postprocess_mutation_count"] == 0


def test_v73_parser_repairs_only_transport_punctuation() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    raw = json.dumps(_new_work_output(), ensure_ascii=False, separators=(",", ":"))
    malformed = raw.replace(
        '],"prerequisites"', '] "prerequisites"', 1,
    )
    result = parse_unified_native_output(malformed, payload, schema)
    assert len(result.message_results) == 1
    assert result.transport_repairs == ["repaired_transport_json_punctuation"]


def test_v73_parser_defaults_only_absent_empty_output_channels() -> None:
    payload = _payload()
    payload["work_items"] = [{
        "type": "candidate", "id": "c1", "title": "发布报告",
    }]
    payload["active_work_index"] = list(payload["work_items"])
    payload["messages"][0]["candidate_work_refs"] = ["candidate:c1"]
    schema = build_unified_native_schema(payload)
    output = {"message_results": [{
        "message_index": 0,
        "new_work_events": [],
        "reference_resolution": "unique",
        "human_followup_state": "none",
        "existing_work_events": [{
            "act": {
                "act_type": "refine", "semantic_kind": "task_update",
                "requested_service": "work_change", "durability": "durable",
            },
            "work_ref": "candidate:c1",
            "event_type": "update",
            "delta": {
                "task_kind": "document_generation",
                "required_capabilities": ["report_generation"],
                "lifecycle_commitment": "task_approval_only",
                "delivery_coverage": "uncovered",
                "user_execution_plan": None,
                "prior_evidence_message_ids": [],
                "confidence": 0.9,
                "intent_key": "release_report",
                "native_contract": {
                    "requirements": [], "prerequisites": [], "risks": [],
                },
            },
        }],
    }]}
    result = parse_unified_native_output(
        json.dumps(output, ensure_ascii=False), payload, schema,
    )
    assert len(result.message_results) == 1
    assert set(result.transport_repairs) == {
        "defaulted_empty_channel:0:ephemeral_events",
        "defaulted_empty_channel:0:context_links",
    }


def test_v73_compact_change_contract_projects_mechanical_domain_operations() -> None:
    body = UnifiedNativeContractBodyV73.model_validate({
        "priority": "P0",
        "scopes": [{"fact": "登录跳转功能", "mode": "include"}],
        "classification_ambiguities": [{
            "fact": "发布门禁",
            "candidate_channels": ["requirements", "prerequisites"],
            "clarification_question": "这是执行规范还是发布前置门禁？",
        }],
        "requirements": [{
            "fact": "报告必须附来源链接", "applies_at": "completion",
        }],
        "execution_steps": [{"order": 1, "action": "先收集公开来源"}],
        "prerequisites": [{
            "fact": "取得法务批准", "needed_before": "completion",
        }],
        "risks": [{"fact": "区域价格可能变化"}],
        "remove_fact_ids": ["fact-2"],
    })
    projected = body.to_domain(
        delta_index=0, boundary="material_update",
        event_evidence_message_ids=("m2",),
    )
    unresolved = next(fact for fact in projected.facts if fact.kind == "unresolved")
    assert unresolved.clarification_question == (
        "这是执行规范还是发布前置门禁？"
    )
    assert next(fact.value for fact in projected.facts if fact.kind == "priority") == "P0"
    assert {fact.kind for fact in projected.facts} >= {
        "scope", "requirement", "prerequisite", "risk", "execution_step",
    }
    step = next(fact for fact in projected.facts if fact.kind == "execution_step")
    assert step.value == "先收集公开来源"
    assert step.order == 1
    assert projected.supersede_facts == ()
    assert projected.remove_facts[0].operation == "remove"


def test_v73_transport_lifts_only_misnested_context_link_channel() -> None:
    repairs: list[str] = []
    source = {
        "message_index": 0,
        "ephemeral_events": [],
        "new_work_events": [{
            "context_links": [{
                "work_ref": "candidate:c1", "relation": "references",
                "confidence": 0.9,
            }],
        }],
        "context_links": [],
    }
    normalized = normalize_empty_channels(
        source,
        {"properties": {
                "ephemeral_events": {}, "new_work_events": {},
                "context_links": {},
        }},
        repairs,
        0,
    )
    assert "context_links" not in normalized["new_work_events"][0]
    assert normalized["context_links"][0]["work_ref"] == "candidate:c1"
    assert repairs == ["lifted_output_channel:0:context_links"]


def test_v73_transport_removes_null_new_work_parent_from_existing_event() -> None:
    repairs: list[str] = []
    source = {
        "message_index": 0,
        "new_work_events": [],
        "existing_work_events": [{"parent_work_ref": None}],
    }
    normalized = normalize_empty_channels(
        source,
        {"properties": {
            "ephemeral_events": {}, "new_work_events": {},
            "existing_work_events": {},
        }},
        repairs,
        0,
    )
    assert "parent_work_ref" not in normalized["existing_work_events"][0]
    assert repairs == [
        "removed_null_inapplicable_field:0:parent_work_ref",
        "defaulted_empty_channel:0:ephemeral_events",
    ]


def test_v73_transport_lifts_uniquely_misnested_control_channels() -> None:
    repairs: list[str] = []
    source = {
        "message_index": 0,
        "new_work_events": [{
            "reference_resolution": "not_applicable",
            "human_followup_state": "promised",
            "execution_followup": "compatible_update",
        }],
    }
    normalized = normalize_empty_channels(
        source,
        {"properties": {
            "reference_resolution": {}, "human_followup_state": {},
            "execution_followup": {},
            "ephemeral_events": {}, "new_work_events": {},
        }},
        repairs,
        0,
    )
    assert normalized["reference_resolution"] == "not_applicable"
    assert normalized["human_followup_state"] == "promised"
    assert normalized["execution_followup"] == "compatible_update"
    assert "reference_resolution" not in normalized["new_work_events"][0]
    assert "human_followup_state" not in normalized["new_work_events"][0]
    assert "execution_followup" not in normalized["new_work_events"][0]
    assert set(repairs) == {
        "lifted_output_channel:0:reference_resolution",
        "lifted_output_channel:0:human_followup_state",
        "lifted_output_channel:0:execution_followup",
        "defaulted_empty_channel:0:ephemeral_events",
    }


def test_v73_transport_does_not_choose_between_conflicting_control_signals() -> None:
    repairs: list[str] = []
    source = {
        "message_index": 0,
        "new_work_events": [
            {"reference_resolution": "unique"},
            {"reference_resolution": "ambiguous"},
        ],
    }
    normalized = normalize_empty_channels(
        source,
        {"properties": {
            "reference_resolution": {}, "ephemeral_events": {},
            "new_work_events": {},
        }},
        repairs,
        0,
    )
    assert "reference_resolution" not in normalized
    assert all(
        "reference_resolution" in event
        for event in normalized["new_work_events"]
    )


def test_v73_event_evidence_lineage_is_not_limited_to_twelve_messages() -> None:
    body = UnifiedNativeContractBodyV73.model_validate({
        "title": "长对话交付",
        "requirements": [], "prerequisites": [], "risks": [],
    })
    evidence = tuple(f"m{index}" for index in range(13))
    projected = body.to_domain(
        delta_index=0,
        boundary="create",
        event_evidence_message_ids=evidence,
    )
    assert projected.facts[0].evidence_message_ids == evidence


def test_v73_ambiguous_reference_signal_wakes_action_arbiter() -> None:
    payload = _payload()
    payload["work_items"] = [
        {"type": "candidate", "id": "c1", "title": "看板一"},
        {"type": "candidate", "id": "c2", "title": "看板二"},
    ]
    payload["active_work_index"] = list(payload["work_items"])
    payload["messages"][0]["candidate_work_refs"] = [
        "candidate:c1", "candidate:c2",
    ]
    schema = build_unified_native_schema(payload)
    output = {
        "message_results": [{
            "message_index": 0,
            "ephemeral_events": [],
            "new_work_events": [],
            "existing_work_events": [],
            "context_links": [
                {"work_ref": "candidate:c1", "relation": "references", "confidence": 0.5},
                {"work_ref": "candidate:c2", "relation": "references", "confidence": 0.5},
            ],
            "reference_resolution": "ambiguous",
            "human_followup_state": "none",
        }],
    }
    observation = parse_unified_native_output(
        json.dumps(output, ensure_ascii=False), payload, schema,
    ).message_results[0]
    assert action_arbitration_reason(observation) == (
        "reference_resolution:ambiguous"
    )


def test_v73_human_followup_signal_is_preserved_for_action_authority() -> None:
    output = _new_work_output()
    output["message_results"][0]["human_followup_state"] = "promised"
    payload = _payload()
    schema = build_unified_native_schema(payload)
    observation = parse_unified_native_output(
        json.dumps(output, ensure_ascii=False), payload, schema,
    ).message_results[0]
    assert observation.human_followup_state == "promised"
