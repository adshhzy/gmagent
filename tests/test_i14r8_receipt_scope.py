from gmagent.lifecycle_contract import receipt_contract, receipt_v2
from gmagent.lifecycle_contract.prompt import lifecycle_instructions
from gmagent.lifecycle_contract.prompt_v13 import ACTION_INSTRUCTIONS
from test_i12_lifecycle_action_contract import observation, payload


def test_non_start_block_has_no_new_prompt(monkeypatch):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','2')
    obs=observation('none')
    obs.task_deltas[0].event_type='block'
    obs.task_deltas[0].commitment_evidence=('none',)
    assert receipt_contract.instructions('original',obs,{})=='original'


def test_start_permits_receipt_without_granting_execution(monkeypatch):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','2')
    obs=observation('none')
    obs.task_deltas[0].commitment_evidence=('explicit_start_request',)
    before=obs.model_dump()
    output=receipt_contract.instructions('original',obs,{})
    assert receipt_contract.INSTRUCTIONS in output and obs.model_dump()==before


def test_lifecycle_replaces_conflict_and_preserves_v1(monkeypatch):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','2')
    obs=observation('compatible_update')
    output=lifecycle_instructions('original',obs,payload(obs))
    assert receipt_v2.NEW_UPDATE in output and receipt_v2.OLD_UPDATE not in output
    assert output.count('没有已登记的通知/自动重试安排')==1
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT','1')
    prior=lifecycle_instructions('original',obs,payload(obs))
    assert receipt_v2.OLD_UPDATE in prior and receipt_v2.NEW_UPDATE not in prior
    assert receipt_v2.OLD_UPDATE in ACTION_INSTRUCTIONS
