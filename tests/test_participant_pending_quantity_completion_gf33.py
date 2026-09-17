"""GF-33 typed completion checks; synthetic SQLite, no language inference/LLM."""
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_recovery import pending_items
from gmagent.group_formation.participants import ParticipantEdit
from scripts.evaluate_participant_operations import fixture_context
from test_group_formation_participants import setup
from test_participant_operation_iteration import op


def recommendation():
    return fixture_context({"id": "synthetic", "text": "synthetic", "fixture": "mixed"})[1][0].agent_recommendation


def initial(service, context):
    saved = service.apply(context, ParticipantEdit(action="start", purpose="合成数量检查", display_name="原方案",
        add_references=["韩舟"], agent_policy="requested", target_agents=4, max_agents=4),
        expected_revision=0, agent_recommendation=recommendation())
    return service.repository.load(context, saved.id)


def compile_edit(service, context, prior, operations):
    proposal = dict(route="related", draft=1, ask=None, ops=operations)
    before = deepcopy(proposal)
    edit, mode = compile_operations(proposal, context, [prior], service.resolver)
    assert proposal == before
    return edit, mode


def rejected_cap(service, context):
    prior = initial(service, context)
    current = replace(context, text="Agent上限减少到2个", message_id="initial-cap-rejection")
    edit, mode = compile_edit(service, current, prior, [op("count", current.text, target="agent", mode="max", value=2)])
    assert edit.action == "clarify" and edit.semantic_metrics["stateConflict"]
    service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    saved = service.repository.load(context, prior.id)
    assert saved.pending_requirements[0]["quantityRequirements"][0]["field"] == "max_agents"
    assert saved.max_agents == saved.target_agents == 4
    return saved


def assert_quantity_rejection(service, context, prior, saved, operations):
    actual = service.repository.load(context, prior.id)
    assert actual == saved
    metadata = {"revision", "status", "issues", "pending_questions", "pending_requirements",
                "routing_trace", "parser_mode", "source_message_ids", "operation_notice"}
    assert actual.model_dump(exclude=metadata) == prior.model_dump(exclude=metadata)
    assert actual.pending_requirements[:len(prior.pending_requirements)] == prior.pending_requirements
    assert len(actual.pending_requirements) == len(prior.pending_requirements) + 1
    assert actual.pending_requirements[-1]["opaque"] is True
    assert actual.pending_requirements[-1]["text"] == context.text
    audit = actual.routing_trace["decisionAudit"]
    assert audit["outcome"] == "rejected"
    assert audit["proposedOperations"] == operations
    assert audit["effectiveOperations"] == actual.routing_trace["operations"] == []
    assert actual.routing_trace["failureStage"] == "execution"
    assert actual.routing_trace["rejectionCode"].startswith("pending_resolution_quantity_scope_")
    assert audit["rejections"] == [{"code": actual.routing_trace["rejectionCode"], "stage": "execution"}]
    assert "本轮操作未执行" in actual.issues[0]
    return actual


def test_target_only_cannot_complete_rejected_agent_cap_and_rolls_back_entire_sqlite_batch(setup):
    service, context, registrations = setup
    prior = rejected_cap(service, context)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="Agent目标两个，群名改为新方案，全部完成", message_id="wrong-complete")
    operations = [op("count", "Agent目标两个", target="agent", mode="exact", value=2),
        op("set", "群名改为新方案", target="name", value="新方案"),
        op("resolve_pending", "全部完成", mode="complete", value=[identifier, 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    assert edit.action == "edit"
    original_proposal = deepcopy(edit.semantic_metrics["decisionAudit"]["proposedOperations"])
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    assert_quantity_rejection(service, current, prior, saved, operations)
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == original_proposal == operations
    assert edit.semantic_metrics["decisionAudit"]["outcome"] == "validated"
    replay = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                           agent_recommendation=recommendation())
    assert replay == saved and service.repository.load(context, prior.id) == saved
    assert not registrations


def test_complete_with_both_target_and_original_cap_succeeds_without_replay(setup):
    service, context, registrations = setup
    prior = rejected_cap(service, context)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="本轮目标和上限均为2，完成要求", message_id="correct-complete")
    operations = [op("count", current.text, target="agent", mode="exact", value=2),
        op("count", current.text, target="agent", mode="max", value=2),
        op("resolve_pending", current.text, mode="complete", value=[identifier, 2])]
    edit, mode = compile_edit(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    actual = service.repository.load(context, saved.id)
    assert actual.target_agents == actual.max_agents == 2 and not actual.pending_requirements
    replay = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                           agent_recommendation=recommendation())
    assert replay == saved and not registrations


@pytest.mark.parametrize("target,relation,value", [("agent", "max", 5),
    ("agent", "exact", 2), ("human", "max", 5)])
def test_model_edit_without_resolution_cannot_erase_prior_cap_request(setup, target, relation, value):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [slot("max_agents", "max", 2)])
    current = replace(context, text="本轮独立数量修改", message_id="new-cap-not-completion")
    operations = [op("count", current.text, target=target, mode=relation, value=value)]
    edit, mode = compile_edit(service, current, prior, operations)
    assert edit.action == "edit" and not edit.pending_resolutions
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    actual = service.repository.load(context, saved.id)
    assert actual.pending_requirements == prior.pending_requirements
    audit = actual.routing_trace["decisionAudit"]
    assert audit["proposedOperations"] == operations
    assert audit["effectiveOperations"] == operations
    assert not registrations


def test_same_typed_cap_restatement_completes_as_execution_bookkeeping(setup):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [slot("max_agents", "max", 2)])
    current = replace(context, text="明确Agent上限2", message_id="same-cap-restatement")
    operations = [op("count", current.text, target="agent", mode="max", value=2)]
    edit, mode = compile_edit(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    actual = service.repository.load(context, saved.id)
    assert actual.max_agents == 2 and not actual.pending_requirements
    assert actual.routing_trace["decisionAudit"]["proposedOperations"] == operations
    assert actual.routing_trace["decisionAudit"]["effectiveOperations"] == operations
    assert actual.routing_trace["operations"] == operations
    assert "pendingResolutionAudit" not in actual.routing_trace
    assert actual.routing_trace["quantityCompletionAudit"][0]["executionDerived"] is True
    assert actual.routing_trace["quantityCompletionAudit"][0]["originalRequirement"] == prior.pending_requirements[0]
    assert not registrations


@pytest.mark.parametrize("model_marked", [False, True])
@pytest.mark.parametrize("new_cap", [2, 5])
def test_direct_api_field_replacement_stays_distinct_from_legacy_model_adapter(setup, model_marked, new_cap):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [slot("max_agents", "max", 2)])
    current = replace(context, text="源文本不用于后端判断", message_id="legacy-or-api")
    edit = ParticipantEdit(action="edit", max_agents=new_cap)
    if model_marked:
        edit.semantic_metrics["proposedLegacyEdit"] = edit.model_dump()
    saved = service.apply(current, edit, "llm" if model_marked else "explicit-api",
        expected_revision=prior.revision, draft_id=prior.id)
    actual = service.repository.load(context, saved.id)
    assert actual.max_agents == new_cap
    assert actual.pending_requirements == (prior.pending_requirements if model_marked else [])
    assert not registrations


def seeded_slots(service, context, slots, *, opaque=False):
    saved = service.apply(context, ParticipantEdit(action="start", purpose="数量合成测试",
        add_references=["韩舟"], target_agents=2, max_agents=8, agent_policy="requested"),
        expected_revision=0, agent_recommendation=recommendation())
    subjects = {"max_agents": "agent", "target_agents": "agent", "max_humans": "human",
        "target_humans": "human", "max_total_members": "total", "target_total_members": "total"}
    requirement = {"id": "typed-pending", "text": "合成旧要求，不用于任何语义判断", "reason": "count",
        "messageId": "synthetic-initial-record", "quantityTargets": sorted({subjects[s["field"]] for s in slots}),
        "quantityRequirements": deepcopy(slots)}
    if opaque:
        requirement = {"id": "opaque-pending", "text": "未知历史文本", "opaque": True}
    def seed(draft):
        draft.pending_requirements = [requirement]
        return draft
    service.repository.mutate(replace(context, message_id="initial-fixture-slots"), seed, draft_id=saved.id)
    return service.repository.load(context, saved.id)


def slot(field, relation, value):
    return dict(field=field, relation=relation, value=value, evidence="任意原始片段")


@pytest.mark.parametrize("old,current", [
    (slot("max_agents", "max", 3), ("agent", "exact", 3)),
    (slot("target_agents", "exact", 3), ("agent", "max", 3)),
    (slot("max_agents", "max", 3), ("agent", "max", 4)),
    (slot("target_agents", "exact", 3), ("agent", "exact", 4)),
    (slot("max_agents", "max", 3), ("agent", "clear_max", None)),
    (slot("target_agents", "exact", 3), ("agent", "clear_target", None)),
    (slot("target_agents", "delta", 1), ("agent", "exact", 3)),
    (slot("target_agents", "delta", 1), ("agent", "delta", 2)),
    (slot("max_humans", "max", 3), ("agent", "max", 3)),
    (slot("max_agents", "clear_max", None), ("agent", "max", 8)),
    (slot("target_agents", "clear_target", None), ("agent", "clear_max", None)),
])
def test_complete_rejects_wrong_field_relation_or_value_atomically(setup, old, current):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [old])
    current_context = replace(context, text="本轮明确动作，并标记完成", message_id="typed-mismatch")
    target, relation, value = current
    operations = [op("count", current_context.text, target=target, mode=relation, value=value),
        op("resolve_pending", current_context.text, mode="complete", value=["typed-pending", 1])]
    edit, mode = compile_edit(service, current_context, prior, operations)
    assert edit.action == "edit"
    saved = service.apply(current_context, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    assert_quantity_rejection(service, current_context, prior, saved, operations)
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == operations
    assert not registrations


@pytest.mark.parametrize("old,current,field,expected", [
    (slot("max_agents", "max", 3), ("agent", "max", 3), "agent_limit", 3),
    (slot("target_agents", "exact", 3), ("agent", "exact", 3), "target_agents", 3),
    (slot("target_agents", "exact", 3), ("agent", "delta", 1), "target_agents", 3),
    (slot("target_agents", "delta", 1), ("agent", "delta", 1), "target_agents", 3),
    (slot("max_humans", "max", 3), ("human", "max", 3), "max_humans", 3),
    (slot("target_humans", "exact", 3), ("human", "delta", 1), "target_humans", 3),
    (slot("max_agents", "clear_max", None), ("agent", "clear_max", None), "agent_limit", 8),
    (slot("target_agents", "clear_target", None), ("agent", "clear_target", None), "target_agents", None),
    (slot("max_agents", "clear_max", None), ("agent", "clear", None), "agent_limit", 8),
    (slot("target_agents", "clear_target", None), ("agent", "clear", None), "target_agents", None),
])
def test_matching_explicit_restated_effect_completes_typed_slot(setup, old, current, field, expected):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [old])
    current_context = replace(context, text="本轮明确动作，并标记完成", message_id="typed-match")
    target, relation, value = current
    operations = [op("count", current_context.text, target=target, mode=relation, value=value),
        op("resolve_pending", current_context.text, mode="complete", value=["typed-pending", 1])]
    edit, mode = compile_edit(service, current_context, prior, operations)
    assert edit.action == "edit"
    saved = service.apply(current_context, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    actual = service.repository.load(context, saved.id)
    assert getattr(actual, field) == expected and not actual.pending_requirements
    assert actual.routing_trace["pendingResolutionAudit"][0]["linkedOperations"] == operations[:1]
    assert not registrations


def test_partial_prerequisite_does_not_require_old_cap_done_and_keeps_all_slots(setup):
    service, context, registrations = setup
    prior = rejected_cap(service, context)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="先把目标改2，旧要求部分处理", message_id="partial-prerequisite")
    operations = [op("count", current.text, target="agent", mode="exact", value=2),
        op("resolve_pending", current.text, mode="partial", value=[identifier, 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    actual = service.repository.load(context, saved.id)
    assert actual.target_agents == 2 and actual.max_agents == 4
    assert actual.pending_requirements[0]["quantityRequirements"] == prior.pending_requirements[0]["quantityRequirements"]
    assert actual.pending_requirements[0]["resolutionProgress"][0]["mode"] == "partial"
    assert not registrations


@pytest.mark.parametrize("resolution", ["complete", "partial"])
def test_multi_slot_complete_requires_all_linked_but_partial_keeps_all(setup, resolution):
    service, context, registrations = setup
    slots = [slot("max_agents", "max", 3), slot("max_humans", "max", 3)]
    prior = seeded_slots(service, context, slots)
    current = replace(context, text="本轮Agent上限3，声明处理", message_id="multi-slot")
    operations = [op("count", current.text, target="agent", mode="max", value=3),
        op("resolve_pending", current.text, mode=resolution, value=["typed-pending", 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    if resolution == "complete":
        saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                              agent_recommendation=recommendation())
        assert_quantity_rejection(service, current, prior, saved, operations)
    else:
        saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                              agent_recommendation=recommendation())
        assert saved.max_agents == 3 and saved.pending_requirements[0]["quantityRequirements"] == slots
        saved = service.repository.load(context, saved.id)
        next_context = replace(context, text="重述Agent上限3与真人上限3，全部完成", message_id="partial-then-complete")
        next_ops = [op("count", next_context.text, target="agent", mode="max", value=3),
            op("count", next_context.text, target="human", mode="max", value=3),
            op("resolve_pending", next_context.text, mode="complete", value=["typed-pending", 1, 2])]
        next_edit, next_mode = compile_edit(service, next_context, saved, next_ops)
        done = service.apply(next_context, next_edit, next_mode, expected_revision=saved.revision, draft_id=saved.id,
                             agent_recommendation=recommendation())
        persisted = service.repository.load(context, done.id)
        assert persisted.max_agents == persisted.max_humans == 3 and not persisted.pending_requirements
    assert not registrations


def test_opaque_completion_does_not_gain_a_source_language_checker(setup):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [], opaque=True)
    current = replace(context, text="真人目标3，声明旧项已完成", message_id="opaque-stays-model-owned")
    operations = [op("count", current.text, target="human", mode="exact", value=3),
        op("resolve_pending", current.text, mode="complete", value=["opaque-pending", 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.target_humans == 3 and not saved.pending_requirements and not registrations


def test_explicit_withdrawal_is_not_treated_as_quantity_completion(setup):
    service, context, registrations = setup
    prior = rejected_cap(service, context)
    identifier = pending_items(prior)[0]["id"]
    current = replace(context, text="撤回第一条要求", message_id="withdraw-not-complete")
    edit, mode = compile_edit(service, current, prior, [op("withdraw_pending", current.text, value=[identifier])])
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    actual = service.repository.load(context, saved.id)
    assert not actual.pending_requirements and actual.max_agents == actual.target_agents == 4
    assert not actual.routing_trace.get("pendingResolutionAudit") and not registrations


def test_matching_state_from_unlinked_operation_is_not_completion_permission(setup):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [slot("max_agents", "max", 3)])
    current = replace(context, text="上限与目标3，仅链接目标动作", message_id="unlinked-correct-cap")
    operations = [op("count", current.text, target="agent", mode="max", value=3),
        op("count", current.text, target="agent", mode="exact", value=3),
        op("resolve_pending", current.text, mode="complete", value=["typed-pending", 2])]
    edit, mode = compile_edit(service, current, prior, operations)
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    assert_quantity_rejection(service, current, prior, saved, operations)
    assert not registrations


def test_http_rejected_completion_emits_audited_card_and_replay_is_idempotent(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from gmagent.api import create_integration_router
    from test_group_formation_participants_core import core_fixture, event

    core = core_fixture(tmp_path, monkeypatch)
    service = core.participant_formation_service
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "synthetic-test-token")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    headers = {"Authorization": "Bearer synthetic-test-token"}
    url = "/api/v1/special-scenarios/group-formation/events?wait=true"
    with TestClient(app) as client:
        started = client.post(url, headers=headers,
            json=event(1, "拉韩舟建一个复盘群").model_dump(by_alias=True))
        assert started.status_code == 200, started.text
        group_key = started.json()["group"]["groupKey"]
        runtime = core.get_runtime(group_key)
        context = core._scenario_dispatch_context(runtime, event(2, "初始合成数量状态"))
        prior = service.repository.load(context)
        service.apply(context, ParticipantEdit(action="edit", target_agents=4, max_agents=4,
            agent_policy="requested"), expected_revision=prior.revision, draft_id=prior.id,
            agent_recommendation=recommendation())
        prior = service.repository.load(context)
        rejected_context = core._scenario_dispatch_context(runtime, event(3, "Agent上限2"))
        edit, mode = compile_edit(service, rejected_context, prior,
            [op("count", rejected_context.text, target="agent", mode="max", value=2)])
        service.apply(rejected_context, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
        prior = service.repository.load(context)
        pending_id = pending_items(prior)[0]["id"]
        current_event = event(4, "Agent目标2个，群名新方案，全部完成")
        current = core._scenario_dispatch_context(runtime, current_event)
        operations = [op("count", "Agent目标2个", target="agent", mode="exact", value=2),
            op("set", "群名新方案", target="name", value="新方案"),
            op("resolve_pending", "全部完成", mode="complete", value=[pending_id, 1])]
        calls = []

        async def interpreted(actual_context, draft, **kwargs):
            calls.append(actual_context.message_id)
            return compile_edit(service, actual_context, draft, operations)

        async def recommended(*args, **kwargs):
            return recommendation()

        monkeypatch.setattr(service, "interpret", interpreted)
        monkeypatch.setattr(service, "prepare_agent_recommendation", recommended)
        result = client.post(url, headers=headers, json=current_event.model_dump(by_alias=True))
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["handled"] is True
        actual = service.repository.load(context, prior.id)
        assert_quantity_rejection(service, current, prior, actual, operations)
        assert payload["analysis"]["groupDraft"]["routingTrace"]["decisionAudit"]["outcome"] == "rejected"
        rows = core.store.list_outbox(group_key=group_key, status=None)
        emitted = [row for row in rows if row["id"] in payload["emittedOutboxIds"] and row["channel"] == "im"]
        assert len(emitted) == 1 and emitted[0]["payload"]["groupDraft"]["status"] == "needs_input"
        assert emitted[0]["payload"]["groupDraft"]["routingTrace"]["decisionAudit"]["effectiveOperations"] == []
        replay = client.post(url, headers=headers, json=current_event.model_dump(by_alias=True))
        assert replay.status_code == 200 and replay.json()["duplicate"] is True
        assert len(calls) == 1
        assert service.repository.load(context, prior.id) == actual
        assert core.store.list_outbox(group_key=group_key, status=None) == rows


@pytest.mark.parametrize("safety", ["opaque", "partial", "delta", "incomplete_slots", "mixed_scope"])
def test_implicit_bookkeeping_never_discards_unknown_partial_delta_or_other_slot(setup, safety):
    service, context, registrations = setup
    old = [slot("target_agents", "delta", 1)] if safety == "delta" else [slot("max_agents", "max", 3)]
    if safety == "incomplete_slots":
        old.append(slot("max_humans", "max", 3))
    prior = seeded_slots(service, context, old, opaque=safety == "opaque")
    if safety in {"partial", "mixed_scope"}:
        def progress(draft):
            if safety == "partial":
                draft.pending_requirements[0]["resolutionProgress"] = [{"mode": "partial"}]
            else:
                draft.pending_requirements[0]["references"] = ["unresolved-synthetic-person"]
            return draft
        service.repository.mutate(replace(context, message_id="seed-partial-progress"), progress, draft_id=prior.id)
        prior = service.repository.load(context, prior.id)
    current = replace(context, text="本轮单个数量动作", message_id="incomplete-restatement")
    operation = op("count", current.text, target="agent", mode="delta" if safety == "delta" else "max",
                   value=1 if safety == "delta" else 3)
    edit, mode = compile_edit(service, current, prior, [operation])
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id,
                          agent_recommendation=recommendation())
    assert service.repository.load(context, prior.id) == saved
    assert saved.pending_requirements == prior.pending_requirements
    assert "quantityCompletionAudit" not in saved.routing_trace and not registrations
