"""Synthetic regressions for member vocabulary and operation protocol boundaries.

Incorrect proposals remain rejected. Correct proposals consume actual previous
SQLite state; no model, real directory, or production registrar is contacted.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations, parse_operation_result
from gmagent.group_formation.participant_pending import pending_requirement
from test_participant_rejected_membership_safety import (
    apply_proposal, confirm, human_ids, op, scenario,
)


@pytest.mark.parametrize("verb", ["剔除", "移除", "删除", "排除", "踢出", "去除"])
@pytest.mark.parametrize("reverse", [False, True])
def test_valid_remove_and_add_is_atomic_and_preserves_model_proposal(scenario, verb, reverse):
    service, context, registrations = scenario
    text = f"{verb}查勇，拉上石磊"
    operations = [op("members", text, target="human", mode="remove", value=["查勇-算法"]),
                  op("members", text, target="human", mode="add", value=["石磊-研发"])]
    if reverse:
        operations.reverse()
    original = deepcopy(operations)
    result, edit, _ = apply_proposal(scenario, text, operations, "valid-compound")
    assert edit.action == "edit" and human_ids(result) == {"owner", "shilei"}
    assert not result.pending_requirements and not registrations
    assert operations == original
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == original
    assert service.repository.load(context) == result
    assert confirm(scenario).status == "created"
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "shilei"}


@pytest.mark.parametrize("text", ["剔除查勇", "把查勇剔除", "请剔除查勇", "麻烦把查勇剔除吧",
                                  "能不能剔除查勇", "可不可以把查勇剔除", "将查勇剔除"])
def test_failed_remove_is_retained_then_new_valid_remove_resolves_only_that_member(scenario, text):
    service, context, registrations = scenario
    # A wrong field combination, never a request for the backend to repair it.
    rejected, edit, _ = apply_proposal(scenario, text,
        [op("set", text, target="members", mode="remove", value=["查勇"])], "bad-remove")
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert rejected.pending_requirements[0]["references"] == ["查勇"]
    assert human_ids(rejected) == {"owner", "cha"}
    assert confirm(scenario, "blocked").status == "needs_input" and not registrations
    repaired, allowed, _ = apply_proposal(scenario, text,
        [op("members", text, target="human", mode="remove", value=["查勇"])], "fixed-remove")
    assert allowed.action == "edit" and human_ids(repaired) == {"owner"}
    assert not repaired.pending_requirements and service.repository.load(context) == repaired


@pytest.mark.parametrize("text", ["能不能从名单中剔除查勇？", "请从当前成员名单里剔除查勇"])
def test_polite_location_phrase_still_authorizes_valid_model_removal(scenario, text):
    result, edit, _ = apply_proposal(scenario, text, [op(
        "members", text, target="human", mode="remove", value=["查勇"])], "polite-location")
    assert edit.action == "edit" and human_ids(result) == {"owner"}
    assert not result.pending_requirements


def test_rejected_compound_can_be_completed_across_real_followup_states(scenario):
    service, context, registrations = scenario
    text = "剔除查勇，拉上石磊"
    rejected, edit, _ = apply_proposal(scenario, text, [
        op("set", "剔除查勇", target="members", mode="remove", value=["查勇"]),
        op("members", "拉上石磊", target="human", mode="add", value=["石磊"])], "bad-compound")
    assert edit.action == "clarify" and human_ids(rejected) == {"owner", "cha"}
    assert rejected.pending_requirements[0]["references"] == ["查勇", "石磊"]
    added, _, _ = apply_proposal(scenario, "拉上石磊", [op(
        "members", "拉上石磊", target="human", mode="add", value=["石磊"])], "add-only")
    assert added.pending_requirements[0]["references"] == ["查勇"]
    assert human_ids(added) == {"owner", "cha", "shilei"}
    assert confirm(scenario, "still-blocked").status == "needs_input" and not registrations
    removed, _, _ = apply_proposal(scenario, "剔除查勇", [op(
        "members", "剔除查勇", target="human", mode="remove", value=["查勇"])], "remove-only")
    assert not removed.pending_requirements and human_ids(removed) == {"owner", "shilei"}
    assert service.repository.load(context) == removed
    assert confirm(scenario, "complete").status == "created"
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "shilei"}


@pytest.mark.parametrize("text", [
    "不要剔除查勇", "请不要把查勇剔除", "不能剔除查勇", "不必剔除查勇", "别把查勇剔除",
    "不要从名单中剔除查勇", "不要从当前成员名单里剔除查勇", "别从这个方案内剔除查勇",
    "他说剔除查勇", "如果剔除查勇", "剔除查勇了吗？", "是不是已经剔除查勇",
    "群名叫剔除查勇", "群名叫「剔除查勇」", "用途是剔除查勇", "请把用途改为剔除查勇",
    "请把目的设为剔除查勇", "我只是说说剔除查勇", "剔除查勇只是举例",
])
@pytest.mark.parametrize("kind,target", [("members", "human"), ("set", "members")])
def test_non_authorizing_source_neither_removes_nor_creates_pending(scenario, text, kind, target):
    service, context, registrations = scenario
    before = service.repository.load(context).model_dump()
    result, edit, _ = apply_proposal(scenario, text, [op(
        kind, text, target=target, mode="remove", value=["查勇"])], "non-command")
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert human_ids(result) == {"owner", "cha"}
    assert not result.pending_requirements and not registrations
    assert service.repository.load(context).model_dump() == before


@pytest.mark.parametrize("operations", [
    [op("set", "剔除查勇", target="members", mode="remove", value=["查勇"])],
    [op("members", "剔除查勇", target="agent", mode="remove", value=["查勇"])],
    [op("count", "剔除查勇", target="name", mode="exact", value=2)],
    [op("recommend", "剔除查勇", target="agent", mode="remove")],
])
def test_invalid_operation_combination_reports_protocol_not_missing_evidence(scenario, operations):
    service, context, _ = scenario
    context = replace(context, text="剔除查勇")
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    parsed = parse_operation_result(json.dumps(proposal, ensure_ascii=False))
    # Structural validity is intentionally distinct from cross-field validity.
    assert parsed._raw_schema_valid
    edit, _ = compile_operations(parsed, context, [service.repository.load(context)], service.resolver)
    assert edit.action == "clarify" and not edit.semantic_operations
    assert edit.semantic_metrics["rejectionCode"] == "protocol"
    assert edit.semantic_metrics["protocolValid"] is False
    assert edit.semantic_metrics["protocolErrors"][0]["operationIndex"] == 0
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert "协议" in edit.clarification_reason


@pytest.mark.parametrize("reason", ["protocol", "evidence"])
def test_failure_diagnostic_does_not_control_member_retention(scenario, reason):
    from gmagent.group_formation.participants import ParticipantEdit
    _, context, _ = scenario
    context = replace(context, text="剔除查勇")
    edit = ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": reason})
    assert pending_requirement(context, edit)["references"] == ["查勇"]
