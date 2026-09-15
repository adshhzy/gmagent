"""Quantity reminders preserve rejected fields, never executable decisions."""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_pending import pending_requirement, resolve_requirements
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup


def initial(service, context):
    return service.apply(context, ParticipantEdit(action="start", purpose="复盘",
        add_references=["韩舟"], agent_policy="requested", target_agents=4, max_agents=4), expected_revision=0)


def compiled(service, context, draft, text, field="agent", mode="max", value=2):
    current = replace(context, text=text, message_id="pending-" + text)
    proposal = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "count", "target": field, "mode": mode, "value": value, "evidence": text}]}
    before = deepcopy(proposal)
    edit, parser = compile_operations(proposal, current, [draft], service.resolver)
    assert proposal == before
    return current, edit, parser


def test_target_answer_does_not_erase_rejected_cap_and_query_is_read_only(setup):
    service, context, groups = setup
    draft = initial(service, context)
    current, rejected, parser = compiled(service, context, draft, "Agent上限降到2个")
    assert rejected.action == "clarify"
    saved = service.apply(current, rejected, parser, draft_id=draft.id, expected_revision=draft.revision)
    assert saved.target_agents == saved.max_agents == 4
    record = saved.pending_requirements[0]
    assert record["quantityRequirements"] == [{"field": "max_agents", "relation": "max", "value": 2,
                                               "evidence": current.text}]
    assert rejected.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    answer = replace(context, text="Agent目标改成2个", message_id="answer-target")
    changed = service.apply(answer, ParticipantEdit(action="edit", target_agents=2), draft_id=saved.id,
                            expected_revision=saved.revision)
    assert changed.pending_requirements == saved.pending_requirements
    assert changed.target_agents == 2 and changed.max_agents == 4
    before = service.repository.load(context, draft.id).model_dump()
    service.apply(replace(context, text="看看名单", message_id="read"),
                  ParticipantEdit(action="query"), draft_id=draft.id)
    assert service.repository.load(context, draft.id).model_dump() == before
    blocked = service.apply(replace(context, text="确认建群", message_id="confirm"),
        ParticipantEdit(action="confirm"), draft_id=draft.id, expected_revision=changed.revision)
    assert blocked.status != "created" and not groups
    done = service.apply(replace(context, text="Agent上限改成2个", message_id="answer-cap"),
        ParticipantEdit(action="edit", max_agents=2), draft_id=draft.id, expected_revision=blocked.revision)
    assert not done.pending_requirements and done.max_agents == done.target_agents == 2


@pytest.mark.parametrize("text,mode,value,field", [
    ("Agent总共五个", "exact", 5, "target_agents"),
    ("Agent顶多两个", "max", 2, "max_agents"),
    ("Agent不能超过两个", "max", 2, "max_agents"),
    ("Agent别超过两个", "max", 2, "max_agents"),
])
def test_grounded_rejected_quantity_is_preserved_without_verb_whitelist(setup, text, mode, value, field):
    service, context, _ = setup
    draft = initial(service, context)
    current, rejected, _ = compiled(service, context, draft, text, mode=mode, value=value)
    assert rejected.action == "clarify" and rejected.semantic_metrics["stateConflict"]
    requirement = pending_requirement(current, rejected)
    assert requirement and requirement["quantityRequirements"][0]["field"] == field
    assert requirement["quantityRequirements"][0]["value"] == value


def test_two_subjects_release_only_the_field_actually_addressed(setup):
    service, context, _ = setup
    requirement = {"id": "old", "text": "Agent上限2个，真人上限3位", "reason": "count", "messageId": "old",
        "quantityTargets": ["agent", "human"], "quantityRequirements": [
            {"field": "max_agents", "relation": "max", "value": 2, "evidence": "Agent上限2个"},
            {"field": "max_humans", "relation": "max", "value": 3, "evidence": "真人上限3位"}]}
    remaining = resolve_requirements([requirement], context,
        ParticipantEdit(action="edit", max_agents=2), service.resolver)
    assert remaining[0]["quantityTargets"] == ["human"]
    assert remaining[0]["quantityRequirements"] == requirement["quantityRequirements"][1:]
    assert remaining[0]["id"] == "old" and remaining[0]["text"] == requirement["text"]
    assert not resolve_requirements(remaining, context,
        ParticipantEdit(action="edit", max_humans=3), service.resolver)
    assert len(requirement["quantityRequirements"]) == 2


@pytest.mark.parametrize("edit", [ParticipantEdit(action="edit", target_agents=2),
                                 ParticipantEdit(action="edit", clear_limits=["target_agents"]),
                                 ParticipantEdit(action="edit", display_name="新名字")])
def test_legacy_cap_is_not_cleared_by_unrelated_field(setup, edit):
    service, context, _ = setup
    old = {"text": "Agent上限减少到2个", "reason": "count", "quantityTargets": ["agent"]}
    assert resolve_requirements([old], context, edit, service.resolver) == [old]


def test_legacy_cap_can_be_resolved_by_same_field_without_migrating_other_records(setup):
    service, context, _ = setup
    old = {"text": "Agent上限减少到2个", "reason": "count", "quantityTargets": ["agent"]}
    opaque = {"text": "按之前说的配Agent并通知小组", "reason": "count", "quantityTargets": ["agent"]}
    assert resolve_requirements([old, opaque], context,
        ParticipantEdit(action="edit", max_agents=2), service.resolver) == [opaque]


def test_rejected_wrong_number_never_becomes_structured_requirement(setup):
    service, context, _ = setup
    draft = initial(service, context)
    current, rejected, _ = compiled(service, context, draft, "Agent上限降到2个", value=7)
    assert rejected.action == "clarify"
    reminder = pending_requirement(current, rejected)
    assert reminder is None or "quantityRequirements" not in reminder


def test_invalid_or_unknown_structured_scope_cannot_be_silently_released(setup):
    service, context, _ = setup
    for value in ([], None, [{"field": "max_agents"}], [{"field": "purpose", "relation": "exact", "value": 2}],
                  [{"field": [], "relation": "max", "value": 2, "evidence": "Agent上限2个"}],
                  [{"field": "max_agents", "relation": [], "value": 2, "evidence": "Agent上限2个"}]):
        old = {"text": "Agent上限2个", "reason": "count", "quantityTargets": ["agent"],
               "quantityRequirements": value}
        assert resolve_requirements([old], context,
            ParticipantEdit(action="edit", max_agents=2), service.resolver) == [old]


def test_state_rejected_mixed_batch_retains_whole_opaque_request(setup):
    service, context, _ = setup
    draft = initial(service, context)
    current = replace(context, text="Agent上限两个，用途改成供应链协作", message_id="mixed")
    proposal = {"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "count", "target": "agent", "mode": "max", "value": 2, "evidence": "Agent上限两个"},
        {"op": "set", "target": "purpose", "value": "供应链协作", "evidence": "用途改成供应链协作"}]}
    rejected, _ = compile_operations(proposal, current, [draft], service.resolver)
    assert rejected.action == "clarify" and rejected.semantic_metrics["stateConflict"] is True
    reminder = pending_requirement(current, rejected)
    assert reminder["text"] == current.text and reminder["opaque"] is True
    assert resolve_requirements([reminder], current,
        ParticipantEdit(action="edit", max_agents=4), service.resolver) == [reminder]
    assert rejected.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
