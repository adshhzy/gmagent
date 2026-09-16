"""GF-31: pending bookkeeping never reinterprets natural-language failures.

These synthetic checks test deterministic storage/binding, not LLM accuracy.
Old source-extraction expectations intentionally remain in the historic tests.
"""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from gmagent.group_formation.participant_pending import pending_requirement, resolve_requirements
from gmagent.group_formation.participant_quantity_requirements import legacy_fields
from gmagent.group_formation.participant_recovery import pending_items, withdraw_items
from gmagent.group_formation.participants import ParticipantDraft, ParticipantEdit
from test_group_formation_participants import setup


@pytest.mark.parametrize("text", [
    "剔除岑悦", "不要剔除岑悦", "能不能剔除岑悦", "剔除岑悦了吗？",
    "群名叫剔除岑悦", "用途是剔除岑悦", "再增加两个Agent", "这句完全无法理解",
])
@pytest.mark.parametrize("code", ["identity", "count", "count_base", "name", "evidence", "protocol", "proposal"])
def test_failed_source_is_opaque_without_semantic_reclassification(text, code):
    context = SimpleNamespace(text=text, message_id="synthetic-failure")
    edit = ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": code})
    before = deepcopy(edit.model_dump())
    pending = pending_requirement(context, edit)
    assert pending == {"text": text, "originalText": text, "reason": "unresolved",
                       "messageId": context.message_id, "opaque": True,
                       "sourceFailureCode": code, "sourceTruncated": False}
    assert edit.model_dump() == before
    assert not {"references", "quantityTargets", "repair", "namePending"} & pending.keys()


def rejected_count(text, operation, *, state_conflict=True):
    context = SimpleNamespace(text=text, message_id="synthetic-validated")
    edit = ParticipantEdit(action="clarify", semantic_metrics={
        "rejectionCode": "count", "stateConflict": state_conflict,
        "decisionAudit": {"outcome": "rejected", "proposedRoute": "related", "proposedAsk": None,
                          "proposedOperations": [operation], "effectiveOperations": []}})
    return context, edit


@pytest.mark.parametrize("text", ["这个数字先这样吧", "Please retain this setting", "不要删除任何人"])
def test_validated_quantity_scope_comes_only_from_original_operation(text):
    # Deliberate source/proposal disagreement: pending storage is not another
    # semantic judge. Correct interpretation must be measured on the model.
    operation = {"op": "count", "target": "agent", "mode": "max", "value": 2, "evidence": text}
    context, edit = rejected_count(text, operation)
    before = deepcopy(edit.model_dump())
    pending = pending_requirement(context, edit)
    assert pending["quantityRequirements"] == [
        {"field": "max_agents", "relation": "max", "value": 2, "evidence": text}]
    assert edit.model_dump() == before
    # Current sentence wording does not change which accepted field is applied.
    changed_context = SimpleNamespace(text="完全不包含人数关键词", message_id="next")
    assert resolve_requirements([pending], changed_context,
        ParticipantEdit(action="edit", target_agents=2), None) == [pending]
    assert resolve_requirements([pending], changed_context,
        ParticipantEdit(action="edit", max_agents=2), None) == []


def test_schema_failure_never_projects_even_plausible_model_operation():
    operation = {"op": "count", "target": "agent", "mode": "max", "value": 2, "evidence": "上限两个"}
    context, edit = rejected_count("上限两个", operation, state_conflict=False)
    pending = pending_requirement(context, edit)
    assert pending["opaque"] is True and "quantityRequirements" not in pending


def test_mixed_validated_rejection_cannot_keep_only_count_prefix():
    text = "两个Agent，拉上岑悦"
    context, edit = rejected_count(text, {
        "op": "count", "target": "agent", "mode": "exact", "value": 2, "evidence": "两个Agent"})
    edit.semantic_metrics["decisionAudit"]["proposedOperations"].append({
        "op": "members", "target": "human", "mode": "add", "value": ["p1"], "evidence": "拉上岑悦"})
    pending = pending_requirement(context, edit)
    assert pending["opaque"] and pending["text"] == text
    assert "references" not in pending and "quantityRequirements" not in pending


@pytest.mark.parametrize("record", [
    {"text": "Agent上限减少到2个", "reason": "count", "quantityTargets": ["agent"]},
    {"text": "加入两个Agent", "reason": "count_base", "quantityTargets": ["agent"]},
    {"text": "拉上岑悦", "reason": "identity", "references": ["岑悦"]},
    {"text": "岑悦不拉了", "reason": "identity"},
])
def test_legacy_text_cannot_be_reparsed_or_released_by_incidental_edits(record):
    before = deepcopy(record)
    context = SimpleNamespace(text="岑悦就是p1", message_id="new")
    edit = ParticipantEdit(action="edit", max_agents=2, target_agents=2, add_references=["岑悦"])
    assert resolve_requirements([record], context, edit, None) == [record]
    assert legacy_fields(record["text"]) == set()
    assert record == before


def test_structured_identity_binding_resolves_only_its_explicit_reference():
    pending = {"reason": "identity", "references": ["岑悦", "苏航"], "text": "old source"}
    edit = ParticipantEdit(action="edit", add_references=["human-1"], semantic_metrics={
        "identityQuestionBindings": [{"reference": "岑悦", "candidateId": "human-1"}]})
    remaining = resolve_requirements([pending], SimpleNamespace(text="arbitrary"), edit, None)
    assert remaining[0]["references"] == ["苏航"]
    assert pending["references"] == ["岑悦", "苏航"]


def test_opaque_pending_requires_exact_scoped_withdrawal():
    draft = ParticipantDraft(id="test-draft", tenant_id="tenant", platform="im",
        origin_group_key="synthetic-group", requester_id="owner", purpose="合成测试", pending_requirements=[
            {"reason": "unresolved", "text": "unknown A", "opaque": True, "messageId": "a"},
            {"reason": "unresolved", "text": "unknown B", "opaque": True, "messageId": "b"}])
    items = pending_items(draft)
    assert withdraw_items(draft, [items[0]["id"]]) == draft.pending_requirements[1:]
    other = draft.model_copy(update={"id": "other-draft"})
    with pytest.raises(ValueError, match="pending_requirement_not_found"):
        withdraw_items(other, [items[0]["id"]])


def test_failed_source_persists_without_changing_members_and_blocks_confirmation(setup):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成测试", add_references=["韩舟"]))
    failed_context = replace(context, text="不要剔除韩舟", message_id="opaque-failure")
    failed = ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"})
    saved = service.apply(failed_context, failed, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.references == prior.references
    assert saved.pending_requirements[0]["reason"] == "unresolved"
    assert "references" not in saved.pending_requirements[0]
    assert service.repository.load(context).pending_requirements == saved.pending_requirements
    # No later ordinary edit guesses what the failed source had meant.
    renamed = service.apply(replace(context, text="改名", message_id="rename-after-failure"),
        ParticipantEdit(action="edit", display_name="测试组"), expected_revision=saved.revision, draft_id=saved.id)
    assert renamed.pending_requirements == saved.pending_requirements
    blocked = service.apply(replace(context, text="确认建群", message_id="confirm-after-failure"),
        ParticipantEdit(action="confirm"), expected_revision=renamed.revision, draft_id=renamed.id)
    assert blocked.status != "created" and not registrations
