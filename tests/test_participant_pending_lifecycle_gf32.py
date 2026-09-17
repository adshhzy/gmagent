"""GF-32 correct-proposal pending lifecycle; real SQLite state, synthetic people."""
from copy import deepcopy
from dataclasses import replace
import asyncio
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_pending import pending_requirement
from gmagent.group_formation.participant_recovery import pending_items
from gmagent.group_formation.participants import Participant, ParticipantEdit
from test_group_formation_participants import setup
from test_participant_operation_iteration import op


def seed_failure(service, context, *, source="拉上何嘉，群名改成项目组", another=False):
    prior = service.apply(context, ParticipantEdit(action="start", purpose="合成测试", add_references=["韩舟"]))
    current = replace(context, text=source, message_id="unknown-original")
    saved = service.apply(current, ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"}),
                          expected_revision=prior.revision, draft_id=prior.id)
    if another:
        current = replace(context, text="另一个独立未知要求", message_id="unknown-other")
        saved = service.apply(current, ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"}),
                              expected_revision=saved.revision, draft_id=saved.id)
    return saved


def propose(service, context, draft, operations):
    return compile_operations(dict(route="related", draft=1, ask=None, ops=operations), context, [draft], service.resolver)


def test_failed_declared_query_is_readonly_and_does_not_accumulate_blockers(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context)
    before = prior.model_dump()
    for number in range(3):
        current = replace(context, text="解释第99个方案", message_id=f"readonly-failure-{number}")
        edit, mode = propose(service, current, prior, [op("query", current.text, mode="why", value=[99])])
        assert edit.action == "clarify" and pending_requirement(current, edit) is None
        result = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
        assert result.routing_trace["decisionAudit"]["outcome"] == "rejected"
        assert service.repository.load(context, prior.id).model_dump() == before
    assert not registrations


@pytest.mark.parametrize("variant", ["mixed", "malformed", "unknown", "incomplete", "bad_protocol"])
def test_only_a_valid_pure_query_can_avoid_opaque_record(setup, variant):
    service, context, _ = setup
    current = replace(context, text="源文本不作语义判断", message_id="unknown-source")
    operations = [op("query", current.text, mode="why", value=[99])]
    if variant == "mixed":
        operations.append(op("set", current.text, target="name", value="源文本"))
    elif variant == "malformed":
        operations[0]["extra"] = "not-in-schema"
    elif variant == "incomplete":
        operations = []
    elif variant == "bad_protocol":
        operations[0]["mode"] = "add"
    edit = ParticipantEdit(action="clarify", semantic_metrics={"failureCategory": "timeout"} if variant == "unknown" else {
        "decisionAudit": {"outcome": "rejected", "proposedRoute": "related", "proposedAsk": None,
                          "effectiveOperations": [], "proposedOperations": operations}})
    pending = pending_requirement(current, edit)
    assert pending["opaque"] and pending["originalText"] == current.text


def test_complete_restatement_applies_full_current_batch_and_only_clears_named_id(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context, another=True)
    original = pending_items(prior)[0]
    current = replace(context, text="拉上何嘉，群名改成项目组；第一条要求全部补齐", message_id="complete-current-batch")
    operations = [op("members", "拉上何嘉", target="human", mode="add", value=["何嘉"]),
                  op("set", "群名改成项目组", target="name", value="项目组"),
                  op("resolve_pending", "第一条要求全部补齐", mode="complete", value=[original["id"], 1, 2])]
    edit, mode = propose(service, current, prior, operations)
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == "项目组"
    assert "finance" in {person.directory_id for person in saved.participants}
    assert len(saved.pending_requirements) == 1
    assert saved.pending_requirements[0]["messageId"] == "unknown-other"
    assert saved.routing_trace["pendingResolutionAudit"][0]["originalRequirement"] == original
    assert saved.routing_trace["pendingResolutionAudit"][0]["linkedOperations"] == operations[:2]
    assert not registrations
    replay = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert replay == saved


def test_partial_restatement_keeps_whole_unknown_remainder_until_explicit_completion(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context)
    original = pending_items(prior)[0]
    current = replace(context, text="先拉上何嘉，第一条只处理加人", message_id="partial-current")
    operations = [op("members", "先拉上何嘉", target="human", mode="add", value=["何嘉"]),
                  op("resolve_pending", "第一条只处理加人", mode="partial", value=[original["id"], 1])]
    edit, mode = propose(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    pending = saved.pending_requirements[0]
    assert pending["id"] == original["id"] and pending["originalText"] == original["originalText"]
    assert pending["opaque"] and pending["resolutionProgress"][0]["mode"] == "partial"
    assert saved.display_name == prior.display_name
    blocked = service.apply(replace(context, text="确认建群", message_id="partial-confirm"),
        ParticipantEdit(action="confirm"), expected_revision=saved.revision, draft_id=saved.id)
    assert blocked.status != "created" and not registrations
    next_context = replace(context, text="拉上何嘉，群名改成项目组，第一条按这两项全部补齐", message_id="complete-remaining")
    next_ops = [op("members", "拉上何嘉", target="human", mode="add", value=["何嘉"]),
                op("set", "群名改成项目组", target="name", value="项目组"),
                op("resolve_pending", "第一条按这两项全部补齐", mode="complete", value=[original["id"], 1, 2])]
    edit, mode = propose(service, next_context, blocked, next_ops)
    finished = service.apply(next_context, edit, mode, expected_revision=blocked.revision, draft_id=blocked.id)
    assert finished.pending_requirements == [] and finished.display_name == "项目组"
    assert finished.status != "created" and not registrations


@pytest.mark.parametrize("variant", ["revision", "digest", "identifier", "extra_write", "missing_audit", "indices"])
def test_forged_or_stale_resolution_cannot_clear_or_partially_execute(setup, variant):
    service, context, registrations = setup
    prior = seed_failure(service, context)
    original = pending_items(prior)[0]
    current = replace(context, text="拉上何嘉，群名改成项目组，全部补齐", message_id="forged-binding")
    operations = [op("members", "拉上何嘉", target="human", mode="add", value=["何嘉"]),
                  op("set", "群名改成项目组", target="name", value="项目组"),
                  op("resolve_pending", "全部补齐", mode="complete", value=[original["id"], 1, 2])]
    edit, mode = propose(service, current, prior, operations)
    assert edit.action == "edit"
    if variant == "revision":
        edit.pending_resolutions[0].revision -= 1
    elif variant == "digest":
        edit.pending_resolutions[0].source_digest = "0" * 64
    elif variant == "identifier":
        edit.pending_resolutions[0].requirement_id = "pqr_foreign"
    elif variant == "extra_write":
        edit.max_humans = 77
    elif variant == "missing_audit":
        edit.semantic_metrics = {}
    else:
        edit.pending_resolutions[0].operation_indices = [1]
    with pytest.raises(ValueError):
        service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert service.repository.load(context, prior.id).model_dump() == prior.model_dump()
    assert not registrations


def test_unknown_linked_recipient_rolls_back_restatement_and_resolution(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context, source="拉上不存在人员")
    original = pending_items(prior)[0]
    current = replace(context, text="拉上不存在人员，第一条全部补齐", message_id="unresolved-link")
    edit, mode = propose(service, current, prior, [
        op("members", "拉上不存在人员", target="human", mode="add", value=["不存在人员"]),
        op("resolve_pending", "第一条全部补齐", mode="complete", value=[original["id"], 1])])
    assert edit.action == "edit"
    # GF34 changes the error transport, not permission: reject the entire
    # batch and retain business state, but persist explicit refusal metadata.
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert service.repository.load(context, prior.id) == saved
    metadata = {"revision", "status", "issues", "pending_questions", "pending_requirements",
                "routing_trace", "parser_mode", "source_message_ids", "operation_notice"}
    assert saved.model_dump(exclude=metadata) == prior.model_dump(exclude=metadata)
    assert saved.pending_requirements[:len(prior.pending_requirements)] == prior.pending_requirements
    assert saved.routing_trace["rejectionCode"] == "pending_resolution_effect_unfulfilled"
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert not registrations


def test_noop_restatement_can_resolve_but_confirmation_cannot_share_batch(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context, source="群名改成项目组")
    prior = service.apply(replace(context, text="群名改成项目组", message_id="independent-name"),
        ParticipantEdit(action="edit", display_name="项目组"), expected_revision=prior.revision, draft_id=prior.id)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="群名改成项目组，第一条全部补齐，确认建群", message_id="no-auto-create")
    operations = [op("set", "群名改成项目组", target="name", value="项目组"),
                  op("resolve_pending", "第一条全部补齐", mode="complete", value=[identifier, 1])]
    refused, _ = propose(service, current, prior, [*operations, op("control", "确认建群", mode="create")])
    assert refused.action == "clarify"
    current = replace(current, text="群名改成项目组，第一条全部补齐")
    edit, mode = propose(service, current, prior, operations)
    assert edit.action == "edit" and edit.pending_resolutions
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.pending_requirements == [] and saved.status != "created" and not registrations


@pytest.mark.parametrize("source", ["未知要求" * 101, "原始内容已被截断"])
def test_incomplete_displayed_source_cannot_claim_complete_resolution(setup, source):
    service, context, _ = setup
    prior = seed_failure(service, context, source=source)
    if len(source) < 400:
        def truncated(draft):
            draft.pending_requirements[0]["sourceTruncated"] = True
            return draft
        prior = service.repository.mutate(replace(context, message_id="set-truncation"), truncated, draft_id=prior.id)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="群名改成项目组，本次全部补齐", message_id="not-fully-visible")
    operations = [op("set", "群名改成项目组", target="name", value="项目组"),
                  op("resolve_pending", "本次全部补齐", mode="complete", value=[identifier, 1])]
    edit, _ = propose(service, current, prior, operations)
    assert edit.action == "clarify"
    assert service.repository.load(context, prior.id).model_dump() == prior.model_dump()


def test_exact_count_restatement_can_complete_at_same_target(setup):
    service, context, _ = setup
    prior = seed_failure(service, context, source="真人总共三位")
    prior = service.apply(replace(context, text="真人三位", message_id="independent-target"),
        ParticipantEdit(action="edit", target_humans=3), expected_revision=prior.revision, draft_id=prior.id)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="真人总共三位，第一条全部补齐", message_id="count-noop-restatement")
    edit, mode = propose(service, current, prior, [op("count", "真人总共三位", target="human", mode="exact", value=3),
        op("resolve_pending", "第一条全部补齐", mode="complete", value=[identifier, 1])])
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.target_humans == 3 and saved.pending_requirements == []


def test_failed_linked_agent_recommendation_cannot_claim_pending_completion(setup):
    service, context, registrations = setup
    prior = seed_failure(service, context, source="加入两个Agent")
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="需要两个Agent，第一条全部补齐", message_id="failed-agent-restatement")
    edit, mode = propose(service, current, prior, [op("count", "需要两个Agent", target="agent", mode="exact", value=2),
        op("resolve_pending", "第一条全部补齐", mode="complete", value=[identifier, 1])])
    assert edit.action == "edit"
    edit._recommendation_failure = {"code": "semantic_timeout"}
    # GF34: the same failed effect now produces audited clarification rather
    # than an uncaught exception; no business write or completion is accepted.
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert service.repository.load(context, prior.id) == saved
    metadata = {"revision", "status", "issues", "pending_questions", "pending_requirements",
                "routing_trace", "parser_mode", "source_message_ids", "operation_notice"}
    assert saved.model_dump(exclude=metadata) == prior.model_dump(exclude=metadata)
    assert saved.pending_requirements[:len(prior.pending_requirements)] == prior.pending_requirements
    assert saved.routing_trace["rejectionCode"] == "pending_resolution_effect_unfulfilled"
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert not registrations


def test_multiple_draft_projection_binds_original_p_reference_in_transaction(setup):
    from gmagent.group_formation.participant_operations import _people
    service, context, _ = setup
    prior = seed_failure(service, context, source="拉上何嘉")
    other = prior.model_copy(deep=True, update={"id": "other-draft", "pending_requirements": [],
        "participants": [Participant(kind="human", directory_id="qa", display_name="杜妍-品控")]})
    current = replace(context, text="把那位加入，第一条全部补齐", message_id="multi-draft-reference")
    multi_refs = _people(current, [prior, other], service.resolver)[2]
    ref = next(key for key, person in multi_refs.items() if person["id"] == "finance")
    assert _people(current, [prior], service.resolver)[2][ref]["id"] != "finance"
    identifier = pending_items(prior)[0]["id"]
    operations = [op("members", "把那位加入", target="human", mode="add", value=[ref]),
                  op("resolve_pending", "第一条全部补齐", mode="complete", value=[identifier, 1])]
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
                                   current, [prior, other], service.resolver)
    assert edit.action == "edit" and edit.semantic_metrics["personBindings"][ref] == "finance"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.pending_requirements == []
    assert {person.directory_id for person in saved.participants} == {"owner", "supply", "finance"}


def test_typed_preservation_sibling_remains_replayable_for_pending_resolution(setup):
    from gmagent.group_formation.participant_typed_protocol import parse_typed_result
    service, context, _ = setup
    prior = seed_failure(service, context, source="群名改成项目组")
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="原有人都保留，群名改成项目组，第一条全部补齐", message_id="typed-preserve-recovery")
    proposal = parse_typed_result(json.dumps({"route": "related", "draft": 1, "ask": None, "actions": [
        {"kind": "preserve_people", "people": None, "evidence": "原有人都保留"},
        {"kind": "name", "value": "项目组", "evidence": "群名改成项目组"},
        {"kind": "resolve_pending", "requirement": identifier, "mode": "complete", "actionIndices": [2],
         "evidence": "第一条全部补齐"}]}))
    edit, mode = compile_operations(proposal, current, [prior], service.resolver)
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == "项目组" and saved.pending_requirements == []
    assert {person.directory_id for person in saved.participants} == {person.directory_id for person in prior.participants}


def test_linked_keep_only_checks_exact_actual_roster(setup):
    service, context, _ = setup
    prior = seed_failure(service, context, source="只保留韩舟")
    prior = service.apply(replace(context, text="加上何嘉", message_id="another-member"),
        ParticipantEdit(action="edit", add_references=["何嘉"]), expected_revision=prior.revision, draft_id=prior.id)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="只保留韩舟，第一条全部补齐", message_id="keep-list-recovery")
    edit, mode = propose(service, current, prior, [op("members", "只保留韩舟", target="human", mode="keep", value=["韩舟"]),
        op("resolve_pending", "第一条全部补齐", mode="complete", value=[identifier, 1])])
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert {person.directory_id for person in saved.participants} == {"owner", "supply"}
    assert saved.pending_requirements == []


def test_simple_edit_with_pending_reaches_model_for_explicit_completion(setup, monkeypatch):
    service, context, _ = setup
    prior = seed_failure(service, context, source="拉上何嘉")
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="拉上何嘉", message_id="simple-pending-edit")
    deterministic, complete = service.parse(current, prior)
    assert complete and deterministic.action == "edit"
    calls = []
    async def model(payload, **kwargs):
        calls.append(payload)
        return kwargs["parse_output"](json.dumps({"route": "related", "draft": 1, "ask": None, "ops": [
            op("members", current.text, target="human", mode="add", value=["何嘉"]),
            op("resolve_pending", current.text, mode="complete", value=[identifier, 1])]})), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    edit, mode = asyncio.run(service.interpret(current, prior))
    assert len(calls) == 1 and edit.pending_resolutions
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.pending_requirements == [] and "finance" in {p.directory_id for p in saved.participants}


def test_readonly_fastpath_with_pending_does_not_force_model(setup, monkeypatch):
    service, context, _ = setup
    prior = seed_failure(service, context)
    current = replace(context, text="看看名单", message_id="readonly-existing-pending")
    async def forbidden(*args, **kwargs):
        raise AssertionError("readonly shortcut must not gain a model call")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", forbidden)
    edit, mode = asyncio.run(service.interpret(current, prior))
    assert mode == "deterministic" and edit.action == "query"
