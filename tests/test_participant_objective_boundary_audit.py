"""Independent GF-31 checks: objective protocol fences survive semantic cleanup."""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup


def operation(kind, value=None, *, mode=None, target=None, evidence="审计输入"):
    return {"op": kind, "target": target, "mode": mode, "value": value, "evidence": evidence}


@pytest.mark.parametrize("reverse", [False, True])
def test_unknown_reference_add_remove_conflict_rejected_atomically(setup, reverse):
    service, context, _ = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["韩舟"]))
    context = replace(context, text="岑悦 审计输入", message_id="unknown-collision")
    operations = [operation("members", ["岑悦"], mode="add", target="human"),
                  operation("members", ["岑悦"], mode="remove", target="human")]
    if reverse:
        operations.reverse()
    proposal = {"route": "related", "draft": 1, "ask": None, "ops": operations}
    original = deepcopy(proposal)
    edit, _ = compile_operations(proposal, context, [draft], service.resolver)
    assert edit.action == "clarify", "Unresolved identical refs still collide; unknown is not two different people."
    assert not edit.semantic_operations
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert proposal == original
    assert service.repository.load(context) == draft


def test_keep_only_cannot_implicitly_remove_requester_stored_as_legacy_alias(setup):
    service, context, _ = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["梁清", "韩舟"]))
    assert "梁清" in draft.references
    context = replace(context, text="韩舟 审计输入", message_id="legacy-owner-keep")
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None,
        "ops": [operation("members", ["韩舟"], mode="keep", target="human")]},
        context, [draft], service.resolver)
    assert edit.action == "clarify", "Requester protection must bind the actual ID before checking implied removal."
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_set_values_are_rejected_even_if_one_equals_prior(setup, reverse):
    service, context, _ = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计",
        display_name="初始组", add_references=["韩舟"]))
    context = replace(context, text="初始组 新名字 审计输入", message_id="name-collision")
    operations = [operation("set", "初始组", target="name"), operation("set", "新名字", target="name")]
    if reverse:
        operations.reverse()
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": operations},
        context, [draft], service.resolver)
    assert edit.action == "clarify", "Prior-state no-op detection must not erase an incompatible sibling declaration."
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


@pytest.mark.parametrize("action", ["query", "pause", "cancel", "confirm", "ignore", "show"])
def test_direct_edit_nonmutation_action_cannot_swallow_business_fields(setup, action):
    service, context, registrations = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["韩舟"]))
    current = replace(context, text="审计输入", message_id="legacy-invalid-" + action)
    with pytest.raises(ValueError):
        service.apply(current, ParticipantEdit(action=action, add_references=["何嘉"]),
            expected_revision=draft.revision, draft_id=draft.id)
    assert service.repository.load(context) == draft and not registrations


def test_discard_pending_cannot_be_combined_with_business_mutation(setup):
    service, context, registrations = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["韩舟"]))
    context = replace(context, text="原始请求", message_id="failure")
    pending = service.apply(context, ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"}),
        expected_revision=draft.revision, draft_id=draft.id)
    with pytest.raises(ValueError):
        service.apply(replace(context, message_id="invalid-compound", text="审计输入"),
            ParticipantEdit(action="edit", discard_pending_requirement=True, add_references=["何嘉"]),
            expected_revision=pending.revision, draft_id=pending.id)
    assert service.repository.load(context) == pending and not registrations


def test_keep_agent_cap_compares_effective_limit_not_default_storage_value(setup):
    service, context, _ = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["韩舟"]))
    assert draft.max_agents_source == "default" and draft.max_agents == 3 and draft.agent_limit == 8
    context = replace(context, text="审计输入", message_id="effective-cap-preservation")
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": [
        operation("count", target="agent", mode="keep_max"),
        operation("count", 3, target="agent", mode="max")]}, context, [draft], service.resolver)
    assert edit.action == "clarify", "Changing default 8 to explicit 3 violates the declared effective cap preservation."
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []


@pytest.mark.parametrize("status", ["created", "cancelled"])
def test_closed_draft_cannot_approve_a_fresh_member_mutation(setup, status):
    service, context, _ = setup
    draft = service.apply(context, ParticipantEdit(action="start", purpose="合成审计", add_references=["韩舟"]))
    # A model may receive a stale snapshot; compiler state fences are separate
    # from any later repository no-op and must not report this as approved.
    closed = draft.model_copy(update={"status": status})
    context = replace(context, text="何嘉 审计输入", message_id="closed-" + status)
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None,
        "ops": [operation("members", ["何嘉"], target="human", mode="add")]},
        context, [closed], service.resolver)
    assert edit.action == "clarify"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
