"""Retained bad proposals against genuine preceding SQLite identity state.

The earlier add/clarification is applied through the real service, then loaded
from its repository. No expected answer is used to reset a later turn's draft.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_operations import (
    build_operation_context, compile_operations, parse_operation_result,
)
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_name_contracts import seed


EXTRA = (
    {"id": "ji-design", "displayName": "季晨-设计", "actorType": "human"},
    {"id": "ji-qa", "displayName": "季晨-测试", "actorType": "human"},
    {"id": "ye-sales", "displayName": "叶衡-销售", "actorType": "human"},
    {"id": "ye-rd", "displayName": "叶衡-研发", "actorType": "human"},
)


@pytest.mark.parametrize("state_kind", ["unresolved_reference", "pending_requirement"])
@pytest.mark.parametrize("shape", ["replace", "ambiguous"])
@pytest.mark.parametrize("text", ["季晨要测试的，名单里那个季晨-测试", "我要的是季晨-测试"])
def test_old_identity_proposal_is_not_repaired_after_actual_pending_turn(setup, state_kind, shape, text):
    service, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA))
    initial = seed(service, context)
    request = replace(context, text="请把季晨和叶衡都加上", message_id="actual-identity-request")
    first_edit = (ParticipantEdit(action="edit", add_references=["季晨", "叶衡"])
                  if state_kind == "unresolved_reference" else
                  ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "identity"}))
    first = service.apply(request, first_edit, draft_id=initial.id, expected_revision=initial.revision)
    prior = service.repository.load(request, first.id)
    assert prior.model_dump() == first.model_dump()
    assert prior.status == "needs_input" and not groups
    assert {p.directory_id for p in prior.participants} == {p.directory_id for p in initial.participants}
    if state_kind == "unresolved_reference":
        assert {item["reference"] for item in prior.unresolved} == {"季晨", "叶衡"}
    else:
        assert set(prior.pending_requirements[0]["references"]) == {"季晨", "叶衡"}

    current = replace(context, text=text, message_id="bad-identity-answer")
    # Prove this is the live pending-question path, not an unrelated seed draft.
    payload = build_operation_context(current, [prior], service.resolver)
    questions = payload["drafts"][0]["identityQuestions"]
    assert questions and any(
        {choice["name"] for choice in question["choices"]} >= {"季晨-设计", "季晨-测试"}
        for question in questions)
    raw = ({"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "members", "target": "human", "mode": "replace", "value": ["季晨", "季晨-测试"],
         "evidence": text}]} if shape == "replace" else
        {"route": "ambiguous", "draft": 1, "ops": [], "ask": "identity"})
    parsed = parse_operation_result(json.dumps(raw, ensure_ascii=False))
    proposal_before = deepcopy(parsed.model_dump())
    state_before = prior.model_dump()
    edit, mode = compile_operations(parsed, current, [prior], service.resolver)
    assert parsed.model_dump() == proposal_before and prior.model_dump() == state_before
    assert edit.action == "clarify"
    assert not edit.add_references and not edit.remove_references and not edit.confirm_after_edit
    assert not edit.semantic_operations
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedRoute"] == parsed.route
    assert audit["proposedOperations"] == proposal_before["ops"]
    assert audit["effectiveOperations"] == []

    applied = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    saved = service.repository.load(current, prior.id)
    # A rejected-answer notice is a response projection, not a persisted edit.
    assert applied.id == saved.id and applied.participants == saved.participants
    assert saved.model_dump() == prior.model_dump()
    assert saved.references == prior.references and saved.participants == prior.participants
    assert saved.unresolved == prior.unresolved
    assert saved.pending_requirements[:len(prior.pending_requirements)] == prior.pending_requirements
    assert saved.display_name == prior.display_name and saved.purpose == prior.purpose
    assert "ji-qa" not in {p.directory_id for p in saved.participants}
    assert not groups and saved.status == "needs_input"

    confirmed = service.apply(replace(context, text="确认建群", message_id="blocked-after-bad-answer"),
        ParticipantEdit(action="confirm"), draft_id=saved.id, expected_revision=saved.revision)
    persisted = service.repository.load(context, confirmed.id)
    assert confirmed.status == "needs_input" and confirmed.participants == persisted.participants
    assert persisted.status == "needs_input" and not groups
    assert persisted.references == prior.references and persisted.participants == prior.participants
