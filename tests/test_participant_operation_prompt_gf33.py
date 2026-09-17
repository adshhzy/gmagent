"""GF-33 generation contracts; fixed proposals do not measure LLM accuracy.

No backend language correction is introduced. These checks retain valid wire
examples and contrast malformed output with semantically wrong but legal output.
The live paired evaluation remains responsible for actual model decisions.
"""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import (
    OPERATION_PROMPT,
    PENDING_RESOLUTION_PROMPT,
    build_operation_context,
    compile_operations,
    operation_instructions,
    operation_output_schema,
    parse_operation_result,
)
from test_participant_operations import compile_one, fixture, operation


def test_stable_default_generation_prompt_is_restored_after_live_regression():
    # The broad V1/V2 hints regressed frozen live cases. Restore implementation,
    # not golds; keep the behavioural proposal tests below unchanged.
    schema = operation_output_schema()
    assert len(OPERATION_PROMPT) < 1800
    assert len(json.dumps(schema, ensure_ascii=False, separators=(",", ":"))) < 1800
    assert hashlib.sha256(OPERATION_PROMPT.encode()).hexdigest() == (
        "84e92038fbaeb0a9a86847627adf8b945d68b0e5287e34f85b2b0f6c8dd6e12c")
    assert "无草稿先start" in OPERATION_PROMPT
    assert "选方案建群须select+create" in OPERATION_PROMPT


def test_stable_default_schema_preserves_wire_types_and_evidence_bounds():
    schema = operation_output_schema()
    encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    assert hashlib.sha256(encoded.encode()).hexdigest() == (
        "d0161ff666b3a71a73d3bb031d89c13a4977bd3d489bb218368ec24ecd9ba25a")
    properties = schema["$defs"]["Operation"]["properties"]
    assert {branch["type"] for branch in properties["value"]["anyOf"]} == {
        "string", "integer", "array", "null"}
    assert properties["evidence"]["maxLength"] == 120
    assert set(properties) == {"op", "target", "mode", "value", "evidence"}
    assert set(schema["$defs"]["Operation"]["required"]) == set(properties)


def test_stable_prompt_retains_member_arrays_and_independent_complete_fields():
    assert "op固定members，target=human，value姓名/p引用数组" in OPERATION_PROMPT
    assert "value为完整用途/群名或requested/forbidden" in OPERATION_PROMPT
    assert "不得截短或混用字段" in OPERATION_PROMPT
    assert "N套用value=N，否则null" in OPERATION_PROMPT
    assert "exact目标不完成max上限" in PENDING_RESOLUTION_PROMPT


@pytest.mark.parametrize("name,expected_id", [("查勇", "secret-cha-id"), ("黄挺", "secret-yellow-id")])
@pytest.mark.parametrize("shape", ["name_array", "p_array", "scalar"])
def test_single_member_array_is_faithful_and_scalar_rejects_the_entire_batch(fixture, name, expected_id, shape):
    text = f"群名改为迁移群，把{name}移除"
    value = [name]
    if shape == "p_array":
        context, draft, resolver = fixture
        payload = build_operation_context(replace(context, text=text), [draft], resolver)
        value = [next(person["ref"] for person in payload["people"] if person["name"].startswith(name))]
    elif shape == "scalar":
        value = name
    ops = [operation("set", "群名改为迁移群", target="name", value="迁移群"),
           operation("members", f"把{name}移除", target="human", mode="remove", value=value)]
    original = deepcopy(ops)
    edit, mode = compile_one(fixture, text, ops)
    audit = edit.semantic_metrics["decisionAudit"]
    assert ops == original and audit["proposedOperations"] == original
    if shape != "scalar":
        assert mode == "llm_ops" and edit.action == "edit"
        assert edit.display_name == "迁移群" and edit.remove_references == [expected_id]
        assert audit["effectiveOperations"] == original
    else:
        assert edit.action == "clarify" and not edit.remove_references and edit.display_name is None
        assert audit["effectiveOperations"] == []
        assert audit["proposedOperations"][1]["value"] == name


def test_pending_generation_guidance_is_local_and_does_not_equate_max_with_exact():
    assert operation_instructions({"drafts": []}) == OPERATION_PROMPT
    assert operation_instructions({"drafts": [{"pendingAmendments": []}]}) == OPERATION_PROMPT
    instructions = operation_instructions({"drafts": [{"pendingAmendments": [{"id": "pending-1"}]}]})
    assert instructions == OPERATION_PROMPT + PENDING_RESOLUTION_PROMPT
    for contract in ("如[id,1,2]，整数平铺，不嵌套", "exact目标不完成max上限",
                     "clear_target不撤max", "不能编造本句未授权的动作补齐",
                     "同批查询放在resolve_pending后", "textComplete=true才complete"):
        assert contract in instructions


def test_long_explicit_purpose_is_not_shortened_with_its_evidence(fixture):
    purpose = (
        "集中研究集团未来三年的数据库迁移路线，系统比较现有业务对事务一致性、数据完整性、容灾恢复、"
        "跨地域部署和长期维护的不同要求，明确各部门业务高峰期间的性能基线、数据同步窗口、停机容忍时间"
        "以及迁移验收标准，整理历史故障记录和已有技术债务，评估人员培训、基础设施采购、许可证费用、"
        "数据安全审计和供应商支持的总体成本，最终形成面向管理层的中文可执行报告，包含阶段计划、责任"
        "分工、风险清单、回滚预案、验证用例以及每个里程碑的验收条件"
    )
    text = "群用途改为：" + purpose
    ops = [operation("set", "群用途改为：集中研究集团未来三年的数据库迁移路线",
                     target="purpose", value=purpose)]
    before = deepcopy(fixture[1].model_dump())
    edit, mode = compile_one(fixture, text, ops)
    assert len(purpose) > 120 > len(ops[0]["evidence"])
    assert mode == "llm_ops" and edit.purpose == purpose
    assert edit.display_name is None
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    assert fixture[1].model_dump() == before


def test_explicit_purpose_paraphrase_is_not_rewritten_to_the_literal_value(fixture):
    text = "群用途改为比较数据库迁移的成本和风险"
    ops = [operation("set", text, target="purpose", value="评估迁移成本及安全性")]
    before = deepcopy(ops)
    edit, _ = compile_one(fixture, text, ops)
    assert edit.action == "clarify" and edit.semantic_metrics["rejectionCode"] == "evidence"
    assert edit.purpose is None
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert ops == before


def test_first_request_has_explicit_start_and_preserves_all_sibling_fields(fixture):
    context, _, resolver = fixture
    text = "帮我建个Agent群，用来调研数据库迁移方案，推荐两个Agent"
    ops = [operation("control", "帮我建个Agent群", mode="start"),
           operation("set", "用来调研数据库迁移方案", target="purpose", value="调研数据库迁移方案"),
           operation("count", "推荐两个Agent", target="agent", mode="exact", value=2)]
    proposed = {"route": "related", "draft": None, "ask": None, "ops": ops}
    before = deepcopy(proposed)
    edit, mode = compile_operations(proposed, replace(context, text=text), [], resolver)
    assert mode == "llm_ops" and edit.action == "start"
    assert edit.purpose == "调研数据库迁移方案" and edit.target_agents == 2
    assert not edit.confirm_after_edit
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    assert proposed == before
    omitted = {**proposed, "ops": ops[1:]}
    rejected, _ = compile_operations(omitted, replace(context, text=text), [], resolver)
    assert rejected.action == "clarify" and rejected.semantic_metrics["rejectionCode"] == "draft"
    assert rejected.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


@pytest.mark.parametrize("dialogue_state", ["active", "paused"])
def test_correct_resumption_binds_the_existing_draft_without_a_new_start(fixture, dialogue_state):
    context, draft, resolver = fixture
    draft.dialogue_state = dialogue_state
    text = "接着弄刚才那个群吧"
    payload = build_operation_context(replace(context, text=text), [draft], resolver)
    assert payload["drafts"][0]["dialogue"] == dialogue_state
    op = operation("control", text, mode="resume")
    before = deepcopy(draft.model_dump())
    edit, mode = compile_one(fixture, text, [op])
    assert mode == "llm_ops" and edit.action == "show" and edit.target_draft_id == draft.id
    assert not edit.confirm_after_edit
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == [op]
    assert draft.model_dump() == before


@pytest.mark.parametrize("create", [False, True])
def test_correct_selection_and_explicit_creation_keep_their_distinct_operations(fixture, create):
    fixture[1].agent_recommendation = SimpleNamespace(recommendations=[
        SimpleNamespace(id=f"p{number}", agents=[]) for number in range(3)])
    text = "中间那个方案挺合适，就它了"
    ops = [operation("select", text, value=2)]
    if create:
        text += "，现在创建这个群"
        ops.append(operation("control", "现在创建这个群", mode="create"))
    edit, mode = compile_one(fixture, text, ops)
    assert mode == "llm_ops" and edit.selected_agent_proposal == 2
    assert edit.confirm_after_edit is create
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops


@pytest.mark.parametrize("op", [
    operation("recommend", "推荐五套", mode="more", value="5"),
    operation("set", "需要Agent", target="agentPolicy", value="recommended"),
    operation("set", "群名叫迁移群", value="迁移群"),
])
def test_bad_generated_field_combinations_are_not_repaired(fixture, op):
    before = deepcopy(op)
    edit, _ = compile_one(fixture, op["evidence"], [op])
    assert edit.action == "clarify"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert op == before


def test_resolve_pending_flat_indices_remain_unmodified_and_nested_output_is_not_fixed():
    good = {"route": "related", "draft": 1, "ask": None, "ops": [
        operation("resolve_pending", "完整处理这条待办", mode="complete", value=["pending-1", 1, 2])]}
    parsed = parse_operation_result(json.dumps(good, ensure_ascii=False))
    assert parsed.ops[0].model_dump() == good["ops"][0]
    bad = deepcopy(good)
    bad["ops"][0]["value"] = ["pending-1", [1, 2]]
    with pytest.raises(ValidationError):
        parse_operation_result(json.dumps(bad, ensure_ascii=False))


def test_legal_but_semantically_swapped_fields_are_not_corrected_by_prompt_work(fixture):
    text = "群名改为迁移评审群，群用途改为数据库迁移风险评审"
    ops = [operation("set", "群用途改为数据库迁移风险评审", target="name", value="数据库迁移风险评审"),
           operation("set", "群名改为迁移评审群", target="purpose", value="迁移评审群")]
    before = deepcopy(ops)
    edit, mode = compile_one(fixture, text, ops)
    assert mode == "llm_ops"
    assert edit.display_name == "数据库迁移风险评审" and edit.purpose == "迁移评审群"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == ops
    assert ops == before
    # This is a model semantic error, not a passing natural-language example.


def test_typed_pending_projection_preserves_scope_and_original_source_per_draft(fixture):
    from gmagent.group_formation.participant_pending import pending_source_digest

    context, draft, resolver = fixture
    draft.pending_requirements = [{
        "id": "max-agent-pending", "text": "Agent上限改为两位", "reason": "count",
        "quantityTargets": ["agent"], "sourceExtra": "internal-source-metadata",
        "quantityRequirements": [{"field": "max_agents", "relation": "max", "value": 2,
                                  "evidence": "private-original-evidence"}],
    }]
    other = draft.model_copy(deep=True, update={"id": "other-draft", "display_name": "另一草稿"})
    other.pending_requirements = [{
        "id": "exact-human-pending", "text": "真人目标改为三位", "reason": "count", "opaque": True,
        "quantityTargets": ["human"],
        "quantityRequirements": [{"field": "target_humans", "relation": "exact", "value": 3,
                                  "evidence": "another-private-evidence"}],
    }]
    before = [deepcopy(item.model_dump()) for item in (draft, other)]
    source_hashes = [pending_source_digest(item.pending_requirements[0]) for item in (draft, other)]
    payload = build_operation_context(replace(context, text="看看未完成要求"), [draft, other], resolver)
    first, second = [item["pendingAmendments"][0] for item in payload["drafts"]]
    assert first["id"] == "max-agent-pending"
    assert first["quantityRequirements"] == [{"field": "max_agents", "relation": "max", "value": 2}]
    assert second["id"] == "exact-human-pending"
    assert second["quantityRequirements"] == [{"field": "target_humans", "relation": "exact", "value": 3}]
    for item in (first, second):
        assert set(item) == {"id", "text", "textComplete", "reason", "quantityRequirements"}
        assert all(set(slot) == {"field", "relation", "value"} for slot in item["quantityRequirements"])
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "private-original-evidence" not in serialized and "another-private-evidence" not in serialized
    assert "internal-source-metadata" not in serialized
    assert [item.model_dump() for item in (draft, other)] == before
    assert [pending_source_digest(item.pending_requirements[0]) for item in (draft, other)] == source_hashes
    # Mutating the public projection cannot mutate a stored typed requirement.
    first["quantityRequirements"][0]["value"] = 7
    assert draft.pending_requirements[0]["quantityRequirements"][0]["value"] == 2


@pytest.mark.parametrize("record", [
    {"opaque": True},
    {"quantityTargets": ["agent"], "quantityRequirements": []},
    {"quantityTargets": ["agent"], "quantityRequirements": [
        {"field": "max_agents", "relation": "max", "value": "2", "evidence": "两位"}]},
    {"quantityTargets": ["agent"], "quantityRequirements": [
        {"field": "max_agents", "relation": "exact", "value": 2, "evidence": "两位"}]},
    {"quantityTargets": ["agent"], "quantityRequirements": [
        {"field": "max_agents", "relation": "max", "value": 2, "evidence": "两位"},
        {"field": "target_humans", "relation": "exact", "value": True, "evidence": "一位"}]},
    {"quantityTargets": ["agent"], "quantityRequirements": [
        {"field": "max_agents", "relation": "max", "value": 2, "evidence": "两位"},
        {"field": "max_agents", "relation": "max", "value": 3, "evidence": "三位"}]},
    {"quantityTargets": ["human"], "quantityRequirements": [
        {"field": "max_agents", "relation": "max", "value": 2, "evidence": "两位"}]},
    {"quantityTargets": ["agent"], "quantityRequirements": [
        {"field": "max_agents", "relation": "max", "value": 2, "evidence": "两位", "extra": "private"}]},
])
def test_opaque_or_malformed_pending_never_invents_a_quantity_slot_or_exposes_a_prefix(fixture, record):
    context, draft, resolver = fixture
    draft.pending_requirements = [{"id": "pending-opaque", "text": "Agent上限改为两位", "reason": "count",
                                   **deepcopy(record)}]
    before = deepcopy(draft.model_dump())
    payload = build_operation_context(replace(context, text="处理这条待办"), [draft], resolver)
    projected = payload["drafts"][0]["pendingAmendments"][0]
    assert "quantityRequirements" not in projected
    assert projected["id"] == "pending-opaque" and projected["text"] == "Agent上限改为两位"
    assert draft.model_dump() == before
