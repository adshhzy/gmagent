"""Explicit ceiling withdrawal is not target withdrawal (GF-22/25).

These are fixed-proposal execution tests, not evidence of LLM accuracy. Both
correct and over-broad proposals keep their original meaning in the audit.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest
from pydantic import ValidationError

from gmagent.group_formation.participant_operations import compile_operations, operation_output_schema
from gmagent.group_formation.participant_typed_protocol import parse_typed_result, typed_output_schema
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context
from test_participant_operation_iteration import compiler, op


def compile_(compiler, text, operations):
    context, draft, resolver = compiler
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    original = deepcopy(proposal)
    before = draft.model_dump()
    edit, _ = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert proposal == original and draft.model_dump() == before
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == operations
    assert audit["effectiveOperations"] == ([] if edit.action == "clarify" else operations)
    return edit


@pytest.mark.parametrize("target,word,field", [
    ("agent", "Agent", "max_agents"), ("human", "真人", "max_humans"),
    ("total", "总成员", "max_total_members"),
])
def test_explicit_clear_max_declares_only_the_ceiling(compiler, target, word, field):
    text = f"取消{word}上限"
    edit = compile_(compiler, text, [op("count", text, target=target, mode="clear_max")])
    assert edit.action == "edit" and edit.clear_limits == [field]
    assert edit.max_agents is None and edit.target_agents is None
    assert edit.agent_policy is None and not edit.refresh_agents


@pytest.mark.parametrize("text", ["取消Agent上限", "Agent人数上限先不设了", "Agent上限先不要了"])
def test_cap_only_language_does_not_authorize_existing_clear_all(compiler, text):
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="clear")])
    assert edit.action == "clarify" and edit.clear_limits == [] and edit.max_agents is None


@pytest.mark.parametrize("text,target", [
    ("别取消Agent上限", "agent"), ("不要取消Agent上限", "agent"),
    ("如果取消Agent上限呢", "agent"), ("他说取消Agent上限", "agent"),
    ("取消Agent目标", "agent"), ("取消真人上限", "agent"),
    ("取消Agent上限", "human"), ("Agent上限保持不变", "agent"),
])
def test_clear_max_rejects_missing_or_negated_permission(compiler, text, target):
    edit = compile_(compiler, text, [op("count", text, target=target, mode="clear_max")])
    assert edit.action == "clarify" and not edit.clear_limits


@pytest.mark.parametrize("text,evidence", [
    ("不要把Agent上限取消", "Agent上限取消"),
    ("Agent上限不要取消", "Agent上限不要取消"),
    ("Agent上限要不要取消", "Agent上限要不要取消"),
    ("别把Agent目标和上限取消", "Agent目标和上限取消"),
])
@pytest.mark.parametrize("mode", ["clear_max", "clear"])
def test_withdrawal_cannot_hide_negation_or_open_question(compiler, text, evidence, mode):
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode=mode)])
    assert edit.action == "clarify" and not edit.clear_limits


@pytest.mark.parametrize("negative", ["不", "不能", "不允许", "不准", "不想", "不用", "不得", "禁止", "不是", "并非", "没有"])
@pytest.mark.parametrize("mode,scope", [
    ("clear_max", "上限"), ("clear_target", "精确目标"), ("clear", "目标和上限"),
])
@pytest.mark.parametrize("shape", ["direct", "ba", "jiang"])
def test_all_withdrawal_modes_reject_direct_and_preposed_negative_scope(compiler, negative, mode, scope, shape):
    text = f"{negative}取消Agent{scope}" if shape == "direct" else f"{negative}{'把' if shape == 'ba' else '将'}Agent{scope}取消"
    evidence = text if shape == "direct" else f"Agent{scope}取消"
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode=mode)])
    assert edit.action == "clarify" and not edit.clear_limits and edit.max_agents is None


@pytest.mark.parametrize("mode,scope", [
    ("clear_max", "上限"), ("clear_target", "精确目标"), ("clear", "目标和上限"),
])
def test_truncated_evidence_cannot_hide_direct_forbiddance(compiler, mode, scope):
    evidence = f"取消Agent{scope}"
    text = f"不允许{evidence}"
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode=mode)])
    assert edit.action == "clarify" and not edit.clear_limits and edit.max_agents is None


@pytest.mark.parametrize("mode,scope,clears", [
    ("clear_max", "上限", ["max_agents"]),
    ("clear_target", "精确目标", ["target_agents"]),
    ("clear", "目标和上限", ["target_agents"]),
])
def test_other_subject_negative_clause_does_not_block_explicit_withdrawal(compiler, mode, scope, clears):
    evidence = f"取消Agent{scope}"
    text = f"不能取消真人上限，{evidence}"
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode=mode)])
    assert edit.action == "edit" and edit.clear_limits == clears
    assert edit.max_humans is None and edit.target_humans is None


def test_ceiling_withdrawal_keeps_explicitly_protected_target(compiler):
    text = "Agent精确目标不变，取消Agent上限"
    edit = compile_(compiler, text, [op("count", "取消Agent上限", target="agent", mode="clear_max")])
    assert edit.action == "edit" and edit.clear_limits == ["max_agents"]
    assert edit.target_agents is None and edit.max_agents is None


def test_wrong_clear_does_not_execute_legal_name_prefix(compiler):
    text = "群名改为采购组，取消Agent上限"
    edit = compile_(compiler, text, [op("set", "群名改为采购组", target="name", value="采购组"),
        op("count", "取消Agent上限", target="agent", mode="clear")])
    assert edit.action == "clarify" and edit.display_name is None and not edit.clear_limits


@pytest.mark.parametrize("target,text", [
    ("agent", "Agent目标取消，真人上限取消"),
    ("human", "Agent目标取消，真人上限取消"),
    ("agent", "Agent上限取消，Agent目标保留"),
])
def test_clear_cannot_borrow_other_field_or_subject_authority(compiler, target, text):
    edit = compile_(compiler, text, [op("count", text, target=target, mode="clear")])
    assert edit.action == "clarify" and not edit.clear_limits


def test_existing_clear_all_retains_its_declared_meaning(compiler):
    text = "Agent目标和上限都取消"
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="clear")])
    assert edit.action == "edit" and edit.clear_limits == ["target_agents"] and edit.max_agents == 8


def test_target_and_ceiling_withdrawals_bind_to_separate_subjects(compiler):
    text = "取消Agent目标，取消真人上限"
    edit = compile_(compiler, text, [
        op("count", "取消Agent目标", target="agent", mode="clear_target"),
        op("count", "取消真人上限", target="human", mode="clear_max")])
    assert edit.action == "edit" and edit.clear_limits == ["target_agents", "max_humans"]
    assert edit.max_agents is None and edit.target_humans is None


@pytest.mark.parametrize("text", ["Agent人数上限先不设了", "Agent上限先不要了", "撤掉Agent上限"])
def test_ceiling_withdrawal_colloquialisms_use_explicit_mode(compiler, text):
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="clear_max")])
    assert edit.action == "edit" and edit.clear_limits == ["max_agents"]


@pytest.mark.parametrize("value", [0, 3, "不限"])
def test_clear_max_cannot_repurpose_a_value(compiler, value):
    text = "取消Agent上限"
    edit = compile_(compiler, text, [op("count", text, target="agent", mode="clear_max", value=value)])
    assert edit.action == "clarify" and not edit.clear_limits


@pytest.mark.parametrize("reverse", [False, True])
def test_clear_and_set_same_ceiling_reject_the_whole_batch(compiler, reverse):
    operations = [op("count", "取消Agent上限", target="agent", mode="clear_max"),
        op("count", "Agent上限四个", target="agent", mode="max", value=4)]
    if reverse:
        operations.reverse()
    edit = compile_(compiler, "取消Agent上限，Agent上限四个", operations)
    assert edit.action == "clarify" and not edit.clear_limits and edit.max_agents is None


def test_typed_clear_max_maps_losslessly_and_is_exposed_in_both_schemas():
    wire = dict(route="related", draft=1, ask=None, actions=[
        dict(kind="quantity", target="agent", relation="clear_max", value=None, evidence="取消Agent上限")])
    result = parse_typed_result(json.dumps(wire))
    assert result.ops[0].mode == "clear_max" and result.ops[0].value is None
    assert result._raw_operations == wire["actions"]
    assert "clear_max" in json.dumps(operation_output_schema())
    assert "clear_max" in json.dumps(typed_output_schema())
    wire["actions"][0]["value"] = 3
    with pytest.raises(ValidationError):
        parse_typed_result(json.dumps(wire))


@pytest.mark.parametrize("target,word,maximum,goal", [
    ("agent", "Agent", "max_agents", "target_agents"),
    ("human", "真人", "max_humans", "target_humans"),
    ("total", "总成员", "max_total_members", "target_total_members"),
])
def test_ceiling_withdrawal_persists_target_and_unrelated_fields(tmp_path, target, word, maximum, goal):
    context, _, _ = fixture_context(dict(id="clear-max", text="建群讨论采购", fixture="start"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "clear-max.sqlite3"))
    draft = service.apply(context, ParticipantEdit(action="start", purpose="讨论采购"))
    setattr(draft, maximum, 4)
    setattr(draft, goal, 2)
    draft.max_agents_source = "explicit"
    service.repository.mutate(replace(context, message_id="seed-limits"), lambda prior: draft)
    text = f"取消{word}上限"
    context = replace(context, message_id="withdraw-ceiling", text=text)
    edit = compile_((context, draft, service.resolver), text,
        [op("count", text, target=target, mode="clear_max")])
    assert edit.action == "edit"
    service.apply(context, edit, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert getattr(saved, maximum) == (8 if target == "agent" else None)
    assert getattr(saved, goal) == 2
    assert saved.purpose == draft.purpose and saved.display_name == draft.display_name
    assert saved.references == draft.references and not saved.external_group_id
    if target == "agent":
        assert saved.max_agents_source == "default"


@pytest.mark.parametrize("negative", ["不能", "不允许", "不准"])
@pytest.mark.parametrize("target,word,mode,scope", [
    ("agent", "Agent", "clear_max", "上限"),
    ("human", "真人", "clear_target", "精确目标"),
    ("total", "总成员", "clear", "目标和上限"),
])
@pytest.mark.parametrize("rename_prefix", [False, True])
def test_denied_withdrawal_persistence_is_atomic_with_legal_sibling(tmp_path, negative, target, word, mode, scope, rename_prefix):
    context, seeds, resolver = fixture_context(dict(id="deny-withdrawal", text="", fixture="mixed"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "denied-withdrawal.sqlite3"), resolver=resolver)
    draft = seeds[0]
    draft.max_agents, draft.target_agents, draft.max_agents_source = 4, 2, "explicit"
    draft.max_humans, draft.target_humans = 4, 3
    draft.max_total_members, draft.target_total_members = 7, 5
    service.repository.mutate(replace(context, message_id="seed-denial"), lambda prior: draft)
    before = service.repository.load(context).model_dump()
    evidence = f"取消{word}{scope}"
    text = f"{negative}{evidence}"
    operations = [op("count", evidence, target=target, mode=mode)]
    if rename_prefix:
        text = "群名改为采购组，" + text
        operations.insert(0, op("set", "群名改为采购组", target="name", value="采购组"))
    context = replace(context, text=text, message_id="denied-withdrawal")
    edit = compile_((context, draft, resolver), text, operations)
    assert edit.action == "clarify" and edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    result = service.apply(context, edit, expected_revision=draft.revision)
    saved = service.repository.load(context).model_dump()
    for field in ("max_agents", "target_agents", "max_agents_source", "max_humans", "target_humans",
                  "max_total_members", "target_total_members", "display_name", "purpose", "references", "participants"):
        assert saved[field] == before[field], field
    assert result.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert result.routing_trace.get("operations", []) == []
    assert not result.external_group_id and not saved["external_group_id"]
    if not rename_prefix:
        assert saved["pending_requirements"] == before["pending_requirements"]
    else:
        assert len(saved["pending_requirements"]) == 1
        assert saved["pending_requirements"][0].get("opaque") is True
        assert "群名改为采购组" in saved["pending_requirements"][0]["text"]


def test_denied_withdrawal_keeps_unexecuted_purpose_sibling_opaque(tmp_path):
    context, seeds, resolver = fixture_context(dict(id="deny-purpose", text="", fixture="mixed"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "denied-purpose.sqlite3"), resolver=resolver)
    draft = seeds[0]
    service.repository.mutate(replace(context, message_id="seed-purpose"), lambda prior: draft)
    before = service.repository.load(context).model_dump()
    context = replace(context, text="用途改为采购复盘，不能取消Agent上限", message_id="denied-purpose")
    edit = compile_((context, draft, resolver), context.text, [
        op("set", "用途改为采购复盘", target="purpose", value="采购复盘"),
        op("count", "取消Agent上限", target="agent", mode="clear_max")])
    assert edit.action == "clarify"
    service.apply(context, edit, expected_revision=draft.revision)
    saved = service.repository.load(context).model_dump()
    assert saved["purpose"] == before["purpose"] and saved["max_agents"] == before["max_agents"]
    assert len(saved["pending_requirements"]) == 1
    assert saved["pending_requirements"][0].get("opaque") is True
    assert "用途改为采购复盘" in saved["pending_requirements"][0]["text"]


def test_denied_cap_with_bare_target_tail_remains_pending_atomically(tmp_path):
    context, seeds, resolver = fixture_context(dict(id="deny-target-tail", text="", fixture="mixed"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "denied-target-tail.sqlite3"), resolver=resolver)
    draft = seeds[0]
    draft.max_agents, draft.target_agents = 4, 3
    service.repository.mutate(replace(context, message_id="seed-target-tail"), lambda prior: draft)
    context = replace(context, text="不能取消Agent上限但目标2个", message_id="denied-target-tail")
    edit = compile_((context, draft, resolver), context.text, [
        op("count", "取消Agent上限", target="agent", mode="clear_max"),
        op("count", "目标2个", target="agent", mode="exact", value=2)])
    assert edit.action == "clarify" and not edit.semantic_operations
    service.apply(context, edit, expected_revision=draft.revision)
    saved = service.repository.load(context)
    assert saved.max_agents == 4 and saved.target_agents == 3
    assert len(saved.pending_requirements) == 1
    assert saved.pending_requirements[0].get("opaque") is True
    assert saved.pending_requirements[0]["text"] == context.text
    assert not saved.external_group_id


@pytest.mark.parametrize("polite", ["能不能", "可不可以"])
@pytest.mark.parametrize("shape", ["direct", "ba", "jiang"])
@pytest.mark.parametrize("full_evidence", [False, True])
@pytest.mark.parametrize("mode,scope,clears", [
    ("clear_max", "上限", ["max_agents"]),
    ("clear_target", "精确目标", ["target_agents"]),
    ("clear", "目标和上限", ["target_agents"]),
])
def test_polite_withdrawal_request_is_not_an_embedded_negative(compiler, polite, shape, full_evidence, mode, scope, clears):
    if shape == "direct":
        evidence = f"取消Agent{scope}"
        text = f"{polite}{evidence}"
    else:
        evidence = f"Agent{scope}取消"
        text = f"{polite}先{'把' if shape == 'ba' else '将'}{evidence}"
    if full_evidence:
        evidence = text
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode=mode)])
    assert edit.action == "edit" and edit.clear_limits == clears
    assert edit.max_humans is None and edit.target_humans is None


@pytest.mark.parametrize("text,evidence", [
    ("我不能取消Agent上限", "取消Agent上限"),
    ("我不可以将Agent上限取消", "Agent上限取消"),
    ("能不能先核对名单，不能取消Agent上限", "取消Agent上限"),
    ("可不可以先聊聊，不可以将Agent上限取消", "Agent上限取消"),
    ("能不能别取消Agent上限", "取消Agent上限"),
])
def test_polite_prefix_elsewhere_does_not_erase_actual_denial(compiler, text, evidence):
    edit = compile_(compiler, text, [op("count", evidence, target="agent", mode="clear_max")])
    assert edit.action == "clarify" and not edit.clear_limits and edit.max_agents is None
