"""GF37: resume + defer is one faithful, non-creating control batch.

Synthetic fixed proposals verify execution contracts, not model accuracy.
Every apply reads the real previous state in a disposable SQLite database.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_conversations import RecommendationStub, _seed
from scripts.evaluate_participant_operations import fixture_context


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "test")
    context, drafts, resolver = fixture_context({
        "id": "gf37-resume", "text": "继续处理原来的草稿，但暂时别正式建群", "fixture": "human",
        "draftAgeSeconds": 30, "draftOverrides": {
            "dialogueState": "paused", "nameSource": "explicit", "pendingQuestions": [],
            "pendingRequirements": [{"id": "pending-untouched", "text": "尚未解析的原有要求",
                                     "reason": "evidence", "opaque": True}],
        },
    })
    registrations = []
    def register(draft):
        registrations.append(draft.model_dump(mode="json"))
        return "mock-created-" + draft.id
    service = ParticipantFormationService(IntegrationStore(tmp_path / "resume-defer.sqlite3"),
        registrar=register, agent_resolver=RecommendationStub())
    _seed(service, context, drafts)
    return context, service, resolver, registrations


def control(mode, evidence):
    return {"op": "control", "target": None, "mode": mode, "value": None, "evidence": evidence}


def proposal(context, modes=("resume", "defer"), *, extra=()):
    return {"route": "related", "draft": 1, "ask": None,
            "ops": [control(mode, context.text) for mode in modes] + list(extra)}


def compile_current(env, payload, context=None):
    base, service, resolver, _ = env
    context = context or base
    prior = service.repository.load(context)
    original = deepcopy(payload)
    edit, mode = compile_operations(payload, context, [prior] if prior else [], resolver)
    assert payload == original
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == payload["ops"]
    return prior, edit, mode


def business_fields(draft):
    # Lifecycle metadata and a rejection's new opaque pending item are audited
    # separately; none of these persisted business fields may be changed.
    return draft.model_dump(include={"id", "display_name", "name_source", "purpose", "participants",
        "references", "agent_policy", "selected_agent_ids", "selected_agent_recommendation_id",
        "agent_request", "agent_recommendation", "max_agents", "max_agents_source", "max_humans",
        "max_total_members", "target_agents", "target_humans", "target_total_members",
        "external_group_id", "execution_mode", "group_key"})


@pytest.mark.parametrize("modes", [("resume", "defer"), ("defer", "resume")])
@pytest.mark.parametrize("dialogue", ["paused", "active"])
@pytest.mark.parametrize("pending", [True, False])
def test_complete_batch_resumes_without_creating_or_changing_business_state(env, modes, dialogue, pending):
    context, service, _, registrations = env
    seed = service.repository.load(context)
    seed.dialogue_state = dialogue
    if not pending:
        seed.pending_requirements = []
    service.repository.mutate(replace(context, message_id="configure"), lambda _: seed)
    payload = proposal(context, modes)
    prior, edit, mode = compile_current(env, payload)
    assert edit.action == "show" and edit.defer_creation and not edit.confirm_after_edit
    assert edit.semantic_operations == payload["ops"]
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["outcome"] == "validated"
    assert audit["effectiveOperations"] == payload["ops"]
    assert audit["noEffectOperationIndices"] == []
    service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert current.dialogue_state == "active"
    assert current.last_related_at >= prior.last_related_at
    assert business_fields(current) == business_fields(prior)
    assert current.pending_requirements == prior.pending_requirements
    assert current.pending_questions == prior.pending_questions
    assert current.revision == prior.revision  # Existing show contract, not a hidden edit.
    assert current.status == prior.status
    assert current.routing_trace["operations"] == payload["ops"]
    assert current.routing_trace["decisionAudit"] == audit
    assert len(service.repository.list_drafts(context)) == 1 and registrations == []

    # A subsequent real query consumes this persisted state, not a gold reset.
    query_context = replace(context, message_id="query-after-resume", text="现在草稿怎么样")
    query_payload = {"route": "related", "draft": 1, "ask": None, "ops": [{
        "op": "query", "target": None, "mode": "status", "value": None, "evidence": query_context.text}]}
    before_query, query_edit, query_mode = compile_current(env, query_payload, query_context)
    service.apply(query_context, query_edit, query_mode, draft_id=prior.id, expected_revision=prior.revision)
    assert service.repository.load(context, prior.id).model_dump() == before_query.model_dump()
    assert registrations == []


def test_structured_show_defer_keeps_the_same_explicit_control_contract(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    edit = ParticipantEdit(action="show", defer_creation=True, target_draft_id=prior.id)
    original = edit.model_dump()
    service.apply(context, edit, "structured_api", draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert edit.model_dump() == original
    assert current.dialogue_state == "active" and current.pending_requirements == prior.pending_requirements
    assert business_fields(current) == business_fields(prior) and registrations == []


@pytest.mark.parametrize("text", ["继续处理原来的草稿，但暂时别正式建群", "别恢复了，继续暂停"])
def test_model_semantics_are_not_reinterpreted_even_when_wrong(env, text):
    context, service, _, registrations = env
    context = replace(context, text=text)
    payload = proposal(context)
    prior, edit, mode = compile_current(env, payload, context)
    assert edit.action == "show" and edit.defer_creation
    service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert service.repository.load(context, prior.id).dialogue_state == "active"
    assert registrations == []
    # The second fixture is intentionally a wrong semantic proposal. Passing
    # verifies fidelity, never that the user asked to resume.


@pytest.mark.parametrize("modes", [
    ("create", "defer"), ("defer", "create"), ("pause", "defer"), ("start", "defer"),
    ("cancel", "defer"), ("resume", "resume", "defer"), ("resume", "defer", "defer"),
    ("resume", "defer", "create"),
])
def test_incompatible_control_batch_rejects_atomically_without_name_prefix_execution(env, modes):
    context, service, _, registrations = env
    context = replace(context, text="改名为新名字，继续处理，但暂时别正式建群")
    rename = {"op": "set", "target": "name", "mode": None, "value": "新名字", "evidence": context.text}
    payload = proposal(context, modes)
    payload["ops"].insert(0, rename)
    prior, edit, mode = compile_current(env, payload, context)
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert edit.semantic_metrics["decisionAudit"]["outcome"] == "rejected"
    service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert business_fields(current) == business_fields(prior)
    assert current.dialogue_state == "paused" and registrations == []
    assert all(item in current.pending_requirements for item in prior.pending_requirements)


@pytest.mark.parametrize("extra", [
    {"op": "query", "target": None, "mode": "status", "value": None},
    {"op": "set", "target": "name", "mode": None, "value": "不在当前原句中的名字"},
    {"op": "members", "target": "human", "mode": "remove", "value": ["owner"]},
    {"op": "unknown", "target": None, "mode": None, "value": None},
])
def test_query_or_invalid_sibling_cannot_be_dropped_to_resume(env, extra):
    context, service, _, registrations = env
    extra = {**extra, "evidence": context.text}
    payload = proposal(context, extra=[extra])
    prior, edit, mode = compile_current(env, payload)
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert current.dialogue_state == "paused"
    assert business_fields(current) == business_fields(prior) and registrations == []


def test_no_draft_cannot_resume_or_be_created_by_defer(env):
    context, _, resolver, registrations = env
    payload = proposal(context)
    payload["draft"] = None
    edit, _ = compile_operations(payload, context, [], resolver)
    assert edit.action == "clarify" and edit.semantic_operations == []
    assert edit.semantic_metrics["rejectionCode"] == "draft" and registrations == []


def test_stale_resume_defer_rejects_without_partial_resume(env):
    context, service, _, registrations = env
    prior, edit, mode = compile_current(env, proposal(context))
    concurrent = prior.model_copy(deep=True)
    concurrent.revision += 1
    concurrent.display_name = "并发修改的名称"
    service.repository.mutate(replace(context, message_id="concurrent"), lambda _: concurrent)
    before = service.repository.load(context, prior.id).model_dump()
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert service.repository.load(context, prior.id).model_dump() == before
    assert registrations == []


@pytest.mark.parametrize("modes", [("resume", "defer"), ("defer", "resume")])
def test_explicit_valid_name_mutation_is_not_swallowed_by_resume_defer(env, modes):
    context, service, _, registrations = env
    context = replace(context, text="继续处理原来的草稿，群名叫新名字，但暂时别正式建群")
    payload = proposal(context, modes, extra=[{
        "op": "set", "target": "name", "mode": None, "value": "新名字", "evidence": context.text}])
    prior, edit, mode = compile_current(env, payload, context)
    assert edit.action == "edit" and edit.defer_creation and not edit.confirm_after_edit
    assert edit.semantic_operations == payload["ops"]
    service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert current.display_name == "新名字" and current.dialogue_state == "active"
    assert current.purpose == prior.purpose and current.references == prior.references
    assert {(p.kind, p.directory_id, p.invitation_status) for p in current.participants} == {
        (p.kind, p.directory_id, p.invitation_status) for p in prior.participants}
    assert current.pending_requirements == prior.pending_requirements and registrations == []


@pytest.mark.parametrize("edit", [
    ParticipantEdit(action="show", defer_creation=True, display_name="不可吞掉"),
    ParticipantEdit(action="show", defer_creation=True, confirm_after_edit=True),
])
def test_structured_show_defer_does_not_bypass_action_shape(env, edit):
    context, service, _, registrations = env
    before = service.repository.load(context)
    with pytest.raises(ValueError, match="participant_edit_protocol_conflict"):
        service.apply(context, edit, "structured_api", draft_id=before.id, expected_revision=before.revision)
    assert service.repository.load(context, before.id).model_dump() == before.model_dump()
    assert registrations == []


@pytest.mark.parametrize("state", ["missing", "created", "cancelled", "blocked"])
def test_structured_show_defer_requires_an_existing_unfinished_draft(env, state):
    context, service, _, registrations = env
    if state == "missing":
        context = replace(context, origin_group_key="isolated-empty-group")
        before = None
    else:
        before = service.repository.load(context)
        before.status = state
        service.repository.mutate(replace(context, message_id="close-draft"), lambda _: before)
    snapshot = before.model_dump() if before else None
    edit = ParticipantEdit(action="show", defer_creation=True, target_draft_id=before.id if before else None)
    with pytest.raises(ValueError, match="draft_not_resumable"):
        service.apply(context, edit, "structured_api", draft_id=before.id if before else None)
    current = service.repository.load(context)
    assert (current.model_dump() if current else None) == snapshot
    assert len(service.repository.list_drafts(context)) == (1 if before else 0)
    assert registrations == []


@pytest.mark.parametrize("state", ["created", "cancelled", "blocked"])
@pytest.mark.parametrize("supply_revision", [True, False])
def test_resume_defer_edit_rechecks_terminal_state_even_without_a_revision_change(env, state, supply_revision):
    context, service, _, registrations = env
    context = replace(context, text="继续原草稿，群名叫新名字，但不要正式建群")
    payload = proposal(context, extra=[{
        "op": "set", "target": "name", "mode": None, "value": "新名字", "evidence": context.text}])
    prior, edit, mode = compile_current(env, payload, context)
    assert edit.action == "edit" and edit.defer_creation
    original_edit = edit.model_dump()
    terminal = prior.model_copy(deep=True)
    terminal.status = state
    # A state transition must be checked in the transaction itself, including
    # an adapter that did not increment revision or omitted optional CAS.
    service.repository.mutate(replace(context, message_id="terminal-with-same-revision"), lambda _: terminal)
    snapshot = service.repository.load(context, prior.id).model_dump()
    with pytest.raises(ValueError, match="draft_not_resumable"):
        service.apply(context, edit, mode, draft_id=prior.id,
            expected_revision=prior.revision if supply_revision else None)
    assert service.repository.load(context, prior.id).model_dump() == snapshot
    assert edit.model_dump() == original_edit and registrations == []


def test_resume_defer_edit_cannot_create_when_structured_caller_has_no_prior(env):
    context, service, _, registrations = env
    context = replace(context, text="继续原草稿，群名叫新名字，但不要正式建群")
    payload = proposal(context, extra=[{
        "op": "set", "target": "name", "mode": None, "value": "新名字", "evidence": context.text}])
    prior, edit, mode = compile_current(env, payload, context)
    assert edit.action == "edit" and edit.defer_creation
    original_edit = edit.model_dump()
    empty_context = replace(context, origin_group_key="empty-structured-call")
    with pytest.raises(ValueError, match="draft_not_resumable"):
        service.apply(empty_context, edit, mode)
    assert service.repository.list_drafts(empty_context) == []
    assert service.repository.load(context, prior.id).model_dump() == prior.model_dump()
    assert edit.model_dump() == original_edit and registrations == []
