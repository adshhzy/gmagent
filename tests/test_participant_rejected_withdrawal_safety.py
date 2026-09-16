"""Frozen offline sink failures: rejected preservation + withdrawal is atomic.

The injected keep is intentionally wrong for preservation. Never ask the host
to turn it into preserve or execute its valid remove sibling. Keep this error,
retain the unresolved source, and exercise the actual registrar boundary.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from test_participant_rejected_membership_safety import (
    apply_proposal, confirm, human_ids, op, scenario,
)


def seed_existing_roster(scenario):
    draft, edit, _ = apply_proposal(scenario, "把何嘉和韩舟拉上", [op(
        "members", "把何嘉和韩舟拉上", target="human", mode="add", value=["何嘉", "韩舟"])], "seed-finance-supply")
    assert edit.action == "edit" and human_ids(draft) == {"owner", "cha", "finance", "supply"}
    return draft


def reject_compound(scenario, removal):
    seed_existing_roster(scenario)
    text = "查勇保留，" + removal
    proposal = [op("members", "查勇保留", target="human", mode="keep", value=["查勇"]),
                op("members", removal, target="human", mode="remove", value=["韩舟"])]
    result, edit, context = apply_proposal(scenario, text, proposal, "rejected-compound-withdrawal")
    assert edit.action == "clarify" and edit.semantic_operations == []
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == proposal and audit["effectiveOperations"] == []
    assert human_ids(result) == {"owner", "cha", "finance", "supply"}
    return result, context


@pytest.mark.parametrize("removal", ["韩舟这次先不带了", "韩舟不带了", "韩舟不用带了", "韩舟先不带了"])
def test_rejected_keep_and_remove_never_registers_the_stale_roster(scenario, removal):
    service, _, registrations = scenario
    rejected, context = reject_compound(scenario, removal)
    # Exercise the sink even if retention is broken, so an early assertion
    # cannot mask the exact missing-blocker -> wrong creation vulnerability.
    final = confirm(scenario, "confirm-after-failed-withdrawal")
    assert registrations == [], "The actual registrar must not receive the still-present withdrawn person."
    assert final.status != "created" and not final.external_group_id
    assert rejected.pending_requirements and service.repository.load(context).pending_requirements
    assert rejected.pending_requirements[0]["opaque"] is True
    assert "查勇保留" in rejected.pending_requirements[0]["text"]
    assert removal in rejected.pending_requirements[0]["text"]


def test_correct_remove_cannot_silently_clear_unrepresented_preservation_sibling(scenario):
    service, _, registrations = scenario
    rejected, context = reject_compound(scenario, "韩舟这次先不带了")
    assert rejected.pending_requirements and rejected.pending_requirements[0]["opaque"]
    reminder = deepcopy(rejected.pending_requirements)
    repaired, edit, _ = apply_proposal(scenario, "移除韩舟", [op(
        "members", "移除韩舟", target="human", mode="remove", value=["韩舟"])], "explicit-correct-remove")
    assert edit.action == "edit" and human_ids(repaired) == {"owner", "cha", "finance"}
    assert repaired.pending_requirements == reminder
    assert service.repository.load(context) == repaired and not registrations
    assert confirm(scenario, "confirm-still-opaque").status == "needs_input"
    assert registrations == []


def test_explicit_opaque_withdrawal_does_not_replay_prior_remove(scenario):
    service, context, registrations = scenario
    rejected, _ = reject_compound(scenario, "韩舟这次先不带了")
    assert rejected.pending_requirements
    identifier = rejected.pending_requirements[0]["id"]
    current = replace(context, text="撤回待办 " + identifier, message_id="withdraw-compound")
    prior = service.repository.load(current)
    edit, complete = service.parse(current, prior)
    assert complete and edit.withdraw_requirement_ids == [identifier]
    withdrawn = service.apply(current, edit, draft_id=prior.id, expected_revision=prior.revision)
    assert not withdrawn.pending_requirements
    assert human_ids(withdrawn) == {"owner", "cha", "finance", "supply"}
    assert not registrations
    assert confirm(scenario, "confirm-after-explicit-withdrawal").status == "created"
    assert len(registrations) == 1
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "cha", "finance", "supply"}


@pytest.mark.parametrize("removal", ["韩舟这次先不带了", "韩舟不带了", "韩舟不用带了", "韩舟先不带了"])
def test_single_rejected_withdrawal_can_be_fixed_by_a_new_valid_remove(scenario, removal):
    _, _, registrations = scenario
    original = seed_existing_roster(scenario)
    rejected, edit, _ = apply_proposal(scenario, removal, [op(
        "set", removal, target="members", mode="remove", value=["韩舟"])], "wrong-shape-remove")
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert rejected.pending_requirements and rejected.pending_requirements[0]["references"] == ["韩舟"]
    assert human_ids(rejected) == human_ids(original)
    assert confirm(scenario, "blocked-single-remove").status == "needs_input" and not registrations
    repaired, edit, _ = apply_proposal(scenario, "移除韩舟", [op(
        "members", "移除韩舟", target="human", mode="remove", value=["韩舟"])], "valid-remove-retry")
    assert edit.action == "edit" and not repaired.pending_requirements
    assert human_ids(repaired) == {"owner", "cha", "finance"}
    assert not registrations
    assert confirm(scenario, "confirm-fixed-withdrawal").status == "created"
    assert len(registrations) == 1
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "cha", "finance"}


@pytest.mark.parametrize("text", [
    "韩舟这次先不带了吗？", "韩舟不用带了吗？", "是不是韩舟这次先不带了？",
    "他说韩舟这次先不带了", "如果韩舟这次先不带了", "群名叫韩舟这次先不带了",
    "群名改为韩舟先不带了", "群名叫「韩舟先不带了」",
    "用途是韩舟这次先不带了", "目的：韩舟不用带了",
])
def test_withdrawal_question_report_condition_or_title_is_not_an_outstanding_edit(scenario, text):
    service, context, registrations = scenario
    seed_existing_roster(scenario)
    before = service.repository.load(context).model_dump()
    result, edit, _ = apply_proposal(scenario, text, [op(
        "set", text, target="members", mode="remove", value=["韩舟"])], "wrong-nonassertive-remove")
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert not result.pending_requirements
    assert service.repository.load(context).model_dump() == before
    assert not registrations
