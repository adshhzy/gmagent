from __future__ import annotations

from types import SimpleNamespace

import pytest

from gmagent.intent_v65.semantic_wire_projection_v69 import (
    project_sparse_observation,
)
from gmagent.intent_v65.task_contract_context import (
    build_task_contract_payload,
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
    assert contract_compilation_indexes(_observation()) == [0]
    assert contract_compilation_indexes(_observation(confirmed=False)) == []


def test_contract_compiler_does_not_recompile_existing_work_lineage() -> None:
    assert contract_compilation_indexes(
        _observation(),
        attempted_work_refs={"candidate:candidate-1"},
    ) == []


def test_contract_compiler_accepts_new_lineage_named_as_update() -> None:
    assert contract_compilation_indexes(
        _observation(),
        attempted_work_refs={"candidate:candidate-other"},
    ) == [0]


def test_compilation_ledger_links_intent_to_persisted_task_identity() -> None:
    store = SimpleNamespace(
        attempted_task_contract_work_refs=set(),
        compiled_task_contract_work_refs=set(),
    )
    result = ContractEnrichmentResult(
        _observation(),
        attempted_work_refs=("intent:essay",),
        compiled_work_refs=("intent:essay",),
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


def test_provider_schema_reuses_typed_fact_facet_contract() -> None:
    schema = task_contract_output_schema(
        delta_indexes=[0], evidence_ids=["m0"], member_refs=[],
    )
    facets = schema["properties"]["contracts"]["items"]["properties"][
        "requirement_facts"
    ]["items"]["properties"]["facets"]["items"]["enum"]
    contract_properties = schema["properties"]["contracts"]["items"][
        "properties"
    ]
    priority_fact = contract_properties["priority"]["anyOf"][0]

    assert "deliverable" in facets
    assert "acceptance_criteria" in facets
    assert "delivery_recipients" in facets
    assert "priority" not in facets
    assert "confidence" not in contract_properties
    assert priority_fact["properties"]["value"]["enum"] == [
        "low", "normal", "high", "urgent",
    ]
    for field in ("title", "objective", "deliverable", "deadline", "priority"):
        assert field in contract_properties
        assert field in schema["properties"]["contracts"]["items"]["required"]
    assert "core_facts" not in contract_properties
    assert "accountable_owner" in contract_properties
    assert "execution_owner" in contract_properties
    assert "accountable_owner" in schema["properties"]["contracts"][
        "items"
    ]["required"]


def test_typed_contract_rejects_free_text_priority() -> None:
    with pytest.raises(ValueError):
        TaskContractCompilation.model_validate({
            "contracts": [{
                "delta_index": 0,
                "priority": {
                    "value": "最高优先级",
                    "evidence_message_ids": ["m0"],
                },
                "requirement_facts": [],
                "role_facts": [],
            }],
        })


def test_compiled_atomic_fact_can_project_to_multiple_task_views() -> None:
    observation = _observation()
    compilation = TaskContractCompilation.model_validate({
        "contracts": [{
            "delta_index": 0,
            "title": {
                "value": "手机需求与测试资产",
                "evidence_message_ids": ["m0", "m1"],
            },
            "deliverable": {
                "value": "需求文档与测试交付包",
                "evidence_message_ids": ["m0"],
            },
            "requirement_facts": [{
                "value": "失败用例关联问题单和修复版本",
                "facets": ["constraints", "dependency", "acceptance_criteria"],
                "evidence_message_ids": ["m0"],
            }, {
                "value": "原子交付附件",
                "facets": ["deliverable"],
                "evidence_message_ids": ["m0"],
            }, {
                "value": "产品负责人",
                "facets": ["delivery_recipients"],
                "evidence_message_ids": ["m0"],
            }],
            "accountable_owner": {
                "member_ref": "产品负责人",
                "evidence_message_ids": ["m0"],
            },
            "execution_owner": None,
            "role_facts": [{
                "member_ref": "测试负责人",
                "roles": ["participants", "reviewers"],
                "evidence_message_ids": ["m0"],
            }],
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
    payload, evidence_ids, member_refs = build_task_contract_payload(
        message=SimpleNamespace(id="m1", author="owner", text="请按这版推进"),
        observation=_observation(),
        delta_indexes=[0],
        recent_messages=[
            {"id": "m0", "author": "tester", "text": "失败用例要关联问题单"},
        ],
        work_items=[{
            "type": "candidate", "id": "candidate-1", "title": "需求整理",
            "evidence_message_ids": ["m0"],
        }],
        group_members=[
            {"id": "tester", "name": "测试负责人", "actorType": "human"},
            {"id": "agent-1", "displayName": "文档助手", "actorType": "agent"},
        ],
    )

    assert evidence_ids == ["m0", "m1"]
    assert "tester" in member_refs
    assert "测试负责人" in member_refs
    assert "agent-1" not in member_refs
    assert payload["current_work"][0]["id"] == "candidate-1"
