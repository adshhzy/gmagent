from __future__ import annotations

import json
from copy import deepcopy

from jsonschema import Draft202012Validator

from gmagent.intent_v7.embedded_contract import (
    materialize_embedded_native_contracts,
)
from gmagent.intent_v7.unified_contract import UnifiedNativeContractBodyV72
from gmagent.intent_v7.unified_projection import parse_unified_native_output
from gmagent.intent_v7.unified_schema import build_unified_native_schema
from gmagent.intent_v7.unified_transport import normalize_empty_channels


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
        "facts": [{
            "kind": "deliverable", "value": "发布报告",
            "evidence_message_ids": ["m1"],
        }],
        "requirements": [], "prerequisites": [], "risks": [],
        "supersede_facts": [], "remove_facts": [],
    }
    if include_title:
        contract["title"] = "发布报告"
    return {"message_results": [{
        "message_index": 0,
        "ephemeral_events": [],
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


def test_v72_schema_combines_identity_and_native_facts_without_field_ops() -> None:
    schema = build_unified_native_schema(_payload())
    Draft202012Validator.check_schema(schema)
    encoded = json.dumps(schema, ensure_ascii=False)
    assert "field_ops" not in encoded
    event = schema["properties"]["message_results"]["items"][
        "properties"
    ]["new_work_events"]["items"]
    assert "native_contract" in event["properties"]["delta"]["properties"]
    contract = schema["$defs"]["UnifiedNativeContractBodyV72"]
    assert "scalar_facts" not in contract["properties"]
    assert "execution_owner" in contract["properties"]
    fact_variants = schema["$defs"]["UnifiedNativeContractBodyV72"][
        "properties"
    ]["facts"]["items"]["oneOf"]
    fact_kinds = {
        variant["$ref"].rsplit("/", 1)[-1] for variant in fact_variants
    }
    assert not {
        "ExecutionOwnerFact", "RequirementFact", "PrerequisiteFact", "RiskFact",
    }.intersection(fact_kinds)
    prior = event["properties"]["delta"]["properties"][
        "prior_evidence_message_ids"
    ]
    assert prior["items"]["enum"] == ["m1"]


def test_v72_schema_allows_recalled_native_fact_evidence_lineage() -> None:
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


def test_v72_parser_emits_native_fact_authority_in_one_result() -> None:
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
    assert [
        fact.kind for fact in observation.native_task_contracts[0].facts
    ] == ["title", "deliverable"]


def test_v72_parser_rejects_new_work_without_native_title() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    result = parse_unified_native_output(
        json.dumps(_new_work_output(include_title=False), ensure_ascii=False),
        payload,
        schema,
    )
    assert result.message_results == []
    assert "v72_create_requires_native_title" in str(
        result.invalid_message_results[0]["error"]
    )


def test_v72_lifecycle_commitment_projects_without_illegal_combinations() -> None:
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


def test_v72_embedded_contract_materializes_without_second_llm() -> None:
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


def test_v72_parser_repairs_only_transport_punctuation() -> None:
    payload = _payload()
    schema = build_unified_native_schema(payload)
    raw = json.dumps(_new_work_output(), ensure_ascii=False, separators=(",", ":"))
    malformed = raw.replace(
        '],"supersede_facts"', '] "supersede_facts"', 1,
    )
    result = parse_unified_native_output(malformed, payload, schema)
    assert len(result.message_results) == 1
    assert result.transport_repairs == ["repaired_transport_json_punctuation"]


def test_v72_parser_defaults_only_absent_empty_output_channels() -> None:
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
                    "facts": [],
                    "requirements": [], "prerequisites": [], "risks": [],
                    "supersede_facts": [], "remove_facts": [],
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


def test_v72_compact_change_contract_projects_mechanical_domain_operations() -> None:
    body = UnifiedNativeContractBodyV72.model_validate({
        "priority": "P0",
        "facts": [{
            "kind": "unresolved", "value": "发布门禁",
            "candidate_kinds": ["requirement", "prerequisite"],
            "clarifying_question": "这是执行规范还是发布前置门禁？",
            "evidence_message_ids": ["m2"],
        }],
        "requirements": [{
            "value": "报告必须附来源链接", "applies_at": "completion",
            "evidence_message_ids": ["m2"],
        }],
        "prerequisites": [{
            "value": "取得法务批准", "needed_before": "completion",
            "evidence_message_ids": ["m2"],
        }],
        "risks": [{
            "value": "区域价格可能变化", "evidence_message_ids": ["m2"],
        }],
        "supersede_facts": [{
            "target_fact_id": "fact-1",
            "fact": {
                "kind": "requirement", "value": "报告须覆盖全部区域",
                "applies_at": "completion", "evidence_message_ids": ["m2"],
            },
        }],
        "remove_facts": [{
            "target_fact_id": "fact-2", "evidence_message_ids": ["m2"],
        }],
    })
    projected = body.to_domain(
        delta_index=0, boundary="material_update",
        scalar_evidence_message_ids=("m2",),
    )
    unresolved = next(fact for fact in projected.facts if fact.kind == "unresolved")
    assert unresolved.clarification_question == (
        "这是执行规范还是发布前置门禁？"
    )
    assert next(fact.value for fact in projected.facts if fact.kind == "priority") == "P0"
    assert {fact.kind for fact in projected.facts} >= {
        "requirement", "prerequisite", "risk",
    }
    assert projected.supersede_facts[0].operation == "supersede"
    assert projected.remove_facts[0].operation == "remove"


def test_v72_transport_lifts_only_misnested_context_link_channel() -> None:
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
