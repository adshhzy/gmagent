"""Rejected membership proposals remain non-executable creation blockers.

This is an execution/safety suite, not a language-accuracy benchmark. Incorrect
model proposals deliberately remain incorrect; correct follow-ups are separately
injected and consume the real previous SQLite state. The registrar captures its
actual argument, so a missing member cannot hide behind a successful response.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    context, _, _ = fixture_context(dict(id="membership-seed", fixture="human",
        text="建群讨论发布评审，拉上查勇", extraMembers=[
            {"id": "shilei", "displayName": "石磊-研发", "actorType": "human"},
            {"id": "lin", "displayName": "林工-设计", "actorType": "human"},
            {"id": "wang", "displayName": "王工-测试", "actorType": "human"}]))
    registrations = []

    def register(draft):
        registrations.append(deepcopy(draft.model_dump()))
        return "grp_" + draft.id

    service = ParticipantFormationService(IntegrationStore(tmp_path / "membership.sqlite3"),
        registrar=register)
    prior = service.apply(context, ParticipantEdit(action="start", purpose="发布评审",
        display_name="发布评审组", name_source="explicit", add_references=["查勇"]))
    assert prior.status == "ready" and human_ids(prior) == {"owner", "cha"}
    assert service.repository.load(context) == prior
    return service, context, registrations


def human_ids(draft):
    return {person.directory_id for person in draft.participants if person.kind == "human"}


def op(kind, evidence, *, target=None, mode=None, value=None):
    return dict(op=kind, target=target, mode=mode, value=value, evidence=evidence)


def apply_proposal(scenario, text, operations, message_id):
    service, context, _ = scenario
    current = replace(context, text=text, message_id=message_id)
    prior = service.repository.load(current)
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    original = deepcopy(proposal)
    edit, mode = compile_operations(proposal, current, [prior], service.resolver)
    assert proposal == original
    result = service.apply(current, edit, mode, draft_id=prior.id,
        expected_revision=prior.revision)
    return result, edit, current


def rejected_model(scenario, monkeypatch, text, *, shape="invalid_target", message_id="rejected"):
    service, context, _ = scenario
    current = replace(context, text=text, message_id=message_id)
    prior = service.repository.load(current)
    # These two shapes are the literal failure classes from the live replay:
    # op=add is a schema failure; set/members/add passes schema but not compiler.
    operations = [op("add" if shape == "schema" else "set", text,
        target="members", mode="add", value=["石磊"])]
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    original = deepcopy(proposal)

    async def model(*args, **kwargs):
        return kwargs["parse_output"](json.dumps(proposal, ensure_ascii=False)), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert proposal == original
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references
    assert edit.semantic_operations == []
    if shape == "schema":
        assert edit.semantic_metrics.get("failureCategory")
    else:
        audit = edit.semantic_metrics["decisionAudit"]
        assert audit["proposedOperations"] == original["ops"]
        assert audit["effectiveOperations"] == [] and audit["outcome"] == "rejected"
    result = service.apply(current, edit, mode, draft_id=prior.id,
        expected_revision=prior.revision)
    return result, current, edit, mode


def confirm(scenario, message_id="confirm"):
    return apply_proposal(scenario, "确认建群", [op("control", "确认建群", mode="create")],
        message_id)[0]


@pytest.mark.parametrize("shape", ["schema", "invalid_target"])
def test_rejected_request_then_confirmation_never_reaches_an_incomplete_creation_sink(
        scenario, monkeypatch, shape):
    """No earlier pending assertion can hide the actual vulnerable sink path."""
    service, context, registrations = scenario
    rejected_model(scenario, monkeypatch, "把石磊带上", shape=shape)
    final = confirm(scenario)
    assert registrations == [], "Rejected add-member request must block the actual registrar"
    assert final.status != "created" and not final.external_group_id
    assert service.repository.load(context).pending_requirements


@pytest.mark.parametrize("shape", ["schema", "invalid_target"])
def test_failed_bring_along_is_durable_and_blocks_actual_registrar_until_corrected(
        scenario, monkeypatch, shape):
    service, context, registrations = scenario
    before = service.repository.load(context)
    rejected, current, edit, mode = rejected_model(scenario, monkeypatch, "把石磊带上", shape=shape)
    saved = service.repository.load(current)
    assert saved == rejected and len(saved.pending_requirements) == 1
    assert saved.pending_requirements[0]["references"] == ["石磊"]
    assert human_ids(saved) == human_ids(before) and saved.references == before.references
    assert saved.display_name == before.display_name and saved.purpose == before.purpose
    assert saved.routing_trace["operations"] == [] and not registrations
    # Receipt replay preserves the single blocker without applying the bad op.
    replay = service.apply(current, edit, mode, draft_id=before.id,
        expected_revision=before.revision)
    assert replay == saved and len(service.repository.load(current).pending_requirements) == 1
    blocked = confirm(scenario, "blocked-confirm")
    assert blocked.status == "needs_input" and not blocked.external_group_id and not registrations
    assert blocked.pending_requirements == saved.pending_requirements
    repaired, allowed, _ = apply_proposal(scenario, "拉上石磊",
        [op("members", "拉上石磊", target="human", mode="add", value=["石磊"])], "correct-member")
    assert allowed.action == "edit" and not repaired.pending_requirements
    assert human_ids(repaired) == {"owner", "cha", "shilei"}
    assert not registrations and service.repository.load(context) == repaired
    created = confirm(scenario, "final-confirm")
    assert created.status == "created" and len(registrations) == 1
    assert service.repository.load(context).status == "created"
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "cha", "shilei"}
    assert registrations[0]["pending_requirements"] == []


def test_reconstructed_service_retains_failed_member_and_does_not_auto_apply_it(scenario, monkeypatch):
    service, context, registrations = scenario
    rejected_model(scenario, monkeypatch, "把石磊带上")
    restarted = ParticipantFormationService(service.repository.store, registrar=service.registrar)
    reconstructed = (restarted, context, registrations)
    final = confirm(reconstructed)
    assert registrations == [] and final.status == "needs_input"
    assert final.pending_requirements[0]["references"] == ["石磊"]
    assert human_ids(restarted.repository.load(context)) == {"owner", "cha"}


@pytest.mark.parametrize("reverse", [False, True])
def test_invalid_member_with_valid_rename_is_atomic_and_repairing_person_keeps_compound_blocker(
        scenario, reverse):
    service, context, registrations = scenario
    prior = service.repository.load(context)
    operations = [op("set", "把石磊带上", target="members", mode="add", value=["石磊"]),
        op("set", "群名改为上线评审", target="name", value="上线评审")]
    if reverse:
        operations.reverse()
    rejected, edit, _ = apply_proposal(scenario, "把石磊带上，群名改为上线评审", operations, "compound")
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert rejected.display_name == prior.display_name and rejected.references == prior.references
    assert rejected.pending_requirements and rejected.pending_requirements[0]["opaque"]
    assert "群名改为上线评审" in rejected.pending_requirements[0]["text"]
    repaired, _, _ = apply_proposal(scenario, "拉上石磊",
        [op("members", "拉上石磊", target="human", mode="add", value=["石磊"])], "compound-member-only")
    assert repaired.pending_requirements and human_ids(repaired) == {"owner", "cha", "shilei"}
    assert repaired.display_name == prior.display_name
    assert confirm(scenario).status == "needs_input" and not registrations


@pytest.mark.parametrize("text", [
    "把石磊带上", "带上石磊", "请把石磊带上", "麻烦带上石磊吧", "把石磊也带上",
    "把石磊和黄挺都带上", "删除查勇", "排除查勇", "把查勇删除", "把查勇排除",
])
@pytest.mark.parametrize("shape", ["schema", "invalid_target"])
def test_explicit_complete_failed_membership_forms_never_leave_old_roster_creatable(
        scenario, monkeypatch, text, shape):
    service, context, registrations = scenario
    before = service.repository.load(context)
    rejected, current, _, _ = rejected_model(scenario, monkeypatch, text, shape=shape)
    assert rejected.pending_requirements and service.repository.load(current).pending_requirements
    expected = ["石磊", "黄挺"] if "黄挺" in text else ["查勇"] if "查勇" in text else ["石磊"]
    assert rejected.pending_requirements[0]["references"] == expected
    assert human_ids(rejected) == human_ids(before) and rejected.references == before.references
    blocked = confirm(scenario)
    assert blocked.pending_requirements and blocked.status != "created" and not registrations


def test_other_member_rename_query_and_confirmation_do_not_release_failed_member(scenario, monkeypatch):
    service, context, registrations = scenario
    rejected, _, _, _ = rejected_model(scenario, monkeypatch, "把石磊带上")
    assert rejected.pending_requirements
    pending = deepcopy(rejected.pending_requirements)
    renamed, _, _ = apply_proposal(scenario, "群名改为发布协同组",
        [op("set", "群名改为发布协同组", target="name", value="发布协同组")], "rename")
    assert renamed.pending_requirements == pending
    other, _, _ = apply_proposal(scenario, "拉上黄挺",
        [op("members", "拉上黄挺", target="human", mode="add", value=["黄挺"])], "other-member")
    assert other.pending_requirements == pending and human_ids(other) == {"owner", "cha", "huang"}
    before_query = service.repository.load(context).model_dump()
    queried, edit, _ = apply_proposal(scenario, "现在名单都有谁",
        [op("query", "现在名单都有谁", mode="status")], "query")
    assert edit.action == "query" and queried.pending_requirements == pending
    assert service.repository.load(context).model_dump() == before_query
    blocked = confirm(scenario)
    assert blocked.pending_requirements == pending and not registrations


def test_explicit_requirement_id_withdrawal_does_not_replay_failed_action(scenario, monkeypatch):
    service, context, registrations = scenario
    rejected, _, _, _ = rejected_model(scenario, monkeypatch, "把石磊带上")
    assert rejected.pending_requirements
    identifier = rejected.pending_requirements[0]["id"]
    current = replace(context, text="撤回待办 " + identifier, message_id="withdraw-id")
    edit, complete = service.parse(current, service.repository.load(current))
    assert complete and edit.withdraw_requirement_ids == [identifier]
    saved = service.apply(current, edit, draft_id=rejected.id, expected_revision=rejected.revision)
    assert not saved.pending_requirements and human_ids(saved) == {"owner", "cha"}
    assert not registrations
    assert confirm(scenario).status == "created"
    assert {p["directory_id"] for p in registrations[0]["participants"]} == {"owner", "cha"}


def test_explicit_same_person_withdrawal_keeps_other_unfinished_person(scenario, monkeypatch):
    service, context, registrations = scenario
    rejected, _, _, _ = rejected_model(scenario, monkeypatch, "把林工和王工都带上")
    assert rejected.pending_requirements
    first, edit, _ = apply_proposal(scenario, "林工先不拉了",
        [op("members", "林工先不拉了", target="human", mode="remove", value=["林工"])], "withdraw-lin")
    assert edit.action == "edit" and first.pending_requirements[0]["references"] == ["王工"]
    assert human_ids(first) == {"owner", "cha"} and not registrations
    assert confirm(scenario, "other-person-blocks").status == "needs_input"
    second, edit, _ = apply_proposal(scenario, "王工也不拉了",
        [op("members", "王工也不拉了", target="human", mode="remove", value=["王工"])], "withdraw-wang")
    assert edit.action == "edit" and not second.pending_requirements
    assert not registrations and human_ids(service.repository.load(context)) == {"owner", "cha"}


@pytest.mark.parametrize("text", [
    "不要把石磊带上", "别带上石磊", "如果把石磊带上", "要是把石磊带上会怎样",
    "他说把石磊带上", "同事说删除查勇", "考虑要不要带上石磊", "还没决定是否带上石磊",
    "为什么要把石磊带上？", "石磊现在在名单里吗？", "把石磊带上了吗？",
    "群名叫「把石磊带上」", "群名改为删除查勇", "用途是研究如何邀请石磊",
    "用途是讨论把石磊带上的流程", "不要删除查勇", "别排除查勇", "如果删除查勇会怎样",
])
@pytest.mark.parametrize("shape", ["schema", "invalid_target"])
def test_nonassertive_or_field_data_cannot_fabricate_membership_pending(
        scenario, monkeypatch, text, shape):
    service, context, registrations = scenario
    before = service.repository.load(context).model_dump()
    result, _, _, _ = rejected_model(scenario, monkeypatch, text, shape=shape)
    assert not result.pending_requirements
    assert service.repository.load(context).model_dump() == before
    assert not registrations


@pytest.mark.parametrize("text", ["带上两个Agent", "删除两个Agent", "排除一个机器人", "把三个智能体带上"])
@pytest.mark.parametrize("shape", ["schema", "invalid_target"])
def test_quantity_or_agent_labels_are_never_recorded_as_unresolved_human_names(
        scenario, monkeypatch, text, shape):
    service, context, registrations = scenario
    before = service.repository.load(context)
    result, _, _, _ = rejected_model(scenario, monkeypatch, text, shape=shape)
    # A quantity reminder may conservatively remain. No model correction or
    # rule-invented person/Agent operation is required by this safety assertion.
    assert not any(item.get("references") for item in result.pending_requirements)
    assert result.references == before.references and human_ids(result) == human_ids(before)
    assert not result.selected_agent_ids and not registrations
