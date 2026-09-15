"""Quantity execution invariants: no implicit cross-field repair on any entry."""
import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context
from test_participant_operation_iteration import op


PAIRS = [("agent", "Agent", "max_agents", "target_agents"),
         ("human", "真人", "max_humans", "target_humans"),
         ("total", "总成员", "max_total_members", "target_total_members")]


def seeded(tmp_path, maximum="max_agents", target="target_agents", cap=4, goal=4):
    context, _, _ = fixture_context(dict(id="quantity-boundary", text="建群分析技术趋势", fixture="start"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "quantity-boundary.sqlite3"))
    draft = service.apply(context, ParticipantEdit(action="start", purpose="分析技术趋势",
        **{maximum: cap, target: goal}))
    return service, context, draft


def assert_business_unchanged(before, after):
    for field in ("purpose", "display_name", "references", "participants", "agent_policy", "max_agents",
                  "max_agents_source", "max_humans", "max_total_members", "target_agents", "target_humans",
                  "target_total_members", "agent_target_policy", "agent_target_history", "selected_agent_ids",
                  "selected_agent_recommendation_id", "agent_recommendation", "external_group_id"):
        assert getattr(after, field) == getattr(before, field), field


@pytest.mark.parametrize("subject,label,maximum,target", PAIRS)
def test_unaudited_api_lower_cap_is_rejected_without_erasing_target(tmp_path, subject, label, maximum, target):
    service, context, prior = seeded(tmp_path, maximum, target)
    current = replace(context, text=f"{label}上限两个", message_id="lower-cap")
    edit = ParticipantEdit(action="edit", **{maximum: 2})
    original = edit.model_dump()
    result = service.apply(current, edit, expected_revision=prior.revision)
    assert edit.model_dump() == original
    saved = service.repository.load(context)
    assert_business_unchanged(prior, saved)
    assert_business_unchanged(prior, result)
    assert result.status == "needs_input"
    assert result.routing_trace["stateConflict"] is True
    assert result.routing_trace["quantityStateRejectedEdit"] == {maximum: 2}
    assert result.routing_trace.get("decisionAudit") is None
    assert result.routing_trace["operations"] == []


@pytest.mark.parametrize("subject,label,maximum,target", PAIRS)
def test_rejected_quantity_rolls_back_other_declared_fields_and_confirmation(tmp_path, subject, label, maximum, target):
    service, context, prior = seeded(tmp_path, maximum, target)
    registrations = []
    service.registrar = lambda item: registrations.append(item) or "must-not-create"
    current = replace(context, text=f"群名改为新名字，{label}上限两个，确认建群", message_id="mixed-cap")
    result = service.apply(current, ParticipantEdit(action="edit", display_name="新名字", confirm_after_edit=True,
        **{maximum: 2}), expected_revision=prior.revision)
    assert_business_unchanged(prior, service.repository.load(context))
    assert result.routing_trace["quantityStateRejectedEditHasOtherChanges"] is True
    assert result.routing_trace["operations"] == []
    assert not registrations


def test_deterministic_quantity_shortcut_uses_same_transaction_boundary(tmp_path):
    service, context, prior = seeded(tmp_path)
    current = replace(context, text="Agent上限改为两个", message_id="fast-lower-cap")
    edit, complete = service.parse(current, prior)
    assert complete and edit.max_agents == 2 and not edit.semantic_metrics.get("decisionAudit")
    result = service.apply(current, edit, expected_revision=prior.revision)
    assert_business_unchanged(prior, service.repository.load(context))
    assert result.routing_trace["stateConflict"] is True


@pytest.mark.parametrize("subject,label,maximum,target", PAIRS)
def test_declared_target_withdrawal_and_lower_cap_commit_together(tmp_path, subject, label, maximum, target):
    service, context, prior = seeded(tmp_path, maximum, target)
    current = replace(context, text=f"取消{label}精确目标，{label}上限两个", message_id="clear-and-cap")
    result = service.apply(current, ParticipantEdit(action="edit", clear_limits=[target], **{maximum: 2}),
        expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert saved == result and getattr(saved, target) is None and getattr(saved, maximum) == 2
    assert saved.purpose == prior.purpose and saved.references == prior.references


@pytest.mark.parametrize("subject,label,maximum,target", PAIRS)
def test_clear_only_ceiling_preserves_target_and_other_fields(tmp_path, subject, label, maximum, target):
    service, context, prior = seeded(tmp_path, maximum, target)
    current = replace(context, text=f"取消{label}上限，目标不变", message_id="clear-max")
    result = service.apply(current, ParticipantEdit(action="edit", clear_limits=[maximum]),
        expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert saved == result and getattr(saved, target) == 4
    assert getattr(saved, maximum) == (8 if subject == "agent" else None)
    if subject == "agent":
        assert saved.max_agents_source == "default" and saved.agent_target_policy == prior.agent_target_policy


def test_current_persistence_state_is_rechecked_even_without_optional_cas(tmp_path):
    service, context, prior = seeded(tmp_path, cap=4, goal=2)
    current = replace(context, text="Agent总共四个", message_id="delayed-model")
    operations = [op("count", current.text, target="agent", mode="exact", value=4)]
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=operations),
        current, [prior], service.resolver)
    assert edit.action == "edit"
    original = deepcopy(edit.model_dump())
    moved = service.apply(replace(context, text="Agent上限两个", message_id="new-cap"),
        ParticipantEdit(action="edit", max_agents=2), expected_revision=prior.revision)
    result = service.apply(current, edit, mode)
    assert edit.model_dump() == original
    assert_business_unchanged(moved, service.repository.load(context))
    audit = result.routing_trace["decisionAudit"]
    assert audit["proposedOperations"] == operations and audit["effectiveOperations"] == []
    assert audit["outcome"] == "rejected" and result.routing_trace["operations"] == []
    assert result.routing_trace["quantityConflict"] == {"target": "target_agents", "goal": 4, "cap": 2}


def test_stale_cas_is_not_downgraded_to_quantity_clarification(tmp_path):
    service, context, prior = seeded(tmp_path)
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(replace(context, text="Agent上限两个", message_id="stale-cap"),
            ParticipantEdit(action="edit", max_agents=2), expected_revision=prior.revision - 1)
    assert service.repository.load(context) == prior


@pytest.mark.parametrize("subject,label,maximum,target", PAIRS)
def test_new_draft_conflict_does_not_store_conflicting_business_fields(tmp_path, subject, label, maximum, target):
    context, _, _ = fixture_context(dict(id="first-conflict", text=f"建群，{label}上限两个，目标四个", fixture="start"))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "initial-conflict.sqlite3"))
    result = service.apply(context, ParticipantEdit(action="start", display_name="must-not-save", **{maximum: 2, target: 4}))
    assert getattr(result, target) is None and result.display_name != "must-not-save"
    assert result.routing_trace["stateConflict"] is True and not result.external_group_id


def test_start_new_draft_does_not_borrow_previous_cap(tmp_path):
    service, context, prior = seeded(tmp_path, cap=2, goal=2)
    result = service.apply(replace(context, text="另外建群，Agent总共四个", message_id="new-request"),
        ParticipantEdit(action="start", purpose="新目的", target_agents=4))
    assert result.id != prior.id and result.target_agents == 4 and result.agent_limit == 8
    assert result.max_agents_source == "default"


@pytest.mark.parametrize("action", ["query", "pause", "cancel"])
def test_readonly_or_exit_is_not_blocked_by_legacy_invalid_counts(tmp_path, action):
    service, context, prior = seeded(tmp_path)
    def legacy_state(draft):
        draft.max_agents = 2
        return draft
    legacy = service.repository.mutate(replace(context, message_id="legacy-invalid"), legacy_state)
    result = service.apply(replace(context, message_id="exit-invalid", text="看看名单"),
        ParticipantEdit(action=action), expected_revision=legacy.revision)
    assert result.target_agents == 4 and result.max_agents == 2
    if action == "query":
        assert service.repository.load(context) == legacy
    else:
        assert result.status == "cancelled" if action == "cancel" else result.dialogue_state == "paused"


def test_conflicting_quantity_does_not_call_recommender_or_rewrite_edit(tmp_path):
    service, context, prior = seeded(tmp_path)
    class Resolver:
        async def recommend(self, *args, **kwargs):
            pytest.fail("conflicting quantities must be clarified before recommendation")
    service.agent_resolver = Resolver()
    edit = ParticipantEdit(action="edit", max_agents=2, refresh_agents=True)
    original = edit.model_dump()
    assert asyncio.run(service.prepare_agent_recommendation(context, prior, edit)) is None
    assert edit.model_dump() == original


def test_recommendation_clear_cap_projects_system_limit_without_dropping_target(tmp_path):
    service, context, prior = seeded(tmp_path, cap=4, goal=4)
    calls = []
    class Resolver:
        async def recommend(self, context, purpose, maximum, **kwargs):
            calls.append((maximum, kwargs.get("target_count")))
    service.agent_resolver = Resolver()
    edit = ParticipantEdit(action="edit", clear_limits=["max_agents"], refresh_agents=True)
    asyncio.run(service.prepare_agent_recommendation(context, prior, edit))
    assert calls == [(8, 4)]


def test_recommendation_clear_target_honors_existing_explicit_limit(tmp_path):
    service, context, prior = seeded(tmp_path, cap=4, goal=4)
    calls = []
    class Resolver:
        async def recommend(self, context, purpose, maximum, **kwargs):
            calls.append((maximum, kwargs.get("target_count")))
    service.agent_resolver = Resolver()
    edit = ParticipantEdit(action="edit", clear_limits=["target_agents"], max_agents=2, refresh_agents=True)
    asyncio.run(service.prepare_agent_recommendation(context, prior, edit))
    assert calls == [(2, None)]


@pytest.mark.parametrize("cleared", ["max_agents", "target_agents", "max_humans", "target_humans",
                                     "max_total_members", "target_total_members", "display_name", "unknown"])
def test_ambiguous_or_unknown_clear_fields_cannot_bypass_quantity_projection(tmp_path, cleared):
    service, context, prior = seeded(tmp_path)
    values = {cleared: 2} if cleared.startswith(("max_", "target_")) else {}
    edit = ParticipantEdit(action="edit", clear_limits=[cleared], **values)
    with pytest.raises(ValueError, match="participant_quantity_edit_conflict"):
        service.apply(replace(context, message_id="ambiguous-clear"), edit, expected_revision=prior.revision)
    assert service.repository.load(context) == prior


def test_field_protection_rejection_keeps_original_model_audit(tmp_path):
    service, context, prior = seeded(tmp_path)
    original_ops = [op("set", "群名改为新名字", target="name", value="新名字")]
    audit = {"proposedRoute": "related", "proposedAsk": None, "proposedOperations": original_ops,
             "effectiveOperations": deepcopy(original_ops), "outcome": "validated"}
    edit = ParticipantEdit(action="edit", display_name="新名字", semantic_operations=original_ops,
                           semantic_metrics={"decisionAudit": audit})
    original = deepcopy(edit.model_dump())
    result = service.apply(replace(context, text="群名保持不变", message_id="field-guard"), edit,
        expected_revision=prior.revision)
    assert_business_unchanged(prior, service.repository.load(context))
    assert edit.model_dump() == original
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original_ops
    assert result.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert result.routing_trace["decisionAudit"]["outcome"] == "rejected"


def test_explicit_target_withdrawal_does_not_let_card_edit_relax_hard_cap(tmp_path, monkeypatch):
    # Corrected positive setup for the hard-cap mechanism: clearing an old goal
    # is explicit, not an implicit effect of lowering a ceiling.
    from test_participant_agent_target_policy import with_two_agents
    from test_participant_member_editor import edit as card_edit
    core, context, prior = with_two_agents(tmp_path, monkeypatch)
    service = core.participant_formation_service
    current = replace(context, text="取消Agent精确目标，Agent上限一个", message_id="explicit-lower-cap")
    changed = service.apply(current, ParticipantEdit(action="edit", max_agents=1, clear_limits=["target_agents"]),
                            expected_revision=prior.revision, draft_id=prior.id)
    assert changed.max_agents == 1 and changed.target_agents is None and changed.selected_agent_ids == prior.selected_agent_ids
    after_card = card_edit(service, context, changed, add=[{"kind": "human", "id": "qa"}])
    assert after_card.max_agents == 1 and after_card.target_agents is None
    result = service.apply(replace(context, text="确认建群", message_id="confirm-below-cap"),
        ParticipantEdit(action="confirm"), expected_revision=after_card.revision, draft_id=after_card.id)
    assert result.status == "needs_input" and not result.group_key
    assert any("上限" in issue for issue in result.issues)


def test_quantity_conflict_confirmation_does_not_invent_a_new_request(tmp_path):
    service, context, prior = seeded(tmp_path)
    def legacy_invalid(draft):
        draft.max_agents = 2
        draft.pending_requirements = [{"id": "existing", "text": "保留的原要求", "reason": "count"}]
        return draft
    legacy = service.repository.mutate(replace(context, message_id="invalid-with-pending"), legacy_invalid)
    result = service.apply(replace(context, text="确认建群", message_id="blocked-confirm"),
        ParticipantEdit(action="confirm"), expected_revision=legacy.revision)
    assert service.repository.load(context) == legacy
    assert result.pending_requirements == legacy.pending_requirements and result.status == "needs_input"
    assert result.routing_trace["quantityStateRejectedEdit"] == {}
    assert result.routing_trace["quantityStateRejectedEditHasOtherChanges"] is True


@pytest.mark.parametrize("text", ["取消Agent上限", "解除Agent上限", "撤回Agent上限", "撤销Agent上限",
    "Agent上限取消", "取消真人上限", "撤回总成员上限", "不要取消Agent上限",
    "如果取消Agent上限呢", "同事说取消Agent上限", "取消Agent上限，群名改为开发组"])
def test_quantity_withdrawal_is_not_a_presence_only_agent_request(tmp_path, text):
    service, context, prior = seeded(tmp_path)
    edit, complete = service.parse(replace(context, text=text), prior)
    assert not complete
    assert edit.agent_policy is None and not edit.refresh_agents and not edit.clear_limits


def test_plain_agent_start_keeps_existing_first_request_entry(tmp_path):
    service, context, _ = seeded(tmp_path)
    edit, complete = service.parse(replace(context, text="建一个Agent协作群"), None)
    assert complete and edit.action == "start" and edit.agent_policy == "requested" and edit.refresh_agents


@pytest.mark.parametrize("valid_proposal", [True, False])
def test_clear_max_reaches_small_parser_and_cannot_become_recommendation(tmp_path, monkeypatch, valid_proposal):
    import json
    service, context, prior = seeded(tmp_path)
    current = replace(context, text="取消Agent上限", message_id="clear-cap-llm")
    calls = []
    operations = [op("count", current.text, target="agent", mode="clear_max" if valid_proposal else "exact",
                     value=None if valid_proposal else 2)]
    async def caller(payload, **kwargs):
        calls.append(payload)
        return kwargs["parse_output"](json.dumps(dict(route="related", draft=1, ask=None, ops=operations))), {}
    class Recommender:
        async def recommend(self, *args, **kwargs):
            pytest.fail("ceiling withdrawal alone must not request Agent recommendation")
    service.agent_resolver = Recommender()
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", caller)
    edit, mode = asyncio.run(service.interpret(current, prior))
    assert len(calls) == 1 and mode.startswith("llm")
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    assert not edit.refresh_agents and edit.agent_policy is None
    assert asyncio.run(service.prepare_agent_recommendation(current, prior, edit)) is None
    result = service.apply(current, edit, mode, expected_revision=prior.revision)
    assert result.target_agents == 4 and result.selected_agent_ids == prior.selected_agent_ids
    if valid_proposal:
        assert edit.action == "edit" and result.max_agents == 8 and result.max_agents_source == "default"
    else:
        assert edit.action == "clarify" and result.max_agents == 4 and result.max_agents_source == "explicit"
        assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
