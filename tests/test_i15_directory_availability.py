"""Input availability is not a synthetic handoff or semantic repair."""
import asyncio
from copy import deepcopy
import json
import pytest
from gmagent.independent_entry.wire import IntakeWire
from gmagent.independent_entry.provider import run_intake
from gmagent.openai_compatible_chat import StructuredOutputError
from test_independent_entry_i11 import fixture, proposal, parse


@pytest.mark.parametrize('kind', ['human_roles', 'agent', 'cross_type'])
def test_ambiguous_directory_only_offers_model_handoff(kind):
    payload = fixture()
    duplicate = deepcopy(payload['group_directory'][1 if kind == 'agent' else 0])
    duplicate['role'] = 'another_role'
    if kind == 'cross_type':
        duplicate.update(actor_type='agent', capability_ids=['creative_writing'])
    payload['group_directory'].append(duplicate)
    before = deepcopy(payload)
    wire = IntakeWire(payload, 'i11')
    assert payload == before
    assert wire.payload['group_directory'] == before['group_directory']
    assert wire.agents == {}
    assert wire.payload['independent_entry_availability']['directory_modified'] is False
    with pytest.raises(StructuredOutputError):
        parse(wire, proposal())
    # A rejected execution never gets transformed into a successful handoff.
    assert wire.last_proposal == proposal()
    raw = {'message_results': [{'message_index': 0, 'handoff': True}]}
    result = parse(wire, raw)
    assert result.handoff_ids == ['m1'] and result.requests == {}


def test_distinct_ids_same_display_name_remain_distinct():
    payload = fixture()
    payload['group_directory'].append({'id':'another', 'name':'小林', 'actor_type':'human'})
    wire = IntakeWire(payload, 'i11')
    assert 'independent_entry_availability' not in wire.payload
    assert parse(wire, proposal()).requests


def test_model_handoff_reaches_old_chain_with_exact_original_context(monkeypatch):
    from gmagent.independent_entry import planner
    from gmagent.intent_v65.contracts import UnifiedIntentBatchV65, SemanticObservation
    monkeypatch.setenv('GM_AGENT_INDEPENDENT_ENTRY_VERSION', 'i11')
    monkeypatch.setenv('GM_AGENT_ONESHOT_ENTRY_VERSION', 'legacy')
    payload = fixture()
    payload['group_directory'].append(deepcopy(payload['group_directory'][0]))
    original = deepcopy(payload)
    captures = []
    async def transport(sent, **kwargs):
        assert sent['independent_entry_availability']['new_text_dispatch_available'] is False
        raw = json.dumps({'message_results':[{'message_index':0,'handoff':True}]})
        return kwargs['parse_output'](raw), {'attempt_count':1, 'used_mock':False}
    async def legacy(sent, **kwargs):
        captures.append(deepcopy(sent))
        return UnifiedIntentBatchV65(message_results=[SemanticObservation(message_id='m1')]), {}
    monkeypatch.setattr('gmagent.independent_entry.provider.run_structured_skill', transport)
    monkeypatch.setattr(planner, 'run_v65_intent_planner', legacy)
    result, meta = asyncio.run(planner.run_independent_planner(payload, force_mock=False, model='offline'))
    assert captures == [original] and payload == original
    assert result.message_results[0].message_id == 'm1'
    assert not meta['oneshot_requests']
    assert meta['independent_entry']['availability']['reason'] == 'ambiguous_directory_identity'
