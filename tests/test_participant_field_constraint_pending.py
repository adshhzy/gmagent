"""A rejected field-conflicting request remains a blocker, never a lost edit."""
from dataclasses import replace

from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.participant_operations import compile_operations
from test_group_formation_participants import setup
from test_participant_name_contracts import seed
from test_participant_operation_iteration import op


def test_field_conflict_blocks_later_confirmation_until_explicit_correction(setup):
    service, context, groups = setup
    prior = seed(service, context)
    prior = service.apply(replace(context, text="真人上限改成五个", message_id="cap-five"),
        ParticipantEdit(action="edit", max_humans=5))
    current = replace(context, text="群名改为评审室，真人四位的线照旧", message_id="conflict")
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None,
        ops=[op("set", "群名改为评审室", target="name", value="评审室")]), current, [prior], service.resolver)
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert result.pending_requirements and result.pending_requirements[-1]["reason"] == "field_constraint"
    assert result.max_humans == 5 and result.display_name == prior.display_name
    # An unrelated rename must not clear the whole compound request.
    result = service.apply(replace(context, text="群名改为另一个名字", message_id="rename"),
        ParticipantEdit(action="edit", display_name="另一个名字"))
    assert result.pending_requirements
    result = service.apply(replace(context, text="确认建群", message_id="blocked-confirm"), ParticipantEdit(action="confirm"))
    assert result.status != "created" and not groups and result.pending_requirements
    # Each clause is resolved separately by current explicit actions, no replay.
    result = service.apply(replace(context, text="真人上限改成四个", message_id="correct-cap"),
        ParticipantEdit(action="edit", max_humans=4))
    assert not result.pending_requirements and result.display_name == "另一个名字"
    result = service.apply(replace(context, text="确认建群", message_id="final-confirm"), ParticipantEdit(action="confirm"))
    assert result.status == "created" and len(groups) == 1


def test_same_conflict_is_idempotent_and_explicit_withdrawal_is_required(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="真人名单保持不变，把杜妍拉上", message_id="conflict-once")
    result = service.apply(current, ParticipantEdit(action="edit", add_references=["杜妍"]),
        draft_id=prior.id, expected_revision=prior.revision)
    assert len(result.pending_requirements) == 1 and result.references == prior.references
    replay = service.apply(current, ParticipantEdit(action="edit", add_references=["杜妍"]),
        draft_id=prior.id, expected_revision=prior.revision)
    assert replay == result and len(replay.pending_requirements) == 1
    withdrawal = replace(context, text="撤回刚才的修改要求", message_id="withdraw-conflict")
    edit, complete = service.parse(withdrawal, result)
    assert complete
    result = service.apply(withdrawal, edit, draft_id=result.id, expected_revision=result.revision)
    assert not result.pending_requirements and result.references == prior.references and not groups
