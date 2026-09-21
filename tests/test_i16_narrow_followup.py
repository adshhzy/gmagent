from copy import deepcopy
from types import SimpleNamespace
import pytest

from gmagent.application.execution_envelope import execution_envelopes
from gmagent.lifecycle_contract import enabled
from gmagent.lifecycle_contract.narrow import REQUEST_CONTRACT, INSTRUCTIONS
from gmagent.lifecycle_contract.facts import lifecycle_action_scope, acknowledgement_delta_indexes
from gmagent.lifecycle_contract.prompt import lifecycle_instructions
from gmagent.lifecycle_contract.observation import applies
from gmagent.intent_v65.action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS as BASE
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_arbitration_gate import action_arbitration_reason
from test_i12_lifecycle_action_contract import observation, payload, action_raw
from test_i13_lifecycle_contract import _parse_once, _query


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION', 'i16')
    monkeypatch.setenv('GM_AGENT_ONESHOT_ENTRY_VERSION', 'legacy')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT', '0')
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'legacy')
    monkeypatch.setenv('GM_AGENT_ACTION_WIRE_VERSION', '6.9')


def marked(obs=None, **kwargs):
    p = payload(obs, **kwargs)
    p['trusted_action_facts']['execution_envelopes'][0]['request_contract'] = REQUEST_CONTRACT
    return p


@pytest.mark.parametrize('followup', ['none','compatible_update','status_query','retry','cancel'])
def test_ordinary_work_prompt_schema_and_gate_equal_legacy(monkeypatch, followup):
    obs = observation(followup)
    p = payload(obs)
    current = (lifecycle_instructions(BASE, obs, p), scoped_action_schema(obs, p),
        action_arbitration_reason(obs, action_payload=p))
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION', 'legacy')
    assert current == (lifecycle_instructions(BASE, obs, p), scoped_action_schema(obs, p),
        action_arbitration_reason(obs, action_payload=p))


def test_observer_contract_stays_legacy():
    assert not enabled()
    assert not applies({'work_items':[{'type':'task','id':'one'}]})


def test_provenance_is_persisted_not_guessed_and_old_projection_stays_same(monkeypatch):
    item = {'id':'oneshot-task-name', 'source_task_id':'t', 'status':'queued'}
    store = SimpleNamespace(candidates=[], agent_tasks=[item])
    assert 'request_contract' not in execution_envelopes(store)[0]
    item['request_contract'] = REQUEST_CONTRACT
    assert execution_envelopes(store)[0]['request_contract'] == REQUEST_CONTRACT
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION', 'legacy')
    assert 'request_contract' not in execution_envelopes(store)[0]


def test_exact_update_opens_reply_not_execution_and_preserves_decision(monkeypatch):
    obs, p = observation(), marked()
    before = deepcopy(p)
    assert acknowledgement_delta_indexes(obs, p) == frozenset({0})
    assert INSTRUCTIONS in lifecycle_instructions(BASE, obs, p)
    assert action_arbitration_reason(obs, action_payload=p) == 'i16_linked_execution_followup'
    result = _parse_once(monkeypatch, obs, p, action_raw())
    assert result.proposals.interaction.action == 'direct_answer'
    assert not result.proposals.execution and p == before
    silent = _parse_once(monkeypatch, obs, p, action_raw(reply=False))
    assert silent.proposals.interaction is None


@pytest.mark.parametrize('followup', ['status_query','result_query','failure_query'])
def test_exact_queries_accept_original_answer(monkeypatch, followup):
    obs, p = _query(followup)
    p['trusted_action_facts']['execution_envelopes'][0]['request_contract'] = REQUEST_CONTRACT
    result = _parse_once(monkeypatch, obs, p, action_raw(query=True))
    assert result.proposals.interaction.action == 'direct_answer'


@pytest.mark.parametrize('change', ['unlinked','ambiguous','new_work','report_only','different_contract'])
def test_ineligible_inputs_do_not_gain_reply_scope(change):
    obs, p = observation(), marked()
    envelope = p['trusted_action_facts']['execution_envelopes'][0]
    if change == 'unlinked': envelope['source_work_refs'] = ['task:other']
    if change == 'ambiguous': p['trusted_action_facts']['execution_envelopes'].append(deepcopy(envelope))
    if change == 'new_work': obs.task_deltas[0].link_type = 'none'; obs.task_deltas[0].link_id = None
    if change == 'report_only': obs.message_acts[0].act_type = 'statement'
    if change == 'different_contract': envelope['request_contract'] = 'unrelated-contract'
    assert lifecycle_action_scope(obs, p) is None
    assert lifecycle_instructions(BASE, obs, p) == BASE
    assert not acknowledgement_delta_indexes(obs, p)
