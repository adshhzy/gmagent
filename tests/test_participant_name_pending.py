"""Rejected names remain non-executable, durable compound requirements."""
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_pending import pending_requirement
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_name_contracts import seed, submit


TOO_LONG_NAME = "甲" * 41


def reject_name(service, context, suffix="", message_id="rejected-name"):
    return submit(service, context, "群名改为" + TOO_LONG_NAME + suffix, message_id)[0]


def test_rejected_name_is_durable_and_confirmation_cannot_silently_skip_it(setup):
    service, context, groups = setup
    before = seed(service, context)
    rejected = reject_name(service, context)
    assert rejected.display_name == before.display_name
    assert rejected.status == "needs_input"
    assert rejected.pending_requirements[0]["reason"] == "name"
    assert rejected.pending_requirements[0]["namePending"]
    blocked, _ = submit(service, context, "确认建群", "confirm-with-unresolved-name")
    assert blocked.status == "needs_input" and not groups
    repaired, _ = submit(service, context, "群名改为发布评审室", "valid-rename")
    assert repaired.display_name == "发布评审室"
    assert not repaired.pending_requirements and repaired.status == "ready"


def test_name_then_member_repair_consumes_real_previous_state_without_partial_execution(setup):
    service, context, groups = setup
    before = seed(service, context)
    rejected = reject_name(service, context, "，拉上杜妍")
    assert rejected.references == before.references
    assert rejected.display_name == before.display_name
    assert rejected.pending_requirements[0]["references"] == ["杜妍"]
    renamed, _ = submit(service, context, "群名改为发布评审室", "name-fixed")
    assert renamed.display_name == "发布评审室"
    assert renamed.references == before.references
    assert not renamed.pending_requirements[0]["namePending"]
    assert renamed.pending_requirements[0]["references"] == ["杜妍"]
    blocked, _ = submit(service, context, "确认建群", "member-still-pending")
    assert blocked.status == "needs_input" and not groups
    invited, _ = submit(service, context, "拉上杜妍", "member-fixed")
    assert not invited.pending_requirements
    assert invited.status == "ready"
    assert {p.directory_id for p in invited.participants} == {"owner", "supply", "finance", "qa"}
    confirmation = replace(context, text="确认建群", message_id="confirm-fixed-draft")
    edit, complete = service.parse(confirmation, service.repository.load(confirmation))
    assert complete
    created = service.apply(confirmation, edit)
    assert created.status == "created" and len(groups) == 1
    persisted = service.repository.load(confirmation)
    assert persisted.status == "created" and not persisted.pending_requirements
    assert persisted.display_name == "发布评审室"
    assert {p.directory_id for p in persisted.participants} == {"owner", "supply", "finance", "qa"}


def test_member_then_name_repair_does_not_erase_the_unresolved_name(setup):
    service, context, groups = setup
    seed(service, context)
    reject_name(service, context, ",拉上杜妍")
    invited, _ = submit(service, context, "拉上杜妍", "member-fixed-first")
    assert invited.pending_requirements[0]["namePending"]
    assert invited.pending_requirements[0]["references"] == []
    blocked, _ = submit(service, context, "确认建群", "name-still-pending")
    assert blocked.status == "needs_input" and not groups
    renamed, _ = submit(service, context, "群名改为发布评审室", "name-fixed-last")
    assert not renamed.pending_requirements and renamed.status == "ready"


def test_unknown_compound_remainder_is_opaque_until_explicitly_withdrawn(setup):
    service, context, groups = setup
    seed(service, context)
    rejected = reject_name(service, context, "，拉上杜妍，顺便把保密级别设为高")
    assert rejected.pending_requirements[0]["opaque"]
    assert rejected.pending_requirements[0]["references"] == ["杜妍"]
    submit(service, context, "群名改为发布评审室", "known-name-fixed")
    partially_fixed, _ = submit(service, context, "拉上杜妍", "known-member-fixed")
    assert partially_fixed.pending_requirements[0]["opaque"]
    assert "保密级别" in partially_fixed.pending_requirements[0]["text"]
    blocked, _ = submit(service, context, "确认建群", "opaque-not-waived")
    assert blocked.status == "needs_input" and not groups
    withdrawn, _ = submit(service, context, "撤回刚才的修改要求", "withdraw-opaque")
    assert not withdrawn.pending_requirements and withdrawn.status == "ready"
    assert not groups


def test_unrelated_member_edit_does_not_release_a_different_outstanding_person(setup):
    service, context, _ = setup
    seed(service, context)
    reject_name(service, context, "\n拉上杜妍")
    submit(service, context, "群名改为发布评审室", "name-fixed")
    unrelated, _ = submit(service, context, "拉上韩舟", "other-member")
    assert unrelated.pending_requirements[0]["references"] == ["杜妍"]
    assert unrelated.status == "needs_input"


def test_operations_inside_an_invalid_quoted_name_are_not_pending_member_actions(setup):
    service, context, _ = setup
    seed(service, context)
    literal_name = "移除韩舟加入两个Agent" * 5
    rejected, _ = submit(service, context, f"群名叫「{literal_name}」", "invalid-quoted-name")
    pending = rejected.pending_requirements[0]
    assert pending["namePending"]
    assert pending["references"] == [] and not pending["opaque"]
    repaired, _ = submit(service, context, "群名改为发布评审室", "quoted-name-fixed")
    assert not repaired.pending_requirements
    assert repaired.agent_policy == "not_requested"
    assert {p.directory_id for p in repaired.participants} == {"owner", "supply", "finance"}


@pytest.mark.parametrize("prefix", ["他说", "如果", "不要把"])
def test_nonassertive_rejected_name_does_not_create_a_pending_instruction(setup, prefix):
    _, context, _ = setup
    current = replace(context, text=prefix + "群名改为" + TOO_LONG_NAME)
    edit = ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "name"})
    assert pending_requirement(current, edit) is None


def test_rejected_name_receipt_replay_does_not_duplicate_the_pending_requirement(setup):
    service, context, _ = setup
    seed(service, context)
    original = reject_name(service, context, "，拉上杜妍")
    replay = reject_name(service, context, "，拉上杜妍")
    assert replay.model_dump() == original.model_dump()
    assert len(replay.pending_requirements) == 1


def test_agent_quantity_remainder_cannot_be_relabelled_as_a_human_reference(setup):
    service, context, _ = setup
    seed(service, context)
    rejected = reject_name(service, context, "，加入两个Agent")
    requirement = rejected.pending_requirements[0]
    assert requirement["references"] == [] and requirement["opaque"]
    renamed, _ = submit(service, context, "群名改为发布评审室", "name-repaired")
    assert renamed.pending_requirements[0]["opaque"]
    assert renamed.agent_policy == "not_requested"


def test_resolving_the_name_does_not_erase_another_existing_pending_requirement(setup):
    service, context, _ = setup
    seed(service, context)
    outstanding = replace(context, text="拉上林工", message_id="older-member-failure")
    prior = service.apply(outstanding, ParticipantEdit(action="clarify",
                          semantic_metrics={"rejectionCode": "identity"}))
    assert prior.pending_requirements[0]["references"] == ["林工"]
    rejected = reject_name(service, context)
    assert len(rejected.pending_requirements) == 2
    withdrawal = replace(context, text="撤回刚才的修改要求", message_id="ambiguous-withdrawal")
    edit, complete = service.parse(withdrawal, service.repository.load(withdrawal))
    assert complete and edit.action == "clarify" and not edit.discard_pending_requirement
    assert len(service.repository.load(withdrawal).pending_requirements) == 2
    repaired, _ = submit(service, context, "群名改为发布评审室", "name-fixed-only")
    assert repaired.pending_requirements == prior.pending_requirements
    assert repaired.status == "needs_input"


def test_reissued_unknown_member_remains_unresolved_after_its_pending_object_is_answered(setup):
    service, context, groups = setup
    seed(service, context)
    rejected = reject_name(service, context, "，拉上林工")
    assert rejected.pending_requirements[0]["references"] == ["林工"]
    submit(service, context, "群名改为发布评审室", "valid-name")
    answered, _ = submit(service, context, "拉上林工", "explicit-unknown-member")
    assert not answered.pending_requirements
    assert answered.unresolved[0]["reference"] == "林工"
    assert answered.status == "needs_input"
    blocked, _ = submit(service, context, "确认建群", "unknown-member-confirm")
    assert blocked.status == "needs_input" and not groups
