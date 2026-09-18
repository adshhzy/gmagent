from copy import deepcopy
import pytest

from gmagent.lifecycle_contract import receipt_contract as receipt
from gmagent.lifecycle_contract.facts import acknowledgement_delta_indexes
from gmagent.intent_v65.action_wire_v69 import project_sparse_action
from gmagent.intent_v65.answer_grounding import validate_answer_grounding
from gmagent.action_protocol import compile_action_plan
from test_i12_lifecycle_action_contract import observation, payload, action_raw
from test_i12_lifecycle_atomicity import _fixture, _assert_rejected_no_effects, _execute


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','1')


def test_no_dispatch_is_not_invented_and_prompt_off_is_exact(enabled,monkeypatch):
    obs=observation(); raw=action_raw(reply=False)
    original=deepcopy(raw)
    d=project_sparse_action(raw,obs,acknowledgement_delta_indexes=acknowledgement_delta_indexes(obs,{}))
    assert not d.proposals.execution and d.proposals.interaction is None and raw==original
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','0')
    assert receipt.instructions('original',obs,payload(obs))=='original'


def test_normal_dispatch_and_receipt_share_exact_delta(enabled,monkeypatch):
    obs=observation('none'); raw=action_raw(retry=True)
    original=deepcopy(raw)
    decision=project_sparse_action(raw,obs,acknowledgement_delta_indexes=acknowledgement_delta_indexes(obs,{}))
    assert receipt.accompanies_dispatch(decision) and raw==original
    validate_answer_grounding(decision,obs,{'trusted_action_facts':{'explicit_agent_refs':['agent-writer']}})
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','0')
    with pytest.raises(ValueError,match='both outwardly discussed'):
        project_sparse_action(raw,obs,acknowledgement_delta_indexes=acknowledgement_delta_indexes(obs,{}))


def test_ack_does_not_make_suggestion_plus_execution_legal(enabled):
    raw=action_raw(retry=True)
    raw['interaction'].update(action='suggest_agent_task',purpose='confirm_execution',timing_basis='mature_unowned_work')
    with pytest.raises(ValueError):
        project_sparse_action(raw,observation('none'),acknowledgement_delta_indexes=frozenset({0}))


@pytest.mark.parametrize('failure',['missing_agent','permission','not_ready'])
def test_dispatch_receipt_rejects_entire_plan_outside_old_lifecycle_scope(monkeypatch,failure):
    store,msg,obs,d,ctx=_fixture(monkeypatch,failure)
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','1')
    obs=obs.model_copy(update={'execution_followup':'none'})
    ctx=ctx.model_copy(update={'execution_envelopes':()})
    plan=compile_action_plan(obs,ctx,decision=d)
    _assert_rejected_no_effects(store,msg,obs,d,plan)


def test_valid_dispatch_preserves_exact_ack_and_persists_queue(monkeypatch):
    store,msg,obs,d,ctx=_fixture(monkeypatch)
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','1')
    plan=compile_action_plan(obs,ctx,decision=d)
    assert plan.status=='ACCEPT'
    result=_execute(store,msg,obs,d,plan)
    assert result['decision']['message_draft']==d.proposals.interaction.message_draft
    assert result['decision']['should_speak']
    assert len(result['agent_tasks'])==1 and result['agent_tasks'][0]['status']=='ready_to_dispatch'
