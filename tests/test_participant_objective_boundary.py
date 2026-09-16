"""GF-31 ownership tests, not a claim of natural-language model accuracy.

Deliberately wrong semantic fixtures prove no backend language veto. Objective
protocol/identity/state violations still reject the complete batch.
"""
from copy import deepcopy
import ast
import inspect
import json
import pytest
from test_participant_operations import fixture, compile_one, operation
from gmagent.group_formation import participant_operations as compiler
from gmagent.group_formation.participant_typed_protocol import parse_typed_result


@pytest.mark.parametrize("text", ["查勇这次就不算进去了", "请把查勇从这份小队安排里划出去", "能不能剔除查勇？",
    "不要剔除查勇", "如果删除查勇会怎样", "群名叫剔除查勇"])
def test_member_proposal_has_no_second_language_veto(fixture, text):
    # Last three proposals are deliberately semantically wrong, not gold behavior.
    ops = [operation("members", text, target="human", mode="remove", value=["查勇"])]
    original = deepcopy(ops)
    edit, _ = compile_one(fixture, text, ops)
    assert edit.action == "edit" and edit.remove_references == ["secret-cha-id"]
    assert ops == original and edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == original


@pytest.mark.parametrize("text", ["机器人安排一对", "Agent预算改为2元", "别加两个Agent"])
def test_quantity_semantics_are_not_redecided(fixture, text):
    edit, _ = compile_one(fixture, text, [operation("count", text, target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2 and edit.max_agents is None


@pytest.mark.parametrize("mode,action", [("create", "confirm"), ("cancel", "cancel"), ("pause", "pause"), ("resume", "show")])
def test_control_does_not_require_verb_whitelist(fixture, mode, action):
    text = "此刻的安排就按我说的处理"
    edit, _ = compile_one(fixture, text, [operation("control", text, mode=mode)])
    assert edit.action == action


@pytest.mark.parametrize("op,code", [
    (operation("members", "本轮请求", target="agent", mode="remove", value=["查勇"]), "protocol"),
    (operation("members", "本轮请求", target="human", mode="remove", value=["p99"]), "identity"),
    (operation("members", "本轮请求", target="human", mode="remove", value=["secret-owner-id"]), "identity"),
    (operation("count", "本轮请求", target="agent", mode="exact", value=9), "count"),
    (operation("select", "本轮请求", value=999), "proposal"),
    (operation("count", "历史内容", target="agent", mode="exact", value=2), "evidence"),
])
def test_objective_errors_reject_valid_prefix_too(fixture, op, code):
    prefix = operation("set", "本轮请求", target="purpose", value="本轮请求")
    edit, _ = compile_one(fixture, "本轮请求", [prefix, op])
    assert edit.action == "clarify" and edit.purpose is None and not edit.semantic_operations
    assert edit.semantic_metrics["rejectionCode"] == code


def test_incompatible_structured_writes_reject_atomically(fixture):
    edit, _ = compile_one(fixture, "配置安排", [operation("count", "配置安排", target="agent", mode="exact", value=n) for n in (2, 3)])
    assert edit.action == "clarify" and not edit.semantic_operations


def test_single_draft_cannot_cross_scope(fixture):
    context, draft, resolver = fixture
    draft = draft.model_copy(update={"origin_group_key": "other"})
    edit, _ = compile_one((context, draft, resolver), "继续", [operation("control", "继续", mode="resume")])
    assert edit.action == "clarify" and edit.semantic_metrics["rejectionCode"] == "draft"


def test_only_model_declared_field_keep_is_enforced(fixture):
    text = "群名不动，群名改为新小队"
    change = operation("set", text, target="name", value="新小队")
    allowed, _ = compile_one(fixture, text, [change])
    assert allowed.display_name == "新小队"  # Omitted intent is the model's error.
    keep = operation("set", text, target="name", mode="keep")
    for ops in ([keep, change], [change, keep]):
        denied, _ = compile_one(fixture, text, ops)
        assert denied.action == "clarify" and not denied.semantic_operations


def test_count_keep_scope_is_in_protocol_not_evidence(fixture):
    text = "这一项照旧，另一项设成两位"
    edit, _ = compile_one(fixture, text, [operation("count", text, target="agent", mode="keep_max"),
        operation("count", text, target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2
    assert edit.semantic_metrics["fieldConstraints"] == [{"fields": ["max_agents"], "evidence": text}]


def test_replacement_order_is_never_corrected(fixture):
    text = "用查勇接黄挺的班"
    ops = [operation("members", text, target="human", mode="replace", value=["查勇", "黄挺"])]
    edit, _ = compile_one(fixture, text, ops)
    assert edit.remove_references == ["secret-cha-id"] and edit.add_references == ["secret-yellow-id"]
    assert edit.semantic_operations == ops


def test_pending_withdrawal_binds_current_ids(fixture):
    _, draft, _ = fixture
    draft.pending_requirements = [{"id": "req-a", "text": "旧请求", "opaque": True}]
    text = "那件事算了"
    edit, _ = compile_one(fixture, text, [operation("withdraw_pending", text, value=["req-a"])])
    assert edit.withdraw_requirement_ids == ["req-a"]
    bad, _ = compile_one(fixture, text, [operation("withdraw_pending", text, value=["foreign-req"])])
    assert bad.action == "clarify"


def test_compiler_has_no_semantic_source_guard_calls():
    tree = ast.parse(inspect.getsource(compiler._compile_operations))
    forbidden = {"source_guards", "_member_authorized", "_control_authorized", "_mutation_blocked",
        "_count_grounded", "_count_relation", "_select_grounded", "_protected_evidence", "_ground_replacement",
        "_proposal_ordinals", "identity_binding", "extract_name", "mask_name_values", "quantity_preservation_operation"}
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not calls.intersection(forbidden)


def test_typed_new_fields_translate_losslessly():
    parsed = parse_typed_result(json.dumps({"route": "related", "draft": 1, "ask": None, "actions": [
        {"kind": "preserve_field", "field": "name", "evidence": "群名照旧"},
        {"kind": "quantity", "target": "agent", "relation": "keep_max", "value": None, "evidence": "上限别动"},
        {"kind": "withdraw_pending", "requirements": ["req-a"], "evidence": "待办撤回"},
    ]}, ensure_ascii=False))
    assert [(o.op, o.target, o.mode, o.value) for o in parsed.ops] == [
        ("set", "name", "keep", None), ("count", "agent", "keep_max", None), ("withdraw_pending", None, None, ["req-a"])]


def test_preserve_person_is_not_keep_only(fixture):
    text = "别删查勇"
    op = operation("members", text, target="human", mode="preserve", value=["查勇"])
    edit, _ = compile_one(fixture, text, [op])
    assert not edit.remove_references and not edit.add_references
    assert edit.semantic_metrics["protectedMemberIds"] == ["secret-cha-id"]
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == [0]
    denied, _ = compile_one(fixture, text, [op,
        operation("members", text, target="human", mode="remove", value=["查勇"])])
    assert denied.action == "clarify" and not denied.semantic_operations


def test_count_keep_literal_is_a_state_assertion(fixture):
    _, draft, _ = fixture
    draft.target_agents = 2
    edit, _ = compile_one(fixture, "维持配置", [operation("count", "维持配置", target="agent", mode="keep", value=2)])
    assert edit.action == "query" and edit.target_agents is None
    bad, _ = compile_one(fixture, "维持配置", [operation("count", "维持配置", target="agent", mode="keep", value=3)])
    assert bad.action == "clarify"


def test_lossless_comma_evidence_compatibility_does_not_change_proposal(fixture):
    op = operation("count", "这份配置,按两位", target="agent", mode="exact", value=2)
    edit, _ = compile_one(fixture, "这份配置，按两位", [op])
    assert edit.action == "edit" and edit.semantic_operations == [op]
    assert edit.semantic_metrics["normalizations"] == ["evidence_comma_width"]
