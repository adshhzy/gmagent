from __future__ import annotations

import json

import pytest

from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_v611 import (
    build_typed_semantic_schema,
    parse_typed_semantic_output,
)
from gmagent.intent_v65.prompt import V611_INTENT_INSTRUCTIONS


def _payload(*message_ids: str, with_work: bool = False) -> dict:
    work_items = (
        [{"type": "candidate", "id": "candidate-1", "title": "发布检查"}]
        if with_work else []
    )
    return {
        "messages": [
            {
                "message_id": message_id,
                "current_message": {"id": message_id},
                "candidate_work_refs": (
                    ["candidate:candidate-1"] if with_work else []
                ),
            }
            for message_id in message_ids
        ],
        "recent_messages": [],
        "formation_history": [],
        "work_items": work_items,
        "active_work_index": [],
    }


def _act(*, durable: bool) -> dict:
    return {
        "act_type": "request" if durable else "question",
        "semantic_kind": "durable_work" if durable else "realtime_query",
        "requested_service": "work_execution" if durable else "information",
        "durability": "durable" if durable else "immediate",
    }


def _delta(*, title: str = "整理发布清单") -> dict:
    return {
        "task_kind": "general",
        "required_capabilities": [],
        "formation_signal": "task_confirmed",
        "execution_commitment": "request_only",
        "commitment_evidence": ["explicit_start_request"],
        "delivery_coverage": "uncovered",
        "fact_ops": [
            {"field": "title", "operation": "set", "value": title},
            {
                "field": "constraints", "operation": "add",
                "value": "只使用公开资料",
            },
        ],
        "user_execution_plan": None,
        "prior_evidence_message_ids": [],
        "confidence": 0.95,
        "intent_key": "release-checklist",
    }


def test_ephemeral_event_structurally_cannot_carry_task_delta() -> None:
    payload = _payload("m1")
    schema = build_typed_semantic_schema(payload)
    item = {
        "message_index": 0,
        "ephemeral_events": [{"act": _act(durable=False), "delta": _delta()}],
        "new_work_events": [],
        "existing_work_events": [],
        "context_links": [],
    }
    with pytest.raises(ValueError, match="unexpected"):
        validate_schema_data(
            {"message_results": [item]}, schema,
            error_prefix="typed_ephemeral_boundary",
        )


def test_new_and_existing_work_have_distinct_identity_shapes() -> None:
    payload = _payload("m1", with_work=True)
    schema = build_typed_semantic_schema(payload)
    item_schema = schema["properties"]["message_results"]["items"]
    new_event = item_schema["properties"]["new_work_events"]["items"]
    existing_event = item_schema["properties"]["existing_work_events"]["items"]
    assert "work_ref" not in new_event["properties"]
    assert "event_type" not in new_event["properties"]
    assert existing_event["properties"]["work_ref"]["enum"] == [
        "candidate:candidate-1"
    ]
    assert "create" not in existing_event["properties"]["event_type"]["enum"]


def test_typed_wire_projects_to_stable_semantic_observation() -> None:
    payload = _payload("m1", "m2", with_work=True)
    schema = build_typed_semantic_schema(payload)
    wire = {"message_results": [
        {
            "message_index": 0,
            "ephemeral_events": [{"act": _act(durable=False)}],
            "new_work_events": [],
            "existing_work_events": [],
            "context_links": [],
        },
        {
            "message_index": 1,
            "ephemeral_events": [],
            "new_work_events": [{
                "act": _act(durable=True),
                "parent_work_ref": None,
                "delta": _delta(),
            }],
            "existing_work_events": [{
                "act": {
                    **_act(durable=True),
                    "semantic_kind": "task_update",
                    "requested_service": "work_change",
                },
                "work_ref": "candidate:candidate-1",
                "event_type": "update",
                "delta": {
                    **_delta(title="更新发布检查"),
                    "intent_key": "existing-release-check",
                },
            }],
            "context_links": [{
                "work_ref": "candidate:candidate-1",
                "relation": "references",
                "confidence": 0.9,
            }],
        },
    ]}
    validate_schema_data(wire, schema, error_prefix="typed_semantic")
    result = parse_typed_semantic_output(
        json.dumps(wire, ensure_ascii=False), payload, schema,
    )
    assert len(result.message_results) == 2
    assert result.message_results[0].task_deltas == ()
    deltas = result.message_results[1].task_deltas
    assert len(deltas) == 2
    assert (deltas[0].link_type, deltas[0].event_type) == (
        "new_intent", "create",
    )
    assert (deltas[1].link_type, deltas[1].link_id) == (
        "candidate", "candidate-1",
    )
    assert deltas[0].field_ops[0].semantic_key == "title"
    assert result.message_results[1].context_links[0].link_id == "candidate-1"
    assert result.message_results[1].message_id == "m2"


def test_no_existing_work_omits_impossible_provider_channels() -> None:
    schema = build_typed_semantic_schema(_payload("m1"))
    properties = schema["properties"]["message_results"]["items"]["properties"]
    assert "existing_work_events" not in properties
    assert "context_links" not in properties


def test_empty_work_channels_reject_provider_sentinels() -> None:
    payload = _payload("m1")
    schema = build_typed_semantic_schema(payload)
    item = {
        "message_index": 0,
        "ephemeral_events": [],
        "new_work_events": [],
        "existing_work_events": [{"work_ref": "__no_existing_work__"}],
        "context_links": [{"work_ref": "__no_context__"}],
    }
    with pytest.raises(ValueError, match="unexpected"):
        validate_schema_data(
            {"message_results": [item]}, schema,
            error_prefix="empty_typed_work_channels",
        )


def test_v611_prompt_names_closed_scalar_and_speech_channels() -> None:
    assert "不能输出 propose" in V611_INTENT_INSTRUCTIONS
    assert "只进入一个 fact_ops" in V611_INTENT_INSTRUCTIONS
    assert "不能只输出 context_links" in V611_INTENT_INSTRUCTIONS
    assert "不得把“规范/规则”本身新建成工作" in V611_INTENT_INSTRUCTIONS
    assert "explicit_continue_request" in V611_INTENT_INSTRUCTIONS


def test_fact_operations_use_two_typed_variants_in_one_channel() -> None:
    schema = build_typed_semantic_schema(_payload("m1"))
    delta = (schema["properties"]["message_results"]["items"]
             ["properties"]["new_work_events"]["items"]
             ["properties"]["delta"])
    variants = delta["properties"]["fact_ops"]["items"]["anyOf"]
    scalar_fields = set(variants[0]["properties"]["field"]["enum"])
    collection_fields = set(variants[1]["properties"]["field"]["enum"])
    assert "deliverable" in scalar_fields
    assert "deliverable" not in collection_fields
    assert scalar_fields.isdisjoint(collection_fields)


def test_new_work_can_reference_long_formation_history() -> None:
    schema = build_typed_semantic_schema(_payload("m1"))
    delta = (schema["properties"]["message_results"]["items"]
             ["properties"]["new_work_events"]["items"]
             ["properties"]["delta"])
    assert delta["properties"]["prior_evidence_message_ids"]["maxItems"] == 48
