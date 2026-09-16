"""Independent source-boundary checks for non-executable member reminders.

These checks do not ask the backend to repair an invalid model proposal. They
exercise only whether a rejected, explicit request is retained as a blocker;
literal group names, factual questions and quoted/conditional speech are inert.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from gmagent.group_formation.participant_pending import (
    _literal_member_objects,
    pending_requirement,
    resolve_requirements,
)


def _rejected(text, rejection="evidence"):
    context = SimpleNamespace(text=text, message_id="pending-source-boundary")
    metrics = {"rejectionCode": rejection, "decisionAudit": {
        "proposedOperations": [{"op": "set", "target": "members", "mode": "add",
                                "value": ["石磊"], "evidence": text}],
        "effectiveOperations": [], "outcome": "rejected",
    }}
    edit = SimpleNamespace(action="clarify", semantic_metrics=metrics)
    before = deepcopy(metrics)
    requirement = pending_requirement(context, edit)
    assert metrics == before, "Retaining source text must not rewrite the rejected proposal."
    assert metrics["decisionAudit"]["effectiveOperations"] == []
    return requirement


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text", [
    "把石磊带上",
    "把石磊也带上吧",
    "请把石磊带上",
    "能把石磊带上吗？",
    "能不能把石磊带上？",
    "请把石磊带上好吗？",
    "把石磊和林工带上",
    "把石磊排除",
    "删除石磊",
])
def test_complete_literal_request_survives_rejected_model(text, rejection):
    requirement = _rejected(text, rejection)
    assert requirement is not None
    assert requirement["reason"] == "identity"
    expected = ["石磊", "林工"] if "林工" in text else ["石磊"]
    assert requirement["references"] == expected


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text", [
    "把石磊带上了吗？",
    "把石磊带上了么？",
    "把石磊带上了没？",
    "把石磊带上了没有？",
    "把石磊带上了吧？",
    "带上石磊了吗？",
    "把石磊带上对吧？",
    "是不是把石磊带上了？",
    "有没有把石磊带上？",
    "别把石磊带上",
    "不要把石磊带上",
    "群名叫把石磊带上",
    "群名叫「把石磊带上」",
    "用途是把石磊带上",
    "同事说把石磊带上",
    "有人说“把石磊带上”",
    "如果把石磊带上，会怎么样？",
    "等批准后再把石磊带上",
    "把石磊带上，我只是说说",
    "把石磊带上，只是说说而已",
    "我昨天说，带上石磊",
    "我之前说过：把石磊带上",
])
def test_inert_source_cannot_gain_a_new_member_blocker(text, rejection):
    assert _rejected(text, rejection) is None


@pytest.mark.parametrize("text", [
    "把石磊带上了吗",
    "把石磊带上了么",
    "把石磊带上了没",
    "把石磊带上了没有",
    "把石磊带上了吧",
    "带上石磊了吗",
    "把石磊带上对吧",
])
def test_literal_object_proof_does_not_strip_factual_modality(text):
    assert _literal_member_objects(text) is None


class _EmptyResolver:
    def resolve(self, reference, context):
        return []


@pytest.mark.parametrize("text", [
    "把石磊带上，顺便取消审批",
    "把石磊带上，通知方式用短信",
])
def test_opaque_compound_tail_cannot_be_cleared_by_answering_only_person(text):
    # ask=identity does not authorize narrowing the original failed batch to
    # its first literal person. Unsupported settings are not executed either.
    requirement = _rejected(text, "identity")
    assert requirement is not None
    assert text.split("，", 1)[1] in requirement["text"]
    context = SimpleNamespace(text="把石磊加上", message_id="answer-person-only")
    edit = SimpleNamespace(add_references=["石磊"], remove_references=[],
                           discard_pending_requirement=False)
    remaining = resolve_requirements([requirement], context, edit, _EmptyResolver())
    assert remaining, "Resolving a person is not permission to discard unknown sibling requests."


def test_explicit_person_withdrawal_still_resolves_only_named_pending_person():
    requirement = _rejected("把石磊和林工带上")
    context = SimpleNamespace(text="石磊先不拉了", message_id="withdraw-person-only")
    edit = SimpleNamespace(add_references=[], remove_references=["石磊"],
                           discard_pending_requirement=False)
    remaining = resolve_requirements([requirement], context, edit, _EmptyResolver())
    assert len(remaining) == 1
    assert remaining[0]["references"] == ["林工"]


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text", [
    "排除所有Agent",
    "删除全部Agent",
    "带上所有Agent",
    "带上石磊和所有Agent",
])
def test_agent_collective_reference_is_opaque_not_a_person(text, rejection):
    requirement = _rejected(text, rejection)
    assert requirement is not None
    assert requirement.get("opaque") is True
    assert not requirement.get("references")
    assert requirement["text"] == text


@pytest.mark.parametrize("text", [
    "把石磊带上，我不是只是说说",
    "把石磊带上，今天不讨论我昨天说的话",
    "把石磊带上，我只是说说天气而不是这条加人要求",
])
def test_nonassertion_words_in_distinct_or_negated_clause_do_not_erase_member_request(text):
    requirement = _rejected(text)
    assert requirement is not None
    assert requirement.get("opaque") is True
    assert "石磊" in requirement["text"]


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text", [
    "韩舟不带了",
    "韩舟这次先不带",
    "韩舟先不带了",
    "韩舟这次不用带",
    "韩舟先不用带了",
    "韩舟和何嘉这次先不带",
])
def test_explicit_postposed_omission_is_retained_after_rejection(text, rejection):
    requirement = _rejected(text, rejection)
    assert requirement is not None
    assert requirement["reason"] == "identity"
    expected = ["韩舟", "何嘉"] if "何嘉" in text else ["韩舟"]
    assert requirement["references"] == expected


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text", [
    "韩舟不带了吗？",
    "韩舟不用带了吗？",
    "韩舟不带吗？",
    "韩舟不用带吗？",
    "韩舟不带了对吧？",
    "韩舟是不是不带了？",
    "韩舟不要不带",
    "韩舟别不带",
    "韩舟不能不带",
    "韩舟不用不带",
])
def test_postposed_omission_question_or_double_negation_is_not_removal_request(text, rejection):
    assert _rejected(text, rejection) is None


@pytest.mark.parametrize("text", [
    "请把用途改为韩舟不带了",
    "请把目的改成韩舟不带了",
    "群的用途改成韩舟不带了",
])
def test_postposed_omission_inside_purpose_assignment_cannot_become_a_person(text):
    assert _literal_member_objects(text) is None
    for rejection in ("proposal", "evidence", "identity"):
        requirement = _rejected(text, rejection)
        # Preserve the old handling of an identity question about another
        # field; the new source guard must not invent a literal person name.
        assert requirement is None or not requirement.get("references")


@pytest.mark.parametrize("rejection", ["proposal", "evidence", "identity"])
@pytest.mark.parametrize("text,reference", [
    ("把负责用途解释的石磊带上", "负责用途解释的石磊"),
    ("把“用途是石磊”带上", "用途是石磊"),
    ("把「用途是石磊」带上", "用途是石磊"),
])
def test_purpose_words_in_complete_person_reference_are_not_field_assignments(text, reference, rejection):
    assert _literal_member_objects(text) == [reference]
    requirement = _rejected(text, rejection)
    assert requirement is not None
    assert requirement["references"] == [reference]
