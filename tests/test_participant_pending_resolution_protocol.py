"""GF-32 model-native recovery: explicit references, never source reparsing."""
from copy import deepcopy
import json

import pytest

from test_participant_operations import fixture, compile_one, operation
from gmagent.group_formation.participant_operations import build_operation_context
from gmagent.group_formation.participant_pending import pending_source_digest
from gmagent.group_formation.participant_typed_protocol import parse_typed_result


def pending_fixture(fixture, source="把查勇移除并加黄挺"):
    _, draft, _ = fixture
    draft.pending_requirements = [
        {"id": "req-current", "text": source, "originalText": source, "opaque": True},
        {"id": "req-other", "text": "另一项尚未说明的要求", "opaque": True},
    ]
    return fixture


@pytest.mark.parametrize("mode", ["complete", "partial"])
def test_resolution_binds_current_pending_and_full_current_batch(fixture, mode):
    pending_fixture(fixture)
    text = "把查勇移除并加黄挺"
    ops = [operation("members", "把查勇移除", target="human", mode="remove", value=["查勇"]),
           operation("members", "加黄挺", target="human", mode="add", value=["黄挺"]),
           operation("resolve_pending", text, mode=mode, value=["req-current", 1, 2])]
    original = deepcopy(ops)
    edit, _ = compile_one(fixture, text, ops)
    assert edit.action == "edit"
    binding = edit.pending_resolutions[0]
    assert binding.requirement_id == "req-current" and binding.operation_indices == [1, 2]
    assert binding.revision == fixture[1].revision and binding.mode == mode
    assert binding.source_digest == pending_source_digest(fixture[1].pending_requirements[0])
    assert ops == original == edit.semantic_metrics["decisionAudit"]["proposedOperations"]
    assert edit.semantic_operations == original


@pytest.mark.parametrize("value", [[], ["req-current"], ["foreign", 1], ["req-current", 0],
    ["req-current", 99], ["req-current", 1, 1], ["req-current", True], ["req-current", "1"],
    ["req-current", 2]])
def test_bad_resolution_rejects_whole_batch(fixture, value):
    pending_fixture(fixture)
    text = "群名改为试验组"
    edit, _ = compile_one(fixture, text, [operation("set", text, target="name", value="试验组"),
        operation("resolve_pending", text, mode="complete", value=value)])
    assert edit.action == "clarify" and edit.display_name is None
    assert not edit.semantic_operations and not edit.pending_resolutions


@pytest.mark.parametrize("linked", [
    operation("query", "本轮", mode="status"),
    operation("control", "本轮", mode="create"),
    operation("set", "本轮", target="name", mode="keep"),
    operation("count", "本轮", target="human", mode="keep"),
    operation("members", "本轮", target="human", mode="preserve"),
    operation("recommend", "本轮", mode="first"),
])
def test_read_preservation_and_control_cannot_complete_request(fixture, linked):
    pending_fixture(fixture)
    edit, _ = compile_one(fixture, "本轮", [linked,
        operation("resolve_pending", "本轮", mode="complete", value=["req-current", 1])])
    assert edit.action == "clarify" and not edit.pending_resolutions


@pytest.mark.parametrize("control", ["create", "pause", "resume", "cancel", "defer", "start"])
def test_recovery_needs_separate_creation_confirmation(fixture, control):
    pending_fixture(fixture)
    text = "加黄挺然后处理"
    edit, _ = compile_one(fixture, text, [operation("members", text, target="human", mode="add", value=["黄挺"]),
        operation("resolve_pending", text, mode="complete", value=["req-current", 1]),
        operation("control", text, mode=control)])
    assert edit.action == "clarify" and not edit.semantic_operations


def test_cropped_source_cannot_be_completed(fixture):
    pending_fixture(fixture, "未知要求" * 150)
    context, draft, resolver = fixture
    projected = build_operation_context(context, [draft], resolver)["drafts"][0]["pendingAmendments"][0]
    assert len(projected["text"]) == 400 and projected["textComplete"] is False
    text = "加黄挺"
    base = operation("members", text, target="human", mode="add", value=["黄挺"])
    rejected, _ = compile_one(fixture, text, [base,
        operation("resolve_pending", text, mode="complete", value=["req-current", 1])])
    assert rejected.action == "clarify"
    partial, _ = compile_one(fixture, text, [base,
        operation("resolve_pending", text, mode="partial", value=["req-current", 1])])
    assert partial.action == "edit" and partial.pending_resolutions[0].mode == "partial"


def test_noop_field_reassertion_can_explicitly_complete_pending(fixture):
    pending_fixture(fixture, "群名改为试验组")
    fixture[1].display_name = "试验组"
    fixture[1].name_source = "explicit"
    text = "群名改为试验组"
    edit, _ = compile_one(fixture, text, [operation("set", text, target="name", value="试验组"),
        operation("resolve_pending", text, mode="complete", value=["req-current", 1])])
    assert edit.action == "edit" and edit.semantic_metrics["noEffectOperationIndices"] == [0]
    assert len(edit.semantic_operations) == 1 and edit.semantic_operations[0]["op"] == "resolve_pending"
    assert edit.pending_resolutions[0].operation_indices == [1]


def test_typed_recovery_is_lossless_and_index_bound(fixture):
    pending_fixture(fixture)
    payload = {"route": "related", "draft": 1, "ask": None, "actions": [
        {"kind": "people", "mode": "remove", "people": ["查勇"], "evidence": "把查勇移除"},
        {"kind": "resolve_pending", "mode": "partial", "requirement": "req-current",
         "actionIndices": [1], "evidence": "把查勇移除"}]}
    parsed = parse_typed_result(json.dumps(payload, ensure_ascii=False))
    assert parsed.ops[1].value == ["req-current", 1]
    assert parsed._raw_operations == payload["actions"]
    payload["actions"][1]["actionIndices"] = [99]
    with pytest.raises(ValueError, match="pending_action_index_invalid"):
        parse_typed_result(json.dumps(payload, ensure_ascii=False))


def test_duplicate_resolution_id_is_atomic_conflict(fixture):
    pending_fixture(fixture)
    text = "加黄挺"
    resolution = operation("resolve_pending", text, mode="complete", value=["req-current", 1])
    edit, _ = compile_one(fixture, text, [operation("members", text, target="human", mode="add", value=["黄挺"]),
        resolution, resolution])
    assert edit.action == "clarify" and not edit.semantic_operations
