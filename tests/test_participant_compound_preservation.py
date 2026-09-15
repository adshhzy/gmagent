"""Declared quantity preservation remains in the audit and cannot become a write.

Synthetic fixed-proposal tests: valid keep/null is a field assertion, never an
excuse to rewrite a wrong clear, guess a target, or execute a legal sibling of
an invalid proposal. The persisted sequence consumes the real prior state.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_field_constraints import source_guards, pending_constraint
from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_operation_iteration import compiler, op


SUBJECTS = [("agent", "Agent", "agents"), ("human", "真人", "humans"),
            ("total", "总成员", "total_members")]


def compile_proposal(compiler, text, operations):
    context, draft, resolver = compiler
    draft.max_agents, draft.max_agents_source, draft.target_agents = 5, "explicit", 3
    draft.max_humans, draft.target_humans = 5, 3
    draft.max_total_members, draft.target_total_members = 8, 6
    proposal = dict(route="related", draft=1, ask=None, ops=deepcopy(operations))
    original, before = deepcopy(proposal), draft.model_dump()
    edit, mode = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert proposal == original and draft.model_dump() == before
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == operations
    if edit.action == "clarify":
        assert audit["effectiveOperations"] == []
        assert not edit.semantic_operations and not edit.clear_limits
        assert edit.display_name is None and edit.target_agents is None
    return edit, mode


@pytest.mark.parametrize("target,label,stem", SUBJECTS)
@pytest.mark.parametrize("scope,prefix", [("上限", "max_"), ("目标", "target_")])
@pytest.mark.parametrize("shape", ["不能取消{field}", "不要把{field}取消", "{field}不允许撤销"])
def test_declared_preservation_plus_query_keeps_field_and_audit(compiler, target, label, stem, scope, prefix, shape):
    protection = shape.format(field=label + scope)
    query = "看看当前设置"
    operations = [op("count", protection, target=target, mode="keep"), op("query", query, mode="status")]
    edit, mode = compile_proposal(compiler, protection + "，" + query, operations)
    assert mode == "llm_ops" and edit.action == "query" and edit.query_kind == "status"
    assert not edit.refresh_agents and not edit.clear_limits and edit.agent_policy is None
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["noEffectOperationIndices"] == [0]
    assert audit["effectiveOperations"] == [operations[1]]
    assert any(prefix + stem in guard["fields"] for guard in edit.semantic_metrics["fieldConstraints"])


@pytest.mark.parametrize("target,label,stem", SUBJECTS)
def test_keep_cap_does_not_protect_target_or_reverse_model_order(compiler, target, label, stem):
    protection, change = f"不能取消{label}上限", f"{label}目标改为4个"
    operations = [op("count", change, target=target, mode="exact", value=4),
                  op("count", protection, target=target, mode="keep")]
    edit, mode = compile_proposal(compiler, protection + "，" + change, operations)
    assert mode == "llm_ops" and edit.action == "edit"
    assert getattr(edit, "target_" + stem) == 4 and getattr(edit, "max_" + stem) is None
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == [1]


@pytest.mark.parametrize("target,label,stem", SUBJECTS)
@pytest.mark.parametrize("reverse", [False, True])
def test_declared_keep_conflicting_same_field_mutation_is_atomic(compiler, target, label, stem, reverse):
    protection, change = f"不能取消{label}上限", f"{label}上限改为6个"
    operations = [op("count", protection, target=target, mode="keep"),
                  op("count", change, target=target, mode="max", value=6)]
    if reverse:
        operations.reverse()
    edit, _ = compile_proposal(compiler, protection + "，" + change, operations)
    assert edit.action == "clarify" and getattr(edit, "max_" + stem) is None


@pytest.mark.parametrize("target,label,stem", SUBJECTS)
def test_denied_withdrawal_without_keep_does_not_forbid_independent_cap_adjustment(compiler, target, label, stem):
    protection, change = f"不能取消{label}上限", f"{label}上限改为6个"
    assert source_guards(protection) == []  # Denial of clearing is not a ban on every edit.
    edit, mode = compile_proposal(compiler, protection + "，" + change,
        [op("count", change, target=target, mode="max", value=6)])
    assert mode == "llm_ops" and edit.action == "edit" and getattr(edit, "max_" + stem) == 6


@pytest.mark.parametrize("text,evidence", [
    ("能不能取消Agent上限", "能不能取消Agent上限"),
    ("可不可以取消Agent上限", "可不可以取消Agent上限"),
    ("如果不能取消Agent上限呢", "不能取消Agent上限"),
    ("同事说不能取消Agent上限", "不能取消Agent上限"),
    ("不能取消Agent上限", "取消Agent上限"),
    ("不能取消Agent上限但名字改为采购组", "不能取消Agent上限但名字改为采购组"),
    ("不能取消真人上限", "不能取消真人上限"),
    ("不能取消Agent政策", "不能取消Agent政策"),
])
def test_incomplete_polite_nonassertive_or_wrong_scope_keep_does_not_turn_into_query(compiler, text, evidence):
    edit, _ = compile_proposal(compiler, text + "，看看名单", [
        op("count", evidence, target="agent", mode="keep"), op("query", "看看名单", mode="status")])
    assert edit.action == "clarify"


@pytest.mark.parametrize("value", [0, 3, 5, "3", True])
def test_keep_cannot_guess_or_repurpose_a_quantity_literal(compiler, value):
    protection = "不能取消Agent上限"
    edit, _ = compile_proposal(compiler, protection + "，看看名单", [
        op("count", protection, target="agent", mode="keep", value=value),
        op("query", "看看名单", mode="status")])
    assert edit.action == "clarify"


@pytest.mark.parametrize("target", ["agent", "human", "total"])
def test_other_fields_cannot_be_arbitrarily_relabelled_as_one_quantity(compiler, target):
    edit, _ = compile_proposal(compiler, "其他不变，看看名单", [
        op("count", "其他不变", target=target, mode="keep"), op("query", "看看名单", mode="status")])
    assert edit.action == "clarify"


def test_valid_keep_cannot_hide_wrong_clear_or_apply_name_prefix(compiler):
    text = "群名改为评审组，不能取消Agent上限，看看名单"
    edit, _ = compile_proposal(compiler, text, [
        op("set", "群名改为评审组", target="name", value="评审组"),
        op("count", "不能取消Agent上限", target="agent", mode="keep"),
        op("count", "取消Agent上限", target="agent", mode="clear_max"),
        op("query", "看看名单", mode="status")])
    assert edit.action == "clarify" and edit.display_name is None


def test_empty_proposal_does_not_claim_to_have_processed_keep_and_query(compiler):
    edit, _ = compile_proposal(compiler, "不能取消Agent上限，看看名单", [])
    assert edit.action == "clarify"


@pytest.mark.parametrize("prefix", ["能不能", "可不可以"])
def test_positive_polite_clear_remains_an_explicit_clear_not_preservation(compiler, prefix):
    text = prefix + "取消Agent上限"
    operation = op("count", text, target="agent", mode="clear_max")
    edit, mode = compile_proposal(compiler, text, [operation])
    assert mode == "llm_ops" and edit.action == "edit" and edit.clear_limits == ["max_agents"]
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == [operation]


def test_typed_keep_quantity_has_the_same_nonmutating_protocol(compiler):
    context, draft, resolver = compiler
    text = "不能取消Agent上限，看看名单"
    raw = dict(route="related", draft=1, ask=None, actions=[
        dict(kind="quantity", target="agent", relation="keep", value=None, evidence="不能取消Agent上限"),
        dict(kind="query", mode="status", proposalIndices=None, evidence="看看名单")])
    original = deepcopy(raw)
    parsed = parse_typed_result(json.dumps(raw, ensure_ascii=False))
    edit, mode = compile_operations(parsed, replace(context, text=text), [draft], resolver)
    assert raw == original
    assert mode == "llm_ops" and edit.action == "query" and not edit.refresh_agents
    audit = edit.semantic_metrics["decisionAudit"]
    assert [item["op"] for item in audit["proposedOperations"]] == ["count", "query"]
    assert audit["noEffectOperationIndices"] == [0]


def test_keep_query_interruption_then_polite_clear_uses_persisted_state(setup):
    service, context, groups = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="评审", add_references=["韩舟"],
        max_humans=4, target_humans=2))
    assert prior.max_humans == 4 and prior.target_humans == 2
    for index, (text, operations, expected_cap) in enumerate([
        ("不能取消真人上限，看看名单", [op("count", "不能取消真人上限", target="human", mode="keep"),
         op("query", "看看名单", mode="status")], 4),
        ("可不可以取消真人上限", [op("count", "可不可以取消真人上限", target="human", mode="clear_max")], None),
        ("看看当前设置", [op("query", "看看当前设置", mode="status")], None),
    ]):
        chat = replace(context, text="中午吃什么", message_id=f"interruption-{index}")
        assert not service.claims(chat)
        assert service.repository.load(chat).model_dump() == prior.model_dump()
        current = replace(context, text=text, message_id=f"preservation-{index}")
        before = prior.model_dump()
        proposal = dict(route="related", draft=1, ask=None, ops=operations)
        edit, mode = compile_operations(proposal, current, [prior], service.resolver)
        assert edit.action == ("edit" if index == 1 else "query")
        service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
        saved = service.repository.load(current)
        assert saved.max_humans == expected_cap and saved.target_humans == 2
        assert not saved.pending_requirements and not groups
        assert saved.purpose == prior.purpose and saved.participants == prior.participants
        if edit.action == "query":
            assert saved.model_dump() == before
        prior = saved


def test_transaction_revalidates_declared_keep_after_compiled_edit_is_tampered(setup):
    service, context, groups = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="评审", add_references=["韩舟"],
        max_humans=4, target_humans=2))
    current = replace(context, text="不能取消真人上限，真人目标改为3个", message_id="tampered-keep")
    operations = [op("count", "不能取消真人上限", target="human", mode="keep"),
                  op("count", "真人目标改为3个", target="human", mode="exact", value=3)]
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
        current, [prior], service.resolver)
    assert edit.action == "edit" and edit.target_humans == 3 and edit.max_humans is None
    edit.max_humans = 5
    # Do not trust a caller-maintained fields list; bind original proposal again.
    edit.semantic_metrics.pop("fieldConstraints", None)
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert saved.max_humans == 4 and saved.target_humans == 2 and not groups
    assert saved.participants == prior.participants
    assert service.repository.load(context).model_dump() == saved.model_dump()
    assert saved.status == "needs_input"
    assert saved.pending_requirements[0]["remainingFields"] == ["target_humans"]
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    # Completing the actual failed target amendment must not require a new cap
    # edit merely because the previous model also asserted keep(cap).
    continued = replace(context, text="真人目标改为3个", message_id="complete-target-only")
    correct, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=[
        op("count", continued.text, target="human", mode="exact", value=3)]),
        continued, [saved], service.resolver)
    assert correct.action == "edit"
    completed = service.apply(continued, correct, mode, draft_id=saved.id, expected_revision=saved.revision)
    assert completed.max_humans == 4 and completed.target_humans == 3
    assert not completed.pending_requirements and not groups
    assert service.repository.load(context).model_dump() == completed.model_dump()


def test_keep_query_neither_resolves_old_pending_nor_renews_draft(setup):
    service, context, groups = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="评审", add_references=["韩舟"],
        max_humans=4, target_humans=2))
    rejected_context = replace(context, text="真人上限改为1个", message_id="rejected-human-cap")
    rejected, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=[
        op("count", rejected_context.text, target="human", mode="max", value=1)]),
        rejected_context, [prior], service.resolver)
    assert rejected.action == "clarify"
    saved = service.apply(rejected_context, rejected, mode, draft_id=prior.id, expected_revision=prior.revision)
    before = saved.model_dump()
    assert saved.pending_requirements and saved.max_humans == 4
    current = replace(context, text="不能取消真人上限，看看名单", message_id="query-pending")
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=[
        op("count", "不能取消真人上限", target="human", mode="keep"),
        op("query", "看看名单", mode="status")]), current, [saved], service.resolver)
    assert edit.action == "query"
    service.apply(current, edit, mode, draft_id=saved.id, expected_revision=saved.revision)
    assert service.repository.load(context).model_dump() == before and not groups


def test_colloquial_also_keeps_total_cap_not_target_or_actual_count(compiler):
    context, draft, resolver = compiler
    # Deliberately distinct: cap 6, configured target 5, actual humans 3 and no
    # selected Agents. Keeping the ceiling cannot assert any of those counts.
    draft.max_total_members, draft.target_total_members = 6, 5
    draft.agent_policy, draft.target_agents = "not_requested", None
    text = "总成员上限也保持不变，看看名单"
    operations = [op("count", "总成员上限也保持不变", target="total", mode="keep"),
                  op("query", "看看名单", mode="status")]
    before = draft.model_dump()
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
        replace(context, text=text), [draft], resolver)
    assert mode == "llm_ops" and edit.action == "query" and draft.model_dump() == before
    assert edit.target_total_members is None and edit.max_total_members is None
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == [0]
    assert source_guards("总成员上限也保持不变")[0].fields == {"max_total_members"}


@pytest.mark.parametrize("tail", ["但目标改为四个", "并把黄挺拉上", "然后群名改为采购组"])
def test_colloquial_also_does_not_swallow_unparsed_tail(compiler, tail):
    text = "总成员上限也保持不变" + tail
    edit, _ = compile_proposal(compiler, text, [op("count", text, target="total", mode="keep")])
    assert edit.action == "clarify"


def rejected_keep_audit(text="不能取消真人上限"):
    return {"proposedRoute": "related", "proposedAsk": None, "outcome": "rejected", "effectiveOperations": [],
            "proposedOperations": [op("count", text, target="human", mode="keep")]}


@pytest.mark.parametrize("tail", ["", "，看看名单", "，看看当前设置", "，当前上限多少"])
def test_rejected_pure_keep_or_status_has_no_phantom_pending(compiler, tail):
    current = replace(compiler[0], text="不能取消真人上限" + tail)
    assert pending_constraint(current, "max_humans", rejected_keep_audit()) is None


@pytest.mark.parametrize("tail,fields,opaque", [
    ("真人目标改为3个", {"target_humans"}, False),
    ("群名改为采购组", {"display_name"}, False),
    ("看看名单并把黄挺拉上", set(), True),
    ("其他事情按我刚才说的办", set(), True),
])
def test_pending_reproves_keep_and_retains_complete_unexecuted_tail(compiler, tail, fields, opaque):
    current = replace(compiler[0], text="不能取消真人上限，" + tail)
    requirement = pending_constraint(current, "max_humans", rejected_keep_audit())
    assert requirement["text"] == current.text and requirement["reason"] == "field_constraint"
    assert set(requirement["remainingFields"]) == fields and requirement["opaque"] is opaque


@pytest.mark.parametrize("change", ["no_proposal", "wrong_field", "cropped", "not_rejected", "effective_not_empty"])
def test_unverified_audit_cannot_forge_a_field_constraint_pending(compiler, change):
    audit = rejected_keep_audit()
    if change == "no_proposal":
        audit["proposedOperations"] = []
    elif change == "wrong_field":
        audit["proposedOperations"][0]["target"] = "agent"
    elif change == "cropped":
        audit["proposedOperations"][0]["evidence"] = "取消真人上限"
    elif change == "not_rejected":
        audit["outcome"] = "validated"
    else:
        audit["effectiveOperations"] = [op("count", "真人目标改为3个", target="human", mode="exact", value=3)]
    current = replace(compiler[0], text="不能取消真人上限，真人目标改为3个")
    assert pending_constraint(current, "max_humans", audit) is None


@pytest.mark.parametrize("target,label,stem", SUBJECTS)
@pytest.mark.parametrize("reverse", [False, True])
def test_quantity_keep_cannot_validate_unrelated_member_keep_sibling(compiler, target, label, stem, reverse):
    protection = f"不能取消{label}上限"
    operations = [op("count", protection, target=target, mode="keep"),
                  op("members", protection, target="human", mode="keep")]
    if reverse:
        operations.reverse()
    operations.append(op("query", "看看名单", mode="status"))
    edit, _ = compile_proposal(compiler, protection + "，看看名单", operations)
    assert edit.action == "clarify" and edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == []
    assert not edit.add_references and not edit.remove_references


@pytest.mark.parametrize("guard", ["Agent上限保持不变", "真人目标保持不变", "群名保持不变", "其他不变"])
def test_nonroster_source_guard_cannot_relabel_invalid_member_keep_as_no_effect(compiler, guard):
    edit, _ = compile_proposal(compiler, guard + "，看看名单", [
        op("members", guard, target="human", mode="keep"), op("query", "看看名单", mode="status")])
    assert edit.action == "clarify"


@pytest.mark.parametrize("roster", ["真人名单保持不变", "真人名单也保持不变", "名单保持不变"])
def test_explicit_roster_keep_remains_valid_alongside_quantity_keep_and_query(compiler, roster):
    protection = "不能取消Agent上限"
    operations = [op("count", protection, target="agent", mode="keep"),
                  op("members", roster, target="human", mode="keep"), op("query", "看看名单", mode="status")]
    edit, mode = compile_proposal(compiler, protection + "，" + roster + "，看看名单", operations)
    assert mode == "llm_ops" and edit.action == "query"
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == [0, 1]
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == [operations[2]]
    assert not edit.add_references and not edit.remove_references and not edit.refresh_agents
