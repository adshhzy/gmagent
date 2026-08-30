from __future__ import annotations

from types import SimpleNamespace

import pytest

from gmagent.intent_v65.semantic_wire_projection_v69 import (
    project_sparse_observation,
)
from gmagent.intent_v65.task_contract_context import (
    build_task_contract_payload,
)
from gmagent.intent_v65.task_contract_boundary import (
    contract_boundary_key,
    contract_compilation_indexes,
)
from gmagent.intent_v65.task_contract_projection import (
    apply_compiled_contracts,
)
from gmagent.intent_v65.task_contract_schema import (
    TaskContractCompilation,
    task_contract_output_schema,
)
from gmagent.application.task_contract_enrichment import (
    ContractEnrichmentResult,
    remember_compiled_contract_effect,
    remember_contract_attempt,
)


def _observation(*, confirmed: bool = True):
    return project_sparse_observation({
        "message_index": 0,
        "message_acts": [{
            "act_type": "request",
            "semantic_kind": "durable_work",
            "requested_service": "work_execution",
            "durability": "durable",
        }],
        "task_deltas": [{
            "event_type": "update",
            "link_type": "candidate",
            "link_id": "candidate-1",
            "parent": None,
            "task_kind": "document_generation",
            "required_capabilities": ["report_generation"],
            "formation_signal": (
                "task_confirmed" if confirmed else "task_proposed"
            ),
            "execution_commitment": "agent_handoff" if confirmed else "request_only",
            "commitment_evidence": [
                "explicit_agent_handoff" if confirmed else "none"
            ],
            "delivery_coverage": "uncovered",
            "field_ops": [{
                "field": "deliverable",
                "operation": "set",
                "value": "需求文档",
            }],
            "user_execution_plan": None,
            "prior_evidence_message_ids": ["m0"],
            "confidence": 0.9,
            "intent_key": "requirements",
        }],
        "context_links": [],
    }, {
        "messages": [{"message_id": "m1"}],
        "work_items": [{
            "type": "candidate", "id": "candidate-1", "title": "需求整理",
        }],
    })


def test_contract_compiler_only_wakes_on_durable_formation() -> None:
    assert contract_compilation_indexes(
        _observation(), message_id="m1",
    ) == [0]
    assert contract_compilation_indexes(
        _observation(confirmed=False), message_id="m1",
    ) == []


def test_contract_compiler_does_not_repeat_the_same_message_boundary() -> None:
    observation = _observation()
    assert contract_compilation_indexes(
        observation,
        message_id="m1",
        attempted_boundaries={
            contract_boundary_key(observation.task_deltas[0], "m1")
        },
    ) == []


def test_contract_compiler_does_not_repeat_same_boundary_on_new_message() -> None:
    observation = _observation()
    assert contract_compilation_indexes(
        observation,
        message_id="m2",
        attempted_boundaries={
            contract_boundary_key(observation.task_deltas[0], "m1")
        },
    ) == []


def test_compilation_ledger_links_intent_to_persisted_task_identity() -> None:
    store = SimpleNamespace(
        attempted_task_contract_work_refs=set(),
        compiled_task_contract_work_refs=set(),
        attempted_task_contract_boundaries=set(),
        compiled_task_contract_boundaries=set(),
    )
    result = ContractEnrichmentResult(
        _observation(),
        attempted_work_refs=("intent:essay",),
        compiled_work_refs=("intent:essay",),
        attempted_boundaries=("intent:essay:m1:create:essay",),
        compiled_boundaries=("intent:essay:m1:create:essay",),
    )

    remember_contract_attempt(store, result)
    remember_compiled_contract_effect(store, result, [{
        "mode": "task",
        "task_id": "task-1",
        "target_task_id": "task-1",
    }])

    assert store.compiled_task_contract_work_refs == {
        "intent:essay", "task:task-1",
    }
    assert store.compiled_task_contract_work_refs.issubset(
        store.attempted_task_contract_work_refs
    )
    assert store.compiled_task_contract_boundaries == {
        "intent:essay:m1:create:essay"
    }


def test_provider_schema_reuses_typed_fact_facet_contract() -> None:
    schema = task_contract_output_schema(
        delta_indexes=[0], boundaries={0: "create"},
        evidence_ids=["m0"], member_refs=["owner"], fact_ids=[],
    )
    contract_properties = schema["properties"]["contracts"]["items"]["properties"]
    scalar_fields = {
        field
        for variant in contract_properties["scalar_sets"]["items"]["anyOf"]
        for field in variant["properties"]["field"]["enum"]
    }
    collection_fields = {
        field
        for variant in contract_properties["collection_additions"]["items"]["anyOf"]
        for field in variant["properties"]["field"]["enum"]
    }
    assert "deliverable" in scalar_fields
    assert "acceptance_criteria" in collection_fields
    assert "delivery_recipients" in collection_fields
    assert "priority" not in collection_fields
    assert contract_properties["boundary"]["const"] == "create"
    assert "confidence" not in contract_properties


def test_multi_delta_contract_schema_uses_provider_compatible_typed_variants() -> None:
    schema = task_contract_output_schema(
        delta_indexes=[0, 1],
        boundaries={0: "create", 1: "material_update"},
        evidence_ids=["m1"], member_refs=[], fact_ids=[],
    )
    items = schema["properties"]["contracts"]["items"]
    assert "anyOf" in items
    assert [
        variant["properties"]["delta_index"]["const"]
        for variant in items["anyOf"]
    ] == [0, 1]
    assert all(isinstance(variant, dict) and variant.get("type") == "object"
               for variant in items["anyOf"])


def test_typed_contract_rejects_free_text_priority() -> None:
    with pytest.raises(ValueError):
        TaskContractCompilation.model_validate({
            "contracts": [{
                "delta_index": 0,
                "boundary": "unknown",
                "scalar_sets": [],
                "scalar_removals": [],
                "collection_additions": [],
                "collection_removals": [],
            }],
        })


def test_compiled_atomic_fact_can_project_to_multiple_task_views() -> None:
    observation = _observation()
    compilation = TaskContractCompilation.model_validate({
        "contracts": [{
            "delta_index": 0,
            "boundary": "final_handoff",
            "scalar_sets": [
                {"field": "title", "value": "手机需求与测试资产", "evidence_message_ids": ["m0", "m1"]},
                {"field": "deliverable", "value": "需求文档与测试交付包", "evidence_message_ids": ["m0"]},
                {"field": "accountable_owner", "value": "产品负责人", "evidence_message_ids": ["m0"]},
            ],
            "scalar_removals": [],
            "collection_additions": [
                {"field": field, "value": "失败用例关联问题单和修复版本", "evidence_message_ids": ["m0"]}
                for field in ("constraints", "dependency", "acceptance_criteria")
            ] + [
                {"field": "delivery_recipients", "value": "产品负责人", "evidence_message_ids": ["m0"]},
                {"field": "participants", "value": "测试负责人", "evidence_message_ids": ["m0"]},
                {"field": "reviewers", "value": "测试负责人", "evidence_message_ids": ["m0"]},
            ],
            "collection_removals": [],
        }],
    })

    projected = apply_compiled_contracts(observation, compilation)
    operations = {
        (item.field, item.value): item for item in projected.task_deltas[0].field_ops
    }

    for field in ("constraints", "dependency", "acceptance_criteria"):
        assert (field, "失败用例关联问题单和修复版本") in operations
    assert ("participants", "测试负责人") in operations
    assert ("reviewers", "测试负责人") in operations
    assert ("title", "手机需求与测试资产") in operations
    assert ("deliverable", "需求文档与测试交付包") in operations
    assert ("delivery_recipients", "产品负责人") in operations
    assert ("accountable_owner", "产品负责人") in operations
    assert set(projected.task_deltas[0].evidence_message_ids) == {"m0", "m1"}


def test_compiler_context_keeps_humans_and_excludes_agent_role_inference() -> None:
    payload, evidence_ids, member_refs, fact_ids = build_task_contract_payload(
        message=SimpleNamespace(id="m1", author="owner", text="请按这版推进"),
        observation=_observation(),
        delta_indexes=[0],
        recent_messages=[
            {"id": "m0", "author": "tester", "text": "失败用例要关联问题单"},
        ],
        work_items=[{
            "type": "candidate", "id": "candidate-1", "title": "需求整理",
            "evidence_message_ids": ["m0"],
            "field_items": [{"id": "fact-1", "field": "scope", "value": "旧范围"}],
        }],
        group_members=[
            {"id": "tester", "name": "测试负责人", "actorType": "human"},
            {"id": "agent-1", "displayName": "文档助手", "actorType": "agent"},
        ],
        boundaries={0: "final_handoff"},
    )

    assert evidence_ids == ["m0", "m1"]
    assert "tester" in member_refs
    assert "测试负责人" in member_refs
    assert "agent-1" not in member_refs
    assert payload["current_work"][0]["id"] == "candidate-1"
    assert payload["target_deltas"][0]["contract_boundary"] == "final_handoff"
    assert fact_ids == ["fact-1"]
