"""Independent provenance checks for opt-in, non-executing quantity reminders.

These tests neither change a gold file nor import the production pending parser.
Unsupported wording remains unverified; it is not accepted because production
has labelled it structured, and old read-only scoring is never relaxed.
"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from scripts.evaluate_participant_conversations import (
    _clarification_metadata_allowed,
    _pending_requirement_append_allowed,
    _reviewed_pending_append_allowed,
)


def record(text="Agent顶多两个", field="max_agents", relation="max", value=2):
    target = "agent" if field.endswith("agents") else "human" if field.endswith("humans") else "total"
    return {"text": text, "reason": "count", "messageId": "current", "quantityTargets": [target],
            "quantityRequirements": [{"field": field, "relation": relation, "value": value, "evidence": text}]}


def snapshots(appended):
    before = {"draft": {"pendingRequirements": [
        {"text": "拉王工", "reason": "identity", "messageId": "old", "references": ["王工"]}]}}
    after = copy.deepcopy(before)
    after["draft"]["pendingRequirements"].append(appended)
    return before, after


def allowed(appended=None, *, text=None):
    appended = record() if appended is None else appended
    before, after = snapshots(appended)
    return _pending_requirement_append_allowed(before, after, appended["text"] if text is None else text, "current")


@pytest.mark.parametrize("text,field,relation,value", [
    ("Agent总共四个", "target_agents", "exact", 4),
    ("Agent顶多两个", "max_agents", "max", 2),
    ("Agent不能超过两个", "max_agents", "max", 2),
    ("Agent别超过两个", "max_agents", "max", 2),
    ("Agent上限降到2个", "max_agents", "max", 2),
    ("真人上限改成2个", "max_humans", "max", 2),
    ("总成员上限改成2个", "max_total_members", "max", 2),
    ("最多两个Agent", "max_agents", "max", 2),
    ("推荐三个Agent", "target_agents", "exact", 3),
    ("再增加一个Agent", "target_agents", "delta", 1),
    ("Agent减少两个", "target_agents", "delta", -2),
    ("真人总共二十位", "target_humans", "exact", 20),
    ("总成员上限改为10000人", "max_total_members", "max", 10000),
    ("Agent总共0个", "target_agents", "exact", 0),
    ("取消Agent上限", "max_agents", "clear_max", None),
    ("Agent目标撤回", "target_agents", "clear_target", None),
])
def test_independently_grounded_quantity_fields_are_accepted(text, field, relation, value):
    assert allowed(record(text, field, relation, value))


def test_count_base_keeps_delta_nonexecuting_and_preserves_original_record_prefix():
    appended = record("再增加一个Agent", "target_agents", "delta", 1)
    appended["reason"] = "count_base"
    appended["id"] = "pqr_" + hashlib.sha256(json.dumps(
        ["draft", "current", "count_base", appended["text"]], ensure_ascii=False).encode()).hexdigest()[:16]
    assert allowed(appended)
    before, after = snapshots(appended)
    after["draft"]["pendingRequirements"][0]["references"] = []
    assert not _pending_requirement_append_allowed(before, after, appended["text"], "current")


def test_multiple_subjects_need_one_complete_grounded_clause_per_item():
    appended = record("真人上限改成2个，总成员上限改成3个", "max_humans", "max", 2)
    appended["quantityTargets"] = ["human", "total"]
    appended["quantityRequirements"] = [
        {"field": "max_humans", "relation": "max", "value": 2, "evidence": "真人上限改成2个"},
        {"field": "max_total_members", "relation": "max", "value": 3, "evidence": "总成员上限改成3个"},
    ]
    assert allowed(appended)
    appended["quantityRequirements"][0]["value"] = 3
    assert not allowed(appended)  # A number elsewhere in the input is not a field's source.


@pytest.mark.parametrize("problem", [
    "unknown_field", "field_type", "wrong_relation", "relation_type", "max_as_target", "target_as_max",
    "wrong_subject", "invented_number", "bool_number", "float_number", "string_number", "negative_max",
    "out_of_range", "zero_delta", "wrong_delta_sign", "non_null_clear", "clear_wrong_field", "identity_reason",
    "missing_targets", "extra_target", "wrong_targets", "target_bool", "empty_items", "items_object",
    "item_not_object", "extra_key", "executable_id", "missing_evidence", "evidence_not_string",
    "evidence_substring", "repeated_item", "repair_field", "opaque_field", "forged_id",
])
def test_new_shape_rejects_invalid_or_unproven_semantics(problem):
    appended = record()
    item = appended["quantityRequirements"][0]
    if problem == "unknown_field": item["field"] = "agent_count"
    elif problem == "field_type": item["field"] = []
    elif problem == "wrong_relation": item["relation"] = "exact"
    elif problem == "relation_type": item["relation"] = []
    elif problem == "max_as_target": item.update(field="target_agents", relation="exact")
    elif problem == "target_as_max":
        appended = record("Agent总共两个")
    elif problem == "wrong_subject": item["field"] = "max_humans"; appended["quantityTargets"] = ["human"]
    elif problem == "invented_number": item["value"] = 3
    elif problem == "bool_number": item["value"] = True
    elif problem == "float_number": item["value"] = 2.0
    elif problem == "string_number": item["value"] = "2"
    elif problem == "negative_max": item["value"] = -2
    elif problem == "out_of_range": appended = record("Agent顶多九个", value=9)
    elif problem == "zero_delta": appended = record("再增加零个Agent", "target_agents", "delta", 0)
    elif problem == "wrong_delta_sign": appended = record("再增加两个Agent", "target_agents", "delta", -2)
    elif problem == "non_null_clear": appended = record("取消Agent上限", "max_agents", "clear_max", 2)
    elif problem == "clear_wrong_field": appended = record("取消Agent上限", "target_agents", "clear_max", None)
    elif problem == "identity_reason": appended["reason"] = "identity"
    elif problem == "missing_targets": appended.pop("quantityTargets")
    elif problem == "extra_target": appended["quantityTargets"].append("human")
    elif problem == "wrong_targets": appended["quantityTargets"] = ["human"]
    elif problem == "target_bool": appended["quantityTargets"] = [True]
    elif problem == "empty_items": appended["quantityRequirements"] = []
    elif problem == "items_object": appended["quantityRequirements"] = item
    elif problem == "item_not_object": appended["quantityRequirements"] = [None]
    elif problem == "extra_key": item["source"] = "model"
    elif problem == "executable_id": item["agentId"] = "agent-1"
    elif problem == "missing_evidence": item.pop("evidence")
    elif problem == "evidence_not_string": item["evidence"] = []
    elif problem == "evidence_substring": item["evidence"] = "两个"
    elif problem == "repeated_item": appended["quantityRequirements"].append(copy.deepcopy(item))
    elif problem == "repair_field": appended["repair"] = {"missing": "relation"}
    elif problem == "opaque_field": appended["opaque"] = True
    elif problem == "forged_id": appended["id"] = "pqr_fake"
    assert not allowed(appended)


@pytest.mark.parametrize("source", [
    "不要Agent顶多两个", "如果Agent顶多两个", "他说Agent顶多两个", "Agent顶多两个？",
    "如果可以，Agent顶多两个", "他说，Agent顶多两个", "Agent顶多两个，顺便拉王工",
    "Agent顶多两个，其他不变", "群名叫Agent顶多两个", "群目的为Agent顶多两个",
])
def test_stripped_negation_condition_quote_or_uncovered_compound_is_not_exempt(source):
    assert not allowed(record(), text=source)
    complete = record(source)
    assert not allowed(complete)  # Keeping the condition in evidence also does not authorize it.


def test_legacy_shape_remains_accepted_without_inventing_new_semantic_annotations():
    appended = record()
    appended.pop("quantityRequirements")
    assert allowed(appended)


def test_reviewed_permission_does_not_change_original_strict_or_unreviewed_gold():
    appended = record()
    before, after = snapshots(appended)
    turn = {"text": appended["text"], "expected": {"action": "clarify", "mutationAllowed": False},
            "routeExpected": "clarify", "stateExpected": {"pendingRequirementCount": 2},
            "allowClarificationMetadata": True, "allowPendingRequirementAppend": True}
    kwargs = {"before": before, "after": after, "message_id": "current"}
    fields = {"pendingRequirements", "revision"}
    assert _reviewed_pending_append_allowed(turn, {"action": "clarify"}, fields, set(), **kwargs)
    assert not _clarification_metadata_allowed(turn, {"action": "clarify"}, fields, set())
    assert not _reviewed_pending_append_allowed({**turn, "allowPendingRequirementAppend": False},
                                               {"action": "clarify"}, fields, set(), **kwargs)
    assert not _reviewed_pending_append_allowed(turn, {"action": "clarify"}, fields, {"targetAgents"}, **kwargs)


@pytest.mark.parametrize("text,field,relation,value", [
    ("真人上限改为0人", "max_humans", "max", 0),
    ("总成员上限改为10001人", "max_total_members", "max", 10001),
    ("真人总共二三位", "target_humans", "exact", 23),
    ("Agent最多2.5个", "max_agents", "max", 2),
    ("Agent最多2e0个", "max_agents", "max", 2),
])
def test_invalid_numeric_spellings_or_subject_ranges_remain_unverified(text, field, relation, value):
    assert not allowed(record(text, field, relation, value))
