"""GF38: actual registration requires an authenticated card command.

Synthetic proposals test execution policy, not natural-language accuracy.
The actual preceding state lives in a disposable SQLite database throughout.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_creation_policy import CARD_CONFIRMATION_NOTICE
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_conversations import RecommendationStub, _seed
from scripts.evaluate_participant_operations import fixture_context


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "test")
    context, drafts, resolver = fixture_context({
        "id": "gf38-text", "text": "确认建群", "fixture": "human",
        "draftAgeSeconds": 10,
        "draftOverrides": {"status": "ready", "nameSource": "explicit", "pendingQuestions": []},
    })
    registrations = []
    def register(draft):
        registrations.append(draft.model_dump(mode="json"))
        return "mock-group-" + draft.id
    service = ParticipantFormationService(IntegrationStore(tmp_path / "card-only.sqlite3"),
        registrar=register, agent_resolver=RecommendationStub())
    _seed(service, context, drafts)
    return context, service, resolver, registrations


def control(mode="create", evidence="确认建群"):
    return {"op": "control", "target": None, "mode": mode, "value": None, "evidence": evidence}


def compile_current(env, text, operations):
    context, service, resolver, _ = env
    context = replace(context, text=text)
    prior = service.repository.load(context)
    payload = {"route": "related", "draft": 1, "ask": None, "ops": operations}
    original = deepcopy(payload)
    edit, mode = compile_operations(payload, context, [prior], resolver)
    assert original == payload
    return context, prior, edit, mode


@pytest.mark.parametrize("mode", ["deterministic", "llm", "llm_typed", "card", "card_confirmation", "structured_api"])
def test_every_untrusted_apply_mode_only_returns_a_readonly_card_handoff(env, mode):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    before = prior.model_dump()
    edit = ParticipantEdit(action="confirm", semantic_metrics={
        "trustedCardClick": True, "source": "card", "creationAuthorized": True,
        "creationGate": {"authorized": True, "authorizationSource": "card_callback"},
    })
    context = replace(context, external_context={"trustedCardClick": True, "cardConfirmation": True})
    original = edit.model_dump()
    response = service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert edit.model_dump() == original
    assert response.operation_notice == CARD_CONFIRMATION_NOTICE
    assert response.routing_trace["creationGate"]["status"] == "awaiting_card_confirmation"
    assert response.routing_trace["creationGate"]["authorized"] is False
    assert response.routing_trace["executionAudit"]["executedOperations"] == []
    assert response.routing_trace["executionAudit"]["executedActions"] == []
    assert service.repository.load(context).model_dump() == before
    assert service.repository.load_receipt(context, context.message_id) is None
    assert registrations == []


def test_raw_create_proposal_and_compiler_audit_are_preserved_not_counted_as_execution(env):
    context, prior, edit, mode = compile_current(env, "确认建群", [control()])
    service, registrations = env[1], env[3]
    original = edit.model_dump()
    response = service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert edit.model_dump() == original
    assert response.routing_trace["decisionAudit"] == edit.semantic_metrics["decisionAudit"]
    assert response.routing_trace["operations"] == [control()]
    assert response.routing_trace["executionAudit"]["deferredOperations"] == [control()]
    assert response.routing_trace["executionAudit"]["approvedOperations"] == []
    assert registrations == []


@pytest.mark.parametrize("text", ["确认建群", "我没让你建群，先看下方案"])
def test_even_wrong_semantic_create_cannot_register_and_is_not_relabelled_as_correct(env, text):
    operation = control(evidence=text)
    context, prior, edit, mode = compile_current(env, text, [operation])
    assert edit.action == "confirm"  # Semantic correctness is assessed elsewhere.
    response = env[1].apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert response.routing_trace["decisionAudit"]["proposedOperations"] == [operation]
    assert response.operation_notice == CARD_CONFIRMATION_NOTICE
    assert env[3] == []


def test_valid_rename_and_create_saves_preparation_and_requires_new_card_revision(env):
    text = "群名改成发布协作群，然后确认建群"
    rename = {"op": "set", "target": "name", "mode": None, "value": "发布协作群", "evidence": text}
    creation = control(evidence=text)
    context, prior, edit, mode = compile_current(env, text, [rename, creation])
    service, registrations = env[1], env[3]
    original = edit.model_dump()
    assert edit.action == "edit" and edit.confirm_after_edit
    response = service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context, prior.id)
    assert current.display_name == "发布协作群" and current.purpose == prior.purpose
    assert current.revision == prior.revision + 1 and current.status == "ready"
    assert current.external_group_id is None and registrations == []
    assert current.routing_trace["executionAudit"]["executedOperations"] == [rename]
    assert current.routing_trace["executionAudit"]["deferredOperations"] == [creation]
    assert current.routing_trace["decisionAudit"] == original["semantic_metrics"]["decisionAudit"]
    assert CARD_CONFIRMATION_NOTICE in response.operation_notice
    assert edit.model_dump() == original
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="old-card")
    clicked = service.confirm_from_card(context, draft_id=current.id,
        expected_revision=current.revision, operation_id="new-card")
    assert clicked.status == "created" and clicked.group_key
    assert len(registrations) == 1
    assert registrations[0]["display_name"] == "发布协作群"
    assert registrations[0]["routing_trace"]["executionAudit"]["executedActions"] == []
    assert clicked.routing_trace["executionAudit"]["executedActions"] == ["create"]
    persisted_created = service.repository.load(context, current.id)
    assert persisted_created.group_key == clicked.group_key
    assert persisted_created.routing_trace["executionAudit"]["executedActions"] == ["create"]


def test_selection_plus_create_preserves_selected_agents_then_card_registers_exact_roster(env):
    context, service, resolver, registrations = env
    _, drafts, _ = fixture_context({"id": "agent-seed", "text": "初始化", "fixture": "agent",
        "draftOverrides": {"status": "needs_input"}})
    service.repository.mutate(replace(context, message_id="agent-seed"), lambda _: drafts[0])
    text = "选第二套，然后建群"
    select = {"op": "select", "target": "agent", "mode": None, "value": 2, "evidence": text}
    context, prior, edit, mode = compile_current(env, text, [select, control(evidence=text)])
    assert edit.action == "edit" and edit.confirm_after_edit
    response = service.apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    current = service.repository.load(context)
    assert current.selected_agent_ids == ["data"] and registrations == []
    assert current.status == "ready" and CARD_CONFIRMATION_NOTICE in response.operation_notice
    service.confirm_from_card(context, draft_id=current.id, expected_revision=current.revision, operation_id="select-click")
    assert [p["directory_id"] for p in registrations[0]["participants"] if p["kind"] == "agent"] == ["data"]


def test_illegal_sibling_operations_are_atomic_not_partial_card_preparation(env):
    text = "改名后先别建，但马上创建"
    ops = [{"op": "set", "target": "name", "mode": None, "value": "不应落库", "evidence": text},
        control("defer", text), control("create", text)]
    context, prior, edit, mode = compile_current(env, text, ops)
    assert edit.action == "clarify" and edit.semantic_operations == []
    response = env[1].apply(context, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    persisted = env[1].repository.load(context)
    assert persisted.display_name == prior.display_name
    assert response.routing_trace.get("creationGate") is None
    assert response.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert env[3] == []


@pytest.mark.parametrize("edit", [
    ParticipantEdit(action="confirm", display_name="不应落库"),
    ParticipantEdit(action="edit", display_name="不应落库", confirm_after_edit=True, defer_creation=True),
    ParticipantEdit(action="edit", display_name="不应落库", confirm_after_edit=True, query_after_edit=True),
])
def test_invalid_structured_sibling_fields_still_reject_atomically(env, edit):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="participant_edit_protocol_conflict"):
        service.apply(context, edit, draft_id=prior.id, expected_revision=prior.revision)
    assert service.repository.load(context).model_dump() == prior.model_dump()
    assert registrations == []


def test_nonexistent_selection_does_not_commit_rename_prefix(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="participant_agent_proposal_not_found"):
        service.apply(context, ParticipantEdit(action="edit", display_name="不应落库",
            selected_agent_proposal=5, confirm_after_edit=True), draft_id=prior.id,
            expected_revision=prior.revision)
    assert service.repository.load(context).model_dump() == prior.model_dump()
    assert registrations == []


@pytest.mark.parametrize("field,value", [("tenant_id", "other"), ("platform", "other"),
    ("origin_group_key", "other"), ("requester_id", "other")])
def test_card_cannot_borrow_another_actor_or_source_draft(env, field, value):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="draft_not_found"):
        service.confirm_from_card(replace(context, **{field: value}), draft_id=prior.id,
            expected_revision=prior.revision, operation_id="cross-scope")
    assert service.repository.load(context).model_dump() == prior.model_dump()
    assert registrations == []


@pytest.mark.parametrize("expected_revision", [None, True, 0, -1, "3"])
def test_card_requires_exact_typed_display_revision(env, expected_revision):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="draft_revision_required"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=expected_revision, operation_id="typed-version")
    assert registrations == []


@pytest.mark.parametrize("operation_id", [None, "", "  ", "x" * 129])
def test_card_requires_bounded_nonempty_idempotency_id(env, operation_id):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="card_operation_id_required"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id=operation_id)
    assert registrations == []


@pytest.mark.parametrize("status", ["created", "cancelled", "blocked"])
def test_new_card_operation_never_revives_terminal_draft(env, status):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    prior.status = status
    service.repository.mutate(replace(context, message_id="terminal"), lambda _: prior)
    with pytest.raises(ValueError, match="draft_not_confirmable"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="terminal-click")
    assert registrations == []


def test_card_retries_are_bound_to_original_payload_and_deterministic_registration_id(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    first = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="same-click")
    second = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="same-click")
    assert first.external_group_id == second.external_group_id
    assert first.group_key == second.group_key
    assert len({item["external_group_id"] for item in registrations}) == 1
    assert service.repository.load(context).revision == first.revision
    for draft_id, revision in [(prior.id, prior.revision + 1), ("different", prior.revision)]:
        with pytest.raises(ValueError, match="card_confirmation_idempotency_conflict"):
            service.confirm_from_card(context, draft_id=draft_id,
                expected_revision=revision, operation_id="same-click")
    assert len(registrations) == 1  # A completed durable result is returned without another call.


def test_ordinary_apply_cannot_replay_a_created_receipt_into_a_new_registrar_attempt(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="one-click")
    replay = replace(context, message_id="participant-card-confirm:one-click")
    service.apply(replay, ParticipantEdit(action="edit"), mode="card_confirmation", draft_id=prior.id)
    assert len(registrations) == 1


def test_pending_requirements_block_card_and_language_confirm_does_not_clear_them(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    prior.pending_requirements = [{"id": "unresolved-requirement", "text": "原有未处理要求", "opaque": True}]
    prior.status = "needs_input"
    service.repository.mutate(replace(context, message_id="pending-seed"), lambda _: prior)
    response = service.apply(context, ParticipantEdit(action="confirm"), draft_id=prior.id)
    assert CARD_CONFIRMATION_NOTICE == response.operation_notice
    current = service.repository.load(context)
    assert current.pending_requirements == prior.pending_requirements
    result = service.confirm_from_card(context, draft_id=current.id,
        expected_revision=current.revision, operation_id="pending-click")
    assert result.status == "needs_input" and result.pending_requirements == prior.pending_requirements
    assert result.routing_trace["executionAudit"]["executedActions"] == []
    assert registrations == []


def test_current_roster_is_rechecked_on_click_and_changes_require_new_card(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    changed = replace(context, group_members=tuple(p for p in context.group_members if p["id"] != "cha"))
    response = service.confirm_from_card(changed, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="roster-change")
    assert response.status == "needs_input" and response.unresolved
    assert response.routing_trace["executionAudit"]["executedActions"] == []
    assert registrations == []


def test_nonhuman_and_reset_callback_never_register(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    with pytest.raises(ValueError, match="card_confirmation_human_required"):
        service.confirm_from_card(replace(context, requester_type="agent"), draft_id=prior.id,
            expected_revision=prior.revision, operation_id="agent-click")
    service.repository.reset_group(context.origin_group_key)
    with pytest.raises(ValueError, match="participant_group_reset"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="old-generation")
    assert registrations == []


def test_absent_draft_language_create_does_not_create_an_empty_draft(env):
    context, service, _, registrations = env
    empty = replace(context, origin_group_key="no-draft")
    with pytest.raises(ValueError, match="draft_not_found"):
        service.apply(empty, ParticipantEdit(action="confirm"))
    assert service.repository.list_drafts(empty) == [] and registrations == []


@pytest.mark.parametrize("action", ["edit", "query"])
def test_semantic_metrics_cannot_forge_execution_evidence_even_without_create(env, action):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    metadata = {"creationGate": {"authorized": True, "status": "created"},
        "executionAudit": {"executedActions": ["create"]}}
    edit = ParticipantEdit(action=action, semantic_metrics=deepcopy(metadata))
    response = service.apply(context, edit, draft_id=prior.id, expected_revision=prior.revision)
    assert edit.semantic_metrics == metadata
    assert "creationGate" not in response.routing_trace and "executionAudit" not in response.routing_trace
    assert response.routing_trace["untrustedCreationMetadata"] == metadata
    assert registrations == []


def test_registration_failure_is_pending_not_fabricated_executed_and_same_card_can_recover(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    real_register = service.registrar
    def failing_register(_draft):
        raise RuntimeError("synthetic registrar unavailable")
    service.registrar = failing_register
    with pytest.raises(RuntimeError, match="synthetic registrar unavailable"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="recover-click")
    pending = service.repository.load_receipt(context, "participant-card-confirm:recover-click")
    assert pending.routing_trace["executionAudit"]["outcome"] == "registration_pending"
    assert pending.routing_trace["executionAudit"]["executedActions"] == []
    service.registrar = real_register
    result = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="recover-click")
    assert len(registrations) == 1
    assert result.routing_trace["executionAudit"]["executedActions"] == ["create"]
    persisted = service.repository.load(context, prior.id)
    receipt = service.repository.load_receipt(context, "participant-card-confirm:recover-click")
    assert persisted.group_key == receipt.group_key == result.group_key
    assert receipt.routing_trace["executionAudit"]["outcome"] == "created"
    service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="recover-click")
    assert len(registrations) == 1


@pytest.mark.parametrize("configuration", ["production", "disabled", "missing_registrar"])
def test_card_authority_does_not_bypass_existing_provisioning_safety(env, monkeypatch, configuration):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    if configuration == "production":
        monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    elif configuration == "disabled":
        monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "disabled")
    else:
        service.registrar = None
    result = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="provisioning-off")
    assert result.status == "blocked" and registrations == []
    assert result.routing_trace["executionAudit"]["executedActions"] == []


def test_late_registration_completion_does_not_steal_a_newer_draft_pointer(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    real_register = service.registrar
    def register_and_start_new(draft):
        key = real_register(draft)
        service.apply(replace(context, message_id="new-draft-while-registering"),
            ParticipantEdit(action="start", purpose="另一项独立筹备", display_name="新草稿"))
        return key
    service.registrar = register_and_start_new
    result = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="late-registration")
    newest = service.repository.load(context)
    completed = service.repository.load(context, prior.id)
    assert newest.id != prior.id and newest.display_name == "新草稿"
    assert completed.group_key == result.group_key and completed.status == "created"
    assert completed.routing_trace["executionAudit"]["executedActions"] == ["create"]
    service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="late-registration")
    assert len(registrations) == 1
    assert service.repository.load(context).id == newest.id


def test_reset_during_registration_cannot_resurrect_a_deleted_source_draft(env):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    real_register = service.registrar
    def register_and_reset(draft):
        key = real_register(draft)
        service.repository.reset_group(context.origin_group_key)
        return key
    service.registrar = register_and_reset
    with pytest.raises(ValueError, match="participant_group_reset"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="reset-registration")
    assert len(registrations) == 1  # External effect is observed, not rolled back or hidden.
    assert service.repository.load(context, prior.id) is None
    assert service.repository.load_receipt(context, "participant-card-confirm:reset-registration") is None


@pytest.mark.parametrize("invalid_key", [None, "", "  ", True])
def test_invalid_registrar_result_does_not_publish_an_executed_success(env, invalid_key):
    context, service, _, registrations = env
    prior = service.repository.load(context)
    real_register = service.registrar
    service.registrar = lambda _: invalid_key
    with pytest.raises(ValueError, match="participant_registration_receipt_invalid"):
        service.confirm_from_card(context, draft_id=prior.id,
            expected_revision=prior.revision, operation_id="invalid-registration-result")
    receipt = service.repository.load_receipt(context, "participant-card-confirm:invalid-registration-result")
    assert receipt.group_key is None
    assert receipt.routing_trace["executionAudit"]["executedActions"] == []
    assert receipt.routing_trace["executionAudit"]["outcome"] == "registration_pending"
    service.registrar = real_register
    result = service.confirm_from_card(context, draft_id=prior.id,
        expected_revision=prior.revision, operation_id="invalid-registration-result")
    assert result.group_key and len(registrations) == 1
