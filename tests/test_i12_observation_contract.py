"""Protocol-equivalence and decision-fidelity tests; not model accuracy."""
from copy import deepcopy
from itertools import product
import json

from jsonschema import Draft202012Validator
import pytest

from gmagent.intent_v65.prompt import semantic_instructions
from gmagent.intent_v65.retry_guidance import build_contract_retry_feedback
from gmagent.intent_v65.semantic_wire_schema_v69 import (
    _COLLECTION_FIELDS, _SCALAR_FIELDS, _field_operation_schema, build_sparse_semantic_schema,
)
from gmagent.intent_v65.semantic_wire_v69 import parse_sparse_semantic_output
from gmagent.lifecycle_contract.observation import applies


def payload(kind="task"):
    return {"messages": [{"message_id": "m", "current_message": {"id": "m"}}],
        "work_items": [{"type": kind, "id": "t", "title": "周报", "constraints": ["原授权限制"]}]}


@pytest.mark.parametrize("context", [{}, payload("candidate"), {"work_items": []}])
def test_unrelated_prompt_and_schema_are_byte_equal(monkeypatch, context):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    old_prompt = semantic_instructions("6.9", context)
    old_schema = build_sparse_semantic_schema(context)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    assert not applies(context)
    assert old_prompt == semantic_instructions("6.9", context)
    assert json.dumps(old_schema) == json.dumps(build_sparse_semantic_schema(context))


def test_typed_field_operations_accept_exact_same_values_as_old_contract(monkeypatch):
    context = payload()
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    old = Draft202012Validator(_field_operation_schema(context))
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    schema = _field_operation_schema(context)
    assert "anyOf" in schema and "allOf" not in schema
    new = Draft202012Validator(schema)
    for field, operation, value in product([*_SCALAR_FIELDS, *_COLLECTION_FIELDS, "unknown"],
            ["add", "set", "supersede", "remove", "unknown"], [None, "事实", 0, ["事实"]]):
        item = {"field": field, "operation": operation, "value": value}
        assert old.is_valid(item) == new.is_valid(item), item
    for item in ({}, {"field": "constraints", "operation": "add"},
                 {"field": "constraints", "operation": "add", "value": "事实", "invented": True}):
        assert not new.is_valid(item) and not old.is_valid(item)


def test_prompt_only_extends_existing_work_contract_without_mutating_context(monkeypatch):
    context = payload()
    before = deepcopy(context)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    old = semantic_instructions("6.9", context)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    new = semantic_instructions("6.9", context)
    assert new.startswith(old)
    assert "set 是替换整个字段现有集合" in new
    assert context == before


def test_retry_preserves_rejected_semantics_and_adds_only_model_guidance(monkeypatch):
    diagnostic = {"category": "message_schema_validation",
        "error": "semantic_provider_schema_mismatch:task_deltas.0.field_ops.0.operation:'add' is not one of ['set', 'supersede', 'remove']",
        "invalid_observation": {"task_deltas": [{"field_ops": [
            {"field": "deliverable", "operation": "add", "value": "附录"},
            {"field": "constraints", "operation": "add", "value": "新约束"}]}]}}
    original = deepcopy(diagnostic)
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    old = build_contract_retry_feedback("m", diagnostic, payload=payload())
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    new = build_contract_retry_feedback("m", diagnostic, payload=payload())
    assert "field_update_contract" in new
    assert {key: value for key, value in new.items() if key != "field_update_contract"} == old
    assert diagnostic == original and new["rejected_observation"] == original["invalid_observation"]


@pytest.mark.parametrize("operation", ["add", "set"])
def test_valid_collection_decision_is_never_rewritten(monkeypatch, operation):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    context = payload()
    item = {"message_index": 0, "execution_followup": "compatible_update",
        "message_acts": [{"act_type": "refine", "semantic_kind": "task_update", "requested_service": "work_change", "durability": "durable"}],
        "context_links": [], "task_deltas": [{"event_type": "update", "link_type": "task", "link_id": "t",
            "parent": None, "task_kind": "general", "required_capabilities": [], "formation_signal": "task_confirmed",
            "execution_commitment": "none", "commitment_evidence": ["none"], "delivery_coverage": "not_applicable",
            "field_ops": [{"field": "constraints", "operation": operation, "value": "新约束"}],
            "user_execution_plan": None, "prior_evidence_message_ids": [], "confidence": 1, "intent_key": "weekly"}]}
    original = deepcopy(item)
    result = parse_sparse_semantic_output(json.dumps({"message_results": [item]}), context, build_sparse_semantic_schema(context))
    assert not result.invalid_message_results
    field = result.message_results[0].task_deltas[0].field_ops[0]
    assert (field.operation, field.value) == (operation, "新约束")
    assert item == original


def test_scalar_add_is_rejected_not_changed_into_set(monkeypatch):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    schema = _field_operation_schema(payload())
    proposal = {"field": "deliverable", "operation": "add", "value": "附录"}
    assert not Draft202012Validator(schema).is_valid(proposal)
    assert proposal["operation"] == "add"


def test_compact_wire_aliases_all_typed_branches_without_changing_values(monkeypatch):
    from gmagent.intent_v65.semantic_wire_codec_v693 import compact_semantic_schema
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    domain = build_sparse_semantic_schema(payload())
    original = deepcopy(domain)
    compact = compact_semantic_schema(domain)
    operation = compact["properties"]["r"]["items"]["properties"]["d"]["items"]["properties"]["o"]["items"]
    validator = Draft202012Validator(operation)
    assert validator.is_valid({"f": "constraints", "o": "add", "v": "新增"})
    assert validator.is_valid({"f": "deliverable", "o": "set", "v": "保留旧交付并添加附录"})
    assert not validator.is_valid({"f": "deliverable", "o": "add", "v": "附录"})
    for branch in operation["anyOf"]:
        assert set(branch["properties"]) == {"f", "o", "v"}
    assert domain == original
