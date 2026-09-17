"""GF34: zero-Agent storage equivalence, not natural-language correction."""
from copy import deepcopy
from dataclasses import replace

import pytest

from test_group_formation_participants import setup
from test_participant_pending_quantity_completion_gf33 import (
    compile_edit, recommendation, seeded_slots, slot,
)
from test_participant_operation_iteration import op


@pytest.mark.parametrize('updates', [
    {'agent_policy': 'requested'}, {'agent_policy': 'optional'},
    {'selected_agent_ids': ['stale-agent']}, {'selected_agent_recommendation_id': 'stale-proposal'},
    {'agent_request': 'uncompleted request'}, {'agent_recommendation': recommendation()},
])
def test_empty_target_without_complete_forbidden_storage_is_not_zero(setup, updates):
    from gmagent.group_formation.participant_pending import _stored_agent_target
    service, context, _ = setup
    prior = seeded_slots(service, context, [], opaque=True)
    state = prior.model_copy(deep=True, update=dict(agent_policy='forbidden', target_agents=None,
        selected_agent_ids=[], selected_agent_recommendation_id=None, agent_request='', agent_recommendation=None))
    state = state.model_copy(update=updates)
    before = state.model_dump()
    assert _stored_agent_target(state) is None
    assert state.model_dump() == before


def test_clear_target_keeps_its_none_contract_on_zero_agent_draft(setup):
    service, context, _ = setup
    prior = seeded_slots(service, context, [slot('target_agents', 'clear_target', None)])
    current = replace(context, text='撤销Agent目标，完成待办', message_id='clear-not-zero')
    operations = [op('count', '撤销Agent目标', target='agent', mode='clear_target'),
                  op('resolve_pending', '完成待办', mode='complete', value=['typed-pending', 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert not result.pending_requirements and result.target_agents is None
    assert result.agent_policy == prior.agent_policy


@pytest.mark.parametrize('relation,value', [('exact', 0), ('delta', -2)])
@pytest.mark.parametrize('opaque', [False, True])
@pytest.mark.parametrize('resolution', ['complete', 'partial'])
def test_zero_agent_resolution_persists_full_proposal_and_replays_once(setup, relation, value, opaque, resolution):
    service, context, registrations = setup
    prior = seeded_slots(service, context, [slot('target_agents', 'exact', 0)], opaque=opaque)
    identifier = prior.pending_requirements[0]['id']
    current = replace(context, text='本轮Agent调整到零，名称为真人讨论组，处理对应待办', message_id='zero-completion')
    operations = [op('count', '本轮Agent调整到零', target='agent', mode=relation, value=value),
                  op('set', '名称为真人讨论组', target='name', value='真人讨论组'),
                  op('resolve_pending', '处理对应待办', mode=resolution, value=[identifier, 1])]
    original = deepcopy(operations)
    edit, mode = compile_edit(service, current, prior, operations)
    assert edit.action == 'edit' and edit.target_agents == 0
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    persisted = service.repository.load(context, prior.id)
    assert result == persisted
    assert persisted.agent_policy == 'forbidden' and persisted.target_agents is None
    assert persisted.selected_agent_ids == [] and persisted.agent_recommendation is None
    assert persisted.display_name == '真人讨论组'
    assert persisted.max_agents == prior.max_agents  # zero target never clears an upper bound
    assert persisted.routing_trace['decisionAudit']['proposedOperations'] == original == operations
    assert persisted.routing_trace['decisionAudit']['effectiveOperations'] == original
    if resolution == 'complete':
        assert not persisted.pending_requirements
    else:
        assert persisted.pending_requirements[0]['id'] == identifier
        assert persisted.pending_requirements[0]['resolutionProgress'][-1]['mode'] == 'partial'
    replay = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert replay == persisted and service.repository.load(context, prior.id) == persisted
    assert not registrations


def test_same_zero_typed_restatement_uses_existing_derived_bookkeeping(setup):
    service, context, _ = setup
    prior = seeded_slots(service, context, [slot('target_agents', 'exact', 0)])
    current = replace(context, text='Agent目标零', message_id='zero-restatement')
    operations = [op('count', current.text, target='agent', mode='exact', value=0)]
    edit, mode = compile_edit(service, current, prior, operations)
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert not result.pending_requirements
    assert result.routing_trace['quantityCompletionAudit'][0]['executionDerived'] is True
    assert result.routing_trace['decisionAudit']['proposedOperations'] == operations
    assert 'pendingResolutionAudit' not in result.routing_trace


@pytest.mark.parametrize('old', [slot('max_agents', 'max', 0), slot('target_agents', 'exact', 1)])
def test_zero_target_never_completes_other_relation_or_value(setup, old):
    service, context, _ = setup
    prior = seeded_slots(service, context, [old])
    current = replace(context, text='Agent零个并声明全部完成', message_id='zero-wrong-completion')
    operations = [op('count', current.text, target='agent', mode='exact', value=0),
                  op('resolve_pending', current.text, mode='complete', value=['typed-pending', 1])]
    edit, mode = compile_edit(service, current, prior, operations)
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert result.agent_policy == prior.agent_policy and result.target_agents == prior.target_agents
    assert result.max_agents == prior.max_agents
    assert result.pending_requirements[0] == prior.pending_requirements[0]
    assert result.routing_trace['decisionAudit']['effectiveOperations'] == []
    assert result.routing_trace['decisionAudit']['proposedOperations'] == operations


def test_failed_recommendation_effect_rejects_complete_batch_without_http_style_exception(setup):
    service, context, _ = setup
    prior = seeded_slots(service, context, [], opaque=True)
    current = replace(context, text='改名为新方案，配三个Agent，完整完成待办', message_id='failed-effect')
    operations = [op('set', '改名为新方案', target='name', value='新方案'),
                  op('count', '配三个Agent', target='agent', mode='exact', value=3),
                  op('resolve_pending', '完整完成待办', mode='complete', value=['opaque-pending', 2])]
    edit, mode = compile_edit(service, current, prior, operations)
    edit._recommendation_failure = {'code': 'semantic_timeout'}
    result = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert result.display_name == prior.display_name and result.target_agents == prior.target_agents
    assert result.pending_requirements[0] == prior.pending_requirements[0]
    assert result.routing_trace['rejectionCode'] == 'pending_resolution_effect_unfulfilled'
    assert result.routing_trace['decisionAudit']['effectiveOperations'] == []
    assert result.routing_trace['decisionAudit']['proposedOperations'] == operations


@pytest.mark.parametrize('recommendation_fails', [False, True])
def test_http_completion_success_or_refusal_and_duplicate_outbox(tmp_path, monkeypatch, recommendation_fails):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from gmagent.api import create_integration_router
    from gmagent.group_formation.participants import ParticipantEdit
    from test_group_formation_participants_core import core_fixture, event

    core = core_fixture(tmp_path, monkeypatch)
    service = core.participant_formation_service
    monkeypatch.setenv('GM_AGENT_ORCHESTRATION_TOKEN', 'synthetic-gf34-token')
    app = FastAPI()
    app.include_router(create_integration_router(core))
    headers = {'Authorization': 'Bearer synthetic-gf34-token'}
    url = '/api/v1/special-scenarios/group-formation/events?wait=true'
    with TestClient(app) as client:
        started = client.post(url, headers=headers, json=event(1, '拉韩舟建一个复盘群').model_dump(by_alias=True))
        assert started.status_code == 200
        group_key = started.json()['group']['groupKey']
        runtime = core.get_runtime(group_key)
        context = core._scenario_dispatch_context(runtime, event(2, '合成基数'))
        prior = service.repository.load(context)
        service.apply(context, ParticipantEdit(action='edit', target_agents=2, agent_policy='requested'),
                      expected_revision=prior.revision, draft_id=prior.id, agent_recommendation=recommendation())
        def seed(draft):
            draft.pending_requirements = [{'id': 'pending-http', 'opaque': True, 'text': '合成旧要求'}]
            return draft
        service.repository.mutate(replace(context, message_id='seed-http-pending'), seed, draft_id=prior.id)
        prior = service.repository.load(context)
        current_event = event(3, 'Agent目标调整，改名为真人讨论组，完整处理待办')
        operations = [op('count', 'Agent目标调整', target='agent', mode='exact', value=3 if recommendation_fails else 0),
                      op('set', '改名为真人讨论组', target='name', value='真人讨论组'),
                      op('resolve_pending', '完整处理待办', mode='complete', value=['pending-http', 1])]
        calls = []
        async def interpreted(actual_context, draft, **kwargs):
            calls.append(actual_context.message_id)
            return compile_edit(service, actual_context, draft, operations)
        async def no_recommendation(*args, **kwargs):
            return None
        monkeypatch.setattr(service, 'interpret', interpreted)
        monkeypatch.setattr(service, 'prepare_agent_recommendation', no_recommendation)
        response = client.post(url, headers=headers, json=current_event.model_dump(by_alias=True))
        assert response.status_code == 200, response.text
        result = service.repository.load(context, prior.id)
        audit = response.json()['analysis']['groupDraft']['routingTrace']['decisionAudit']
        assert audit['proposedOperations'] == operations
        if recommendation_fails:
            assert audit['outcome'] == 'rejected' and audit['effectiveOperations'] == []
            assert result.display_name == prior.display_name and result.target_agents == 2
            assert result.pending_requirements[0] == prior.pending_requirements[0]
            assert result.routing_trace['rejectionCode'] == 'pending_resolution_effect_unfulfilled'
        else:
            assert not result.pending_requirements and result.agent_policy == 'forbidden'
            assert result.display_name == '真人讨论组' and audit['effectiveOperations'] == operations
        rows = core.store.list_outbox(group_key=group_key, status=None)
        replay = client.post(url, headers=headers, json=current_event.model_dump(by_alias=True))
        assert replay.status_code == 200 and replay.json()['duplicate'] is True
        assert len(calls) == 1 and service.repository.load(context, prior.id) == result
        assert core.store.list_outbox(group_key=group_key, status=None) == rows
