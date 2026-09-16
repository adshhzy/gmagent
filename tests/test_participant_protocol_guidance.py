"""GF-32 generation guidance, not a natural-language accuracy benchmark.

Canonical provider hints reduce invalid proposals without changing the legacy
reader or repairing a model's meaning. Fixed correct proposals below only prove
execution fidelity; live model accuracy is evaluated separately.
"""
from copy import deepcopy
import json

import pytest

from gmagent.group_formation.participant_operations import (
    OPERATION_PROMPT, operation_output_schema, parse_operation_result, operation_instructions,
)
from test_participant_operations import compile_one, fixture, operation


def enum_values(node):
    if isinstance(node, dict):
        values = list(node.get("enum", []))
        for name in ("anyOf", "oneOf"):
            for child in node.get(name, []):
                values.extend(enum_values(child))
        return values
    return []


def test_generation_schema_prefers_canonical_targets_but_legacy_reader_still_accepts_aliases():
    schema = operation_output_schema()
    targets = set(enum_values(schema["$defs"]["Operation"]["properties"]["target"]))
    assert targets == {"purpose", "name", "agentPolicy", "agent", "human", "total"}
    for alias, op, mode, value in [
        ("members", "members", "remove", ["查勇"]),
        ("proposal", "select", None, 1),
        ("draft", "control", "pause", None),
    ]:
        original = {"route": "related", "draft": 1, "ask": None,
                    "ops": [operation(op, "本轮原文", target=alias, mode=mode, value=value)]}
        parsed = parse_operation_result(json.dumps(original, ensure_ascii=False))
        assert parsed.ops[0].target == alias
        assert parsed.ops[0].model_dump() == original["ops"][0]


def test_generation_does_not_teach_query_as_a_clarification_reason():
    schema = operation_output_schema()
    assert "query" not in enum_values(schema["properties"]["ask"])
    # Read compatibility does not turn this old invalid decision into a query.
    original = {"route": "related", "draft": 1, "ask": "query", "ops": []}
    parsed = parse_operation_result(json.dumps(original))
    assert parsed.ask == "query" and parsed.ops == []


def test_evidence_is_required_nonnullable_and_prompt_schema_remain_compact():
    schema = operation_output_schema()
    operation_schema = schema["$defs"]["Operation"]
    assert "evidence" in operation_schema["required"]
    assert operation_schema["properties"]["evidence"]["type"] == "string"
    assert operation_schema["properties"]["evidence"]["minLength"] == 1
    assert len(OPERATION_PROMPT) < 1800
    assert len(json.dumps(schema, ensure_ascii=False, separators=(",", ":"))) < 1800
    assert "evidence非空" in OPERATION_PROMPT
    assert "历史摘要不是证据" in OPERATION_PROMPT
    assert "群名是数据，含移除/取消也仅改名" in OPERATION_PROMPT
    assert "不得截短或混用字段" in OPERATION_PROMPT
    assert "value必须填写生成的≤40字名字" in OPERATION_PROMPT


def test_human_quantity_and_conditional_guidance_survive_prompt_compression():
    assert "真人三位=count/human/exact/3，不禁Agent、不选人" in OPERATION_PROMPT
    assert "如果A不参加再删A=ambiguous/control" in OPERATION_PROMPT


def test_recovery_order_and_unaddressed_pending_guidance_are_only_in_pending_calls():
    empty = {"drafts": [{"pendingAmendments": []}]}
    pending = {"drafts": [{"pendingAmendments": [{"id": "synthetic-pending"}]}]}
    assert operation_instructions(empty) == OPERATION_PROMPT
    instructions = operation_instructions(pending)
    assert "同批查询放在resolve_pending后" in instructions
    assert "另一条待办暂不处理只保留它，不输出pause/defer" in instructions


def test_prompt_has_an_executable_complete_status_query_example(fixture):
    start = OPERATION_PROMPT.index('{"route"')
    example, _ = json.JSONDecoder().raw_decode(OPERATION_PROMPT[start:])
    assert example == {"route": "related", "draft": 1, "ask": None, "ops": [
        operation("query", "看看名单", mode="status")]}
    edit, mode = compile_one(fixture, "看看名单", example["ops"])
    assert mode == "llm_ops" and edit.action == "query" and edit.query_kind == "status"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == example["ops"]


@pytest.mark.parametrize("text", [
    "查勇已经剔除了吗？", "现在需要几个Agent？", "名单给我过一眼", "群是干什么的，现在叫啥？",
])
def test_correct_query_proposal_stays_readonly_despite_unresolved_requests(fixture, text):
    _, draft, _ = fixture
    draft.pending_requirements = [{"id": "synthetic-pending-a", "text": "一个尚未处理的请求",
                                   "originalText": "一个尚未处理的请求", "opaque": True}]
    before = deepcopy(draft.model_dump())
    op = operation("query", text, mode="status")
    edit, mode = compile_one(fixture, text, [op])
    assert mode == "llm_ops" and edit.action == "query" and edit.query_kind == "status"
    assert not edit.withdraw_requirement_ids
    assert draft.model_dump() == before
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == [op]


@pytest.mark.parametrize("text,mode,field", [
    ("别删查勇", "preserve", "protectedMemberIds"),
    ("查勇不用拉了", "remove", "remove_references"),
    ("查勇还是算进来吧", "add", "add_references"),
])
def test_correct_three_way_member_proposals_are_not_reinterpreted(fixture, text, mode, field):
    _, draft, _ = fixture
    if mode == "add":
        draft.participants = [person for person in draft.participants
                              if person.directory_id != "secret-cha-id"]
        draft.references = [ref for ref in draft.references if ref != "查勇"]
    op = operation("members", text, target="human", mode=mode, value=["查勇"])
    original = deepcopy(op)
    edit, _ = compile_one(fixture, text, [op])
    if mode == "preserve":
        assert edit.semantic_metrics[field] == ["secret-cha-id"]
        assert not edit.add_references and not edit.remove_references
    else:
        assert getattr(edit, field) == ["secret-cha-id"]
    assert op == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == [original]
