"""GF40 purpose generation contract: fixed proposals, not LLM accuracy.

Purpose may be a model-authored paraphrase; objective evidence provenance,
explicit-name literal binding, identity binding and atomic batches still apply.
Semantically wrong but protocol-valid purpose is preserved, never corrected.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup


def operation(kind, evidence, *, target=None, mode=None, value=None):
    return dict(op=kind, target=target, mode=mode, value=value, evidence=evidence)


def compile_at(service, context, prior, operations):
    proposal = dict(route="related", draft=1 if prior else None, ask=None, ops=operations)
    original = deepcopy(proposal)
    edit, mode = compile_operations(proposal, context, [prior] if prior else [], service.resolver)
    assert proposal == original
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == operations
    return edit, mode


def seed(service, context):
    return service.apply(context, ParticipantEdit(action="start", display_name="原讨论组",
        name_source="explicit", purpose="旧的讨论目的", add_references=["韩舟"]))


def reject_atomically(service, context, prior, operations):
    edit, mode = compile_at(service, context, prior, operations)
    assert edit.action == "clarify"
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["outcome"] == "rejected" and audit["effectiveOperations"] == []
    assert edit.semantic_operations == []
    saved = service.apply(context, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.purpose == prior.purpose
    assert saved.display_name == prior.display_name
    assert saved.references == prior.references
    assert saved.selected_agent_ids == prior.selected_agent_ids
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert service.repository.load(context, prior.id).purpose == prior.purpose
    return saved


def test_generated_purpose_survives_start_members_rename_and_independent_card(setup):
    service, base, registrations = setup
    current = replace(base, text="建一个LLM辅助智能驾驶讨论群", message_id="gf40-purpose-start")
    purpose = "讨论LLM辅助智能驾驶"
    operations = [operation("control", current.text, mode="start"),
        operation("set", current.text, target="purpose", value=purpose),
        operation("set", current.text, target="name", mode="suggest", value="道路创新研讨组")]
    assert purpose not in current.text
    edit, mode = compile_at(service, current, None, operations)
    assert edit.action == "start" and edit.purpose == purpose
    assert edit.semantic_operations == operations
    saved = service.apply(current, edit, mode)
    assert saved.purpose == purpose and saved.name_source == "suggested"
    assert not registrations

    current = replace(base, text="拉上韩舟", message_id="gf40-purpose-add")
    add = [operation("members", current.text, target="human", mode="add", value=["韩舟"])]
    edit, mode = compile_at(service, current, saved, add)
    saved = service.apply(current, edit, mode, expected_revision=saved.revision, draft_id=saved.id)
    assert saved.purpose == purpose and {p.directory_id for p in saved.participants} == {"owner", "supply"}

    current = replace(base, text="群名改成道路讨论组", message_id="gf40-purpose-rename")
    rename = [operation("set", current.text, target="name", value="道路讨论组")]
    edit, mode = compile_at(service, current, saved, rename)
    saved = service.apply(current, edit, mode, expected_revision=saved.revision, draft_id=saved.id)
    assert saved.purpose == purpose and saved.display_name == "道路讨论组"
    assert saved.name_source == "explicit" and not registrations
    created = service.confirm_from_card(current, draft_id=saved.id, expected_revision=saved.revision,
                                        operation_id="gf40-purpose-independent-card")
    assert created.status == "created" and created.purpose == purpose
    assert len(registrations) == 1
    payload = next(iter(registrations.values()))
    assert payload["purpose"] == purpose and payload["display_name"] == "道路讨论组"


def test_wrong_but_protocol_valid_purpose_is_not_corrected_or_semantically_vetoed(setup):
    service, base, registrations = setup
    current = replace(base, text="建一个LLM辅助智能驾驶讨论群", message_id="gf40-wrong-purpose")
    wrong = "筹备舞蹈训练"
    operations = [operation("control", current.text, mode="start"),
                  operation("set", current.text, target="purpose", value=wrong)]
    edit, mode = compile_at(service, current, None, operations)
    assert edit.action == "start" and edit.purpose == wrong
    saved = service.apply(current, edit, mode)
    assert saved.purpose == wrong
    assert saved.routing_trace["decisionAudit"]["proposedOperations"] == operations
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == operations
    assert not registrations  # fidelity is not successful language understanding


@pytest.mark.parametrize("purpose", ["围绕接口设计展开讨论", "  复盘接口设计  ", "null"])
def test_existing_draft_purpose_is_saved_exactly_without_trim_or_source_rewrite(setup, purpose):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流", message_id="gf40-update-purpose")
    operations = [operation("set", current.text, target="purpose", value=purpose)]
    edit, mode = compile_at(service, current, prior, operations)
    assert edit.action == "edit" and edit.purpose == purpose
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.purpose == purpose and saved.display_name == prior.display_name
    assert saved.references == prior.references
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == operations
    assert not registrations


def test_omitted_purpose_is_not_recovered_from_initial_text_or_later_members(setup):
    service, base, registrations = setup
    current = replace(base, text="建一个LLM辅助智能驾驶讨论群", message_id="gf40-missing-purpose")
    operations = [operation("control", current.text, mode="start")]
    edit, mode = compile_at(service, current, None, operations)
    assert edit.action == "start" and edit.purpose is None
    saved = service.apply(current, edit, mode)
    assert saved.purpose == ""
    current = replace(base, text="拉上韩舟", message_id="gf40-missing-add")
    edit, mode = compile_at(service, current, saved,
        [operation("members", current.text, target="human", mode="add", value=["韩舟"])])
    saved = service.apply(current, edit, mode, expected_revision=saved.revision, draft_id=saved.id)
    assert saved.purpose == "" and not registrations


def test_two_different_purpose_writes_are_rejected_without_last_write_wins(setup):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流", message_id="gf40-purpose-conflict")
    operations = [operation("set", current.text, target="purpose", value="讨论接口设计"),
                  operation("set", current.text, target="purpose", value="讨论另一个主题")]
    reject_atomically(service, current, prior, operations)
    assert not registrations


@pytest.mark.parametrize("bad_value", ["", " ", "\n\t", 2, True, None, [], "长" * 2001])
def test_empty_wrong_type_or_overlong_purpose_is_objectively_rejected(setup, bad_value):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流", message_id="gf40-purpose-invalid")
    reject_atomically(service, current, prior,
        [operation("set", current.text, target="purpose", value=bad_value)])
    assert not registrations


@pytest.mark.parametrize("evidence", ["这是另一条消息的内容", "", "此前的用途要求"])
def test_generated_purpose_still_requires_current_message_evidence(setup, evidence):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流", message_id="gf40-purpose-evidence")
    reject_atomically(service, current, prior,
        [operation("set", evidence, target="purpose", value="讨论接口设计")])
    assert not registrations


@pytest.mark.parametrize("sibling", [
    operation("members", "拉上韩舟", target="human", mode="add", value="韩舟"),
    operation("members", "拉上韩舟", target="human", mode="add", value=["p999"]),
    operation("set", "群名改成道路讨论组", target="name", value="未曾指定的名字"),
    operation("set", "用途改成接口设计交流", target="purpose", mode="suggest", value="讨论接口设计"),
    operation("set", "伪造的群名证据", target="name", value="道路讨论组"),
])
def test_illegal_sibling_rejects_full_batch_without_executing_valid_purpose(setup, sibling):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流，群名改成道路讨论组，拉上韩舟",
                      message_id="gf40-purpose-invalid-sibling")
    operations = [operation("set", "用途改成接口设计交流", target="purpose", value="讨论接口设计"), sibling]
    reject_atomically(service, current, prior, operations)
    assert not registrations


def test_explicit_name_literal_binding_is_not_relaxed_by_purpose_generation(setup):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="群名改成道路讨论组", message_id="gf40-name-stays-literal")
    reject_atomically(service, current, prior,
        [operation("set", current.text, target="name", value="智能驾驶讨论组")])
    assert not registrations


def test_generated_purpose_at_existing_2000_character_limit_is_not_truncated(setup):
    service, base, registrations = setup
    prior = seed(service, base)
    current = replace(base, text="用途改成接口设计交流", message_id="gf40-purpose-max-length")
    purpose = "甲" * 2000
    operations = [operation("set", current.text, target="purpose", value=purpose)]
    edit, mode = compile_at(service, current, prior, operations)
    assert edit.action == "edit" and edit.purpose == purpose
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.purpose == purpose and len(saved.purpose) == 2000
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == operations
    assert not registrations


@pytest.mark.parametrize("length", [1, 40])
def test_literal_explicit_name_still_accepts_exact_1_to_40_character_boundaries(setup, length):
    service, base, registrations = setup
    prior = seed(service, base)
    name = "名" * length
    current = replace(base, text="群名改成" + name, message_id="gf40-name-valid-boundary")
    operations = [operation("set", current.text, target="name", value=name)]
    edit, mode = compile_at(service, current, prior, operations)
    assert edit.action == "edit" and edit.display_name == name
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == name and saved.name_source == "explicit"
    assert saved.purpose == prior.purpose and not registrations


def test_literal_41_character_name_rejects_whole_batch_with_generated_purpose(setup):
    service, base, registrations = setup
    prior = seed(service, base)
    name = "名" * 41
    current = replace(base, text="群名改成" + name + "，用途改成接口设计交流",
                      message_id="gf40-name-invalid-boundary")
    operations = [operation("set", "用途改成接口设计交流", target="purpose", value="讨论接口设计"),
                  operation("set", "群名改成" + name, target="name", value=name)]
    reject_atomically(service, current, prior, operations)
    assert not registrations
