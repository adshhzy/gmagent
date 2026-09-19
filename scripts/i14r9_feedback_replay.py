"""Replay saved real model proposal through both validators; no paid calls."""
from copy import deepcopy
from pathlib import Path
import os
import subprocess
from types import ModuleType
from unittest.mock import patch
from gmagent.action_protocol import compile_action_plan
from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.domain_contracts import ActionDecision, SemanticObservation
from gmagent.execution_control import validation
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage, IntentResult
from scripts.interaction_acceptability_eval import read, save, file_hash

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT/'eval_i14_r9_20260920/full119/I14R9_PC1/c112/message_effects.jsonl'


def main():
    import json
    row = json.loads(SOURCE.read_text(encoding='utf-8'))
    snapshot = row['snapshot_after_ingest_before_fixture_human_action']
    call = snapshot['llm_calls'][0]
    observation = SemanticObservation.model_validate(call['semantic_observation'])
    decision = ActionDecision.model_validate(call['action_decision'])
    message = ChatMessage.model_validate(row['input'])
    before_decision = decision.model_dump(mode='json')
    store = RuntimeStateStore(formation_policy='auto_authorized')
    store.restore(snapshot)
    context = build_validation_context(store=store, message=message, batch_work_refs={},
        group_members=store.group_members, formation_policy='auto_authorized',
        work_items=build_work_items(store))
    source = subprocess.check_output(['git','show','21df2753:gmagent/execution_control/validation.py'],
        cwd=ROOT).decode('utf-8')
    old = ModuleType('gmagent.execution_control.frozen_validation')
    old.__package__ = 'gmagent.execution_control'
    exec(compile(source, '21df2753:validation.py', 'exec'), old.__dict__)
    with patch.dict(os.environ, GM_AGENT_EXECUTION_CONTROL_VERSION='i14r9',
            GM_AGENT_LIFECYCLE_CONTRACT_VERSION='i14', GM_AGENT_RECEIPT_CONTRACT='2'):
        with patch.object(validation, 'reject_incomplete', old.reject_incomplete):
            previous = compile_action_plan(observation, context, decision=decision)
        current = compile_action_plan(observation, context, decision=decision)
        tasks, agents = deepcopy(store.tasks), deepcopy(store.agent_tasks)
        result = execute_action_plan(store, message, observation, IntentResult(), current,
            {'provider':'offline_saved_real_proposal_replay','provider_call_count':0}, decision=decision)
    assert previous.status == 'REJECT' and previous.interaction is None
    assert current.interaction == decision.proposals.interaction
    assert current.interaction.action == 'ask_clarification'
    assert not current.state_actions and not current.execution_actions
    assert store.tasks == tasks and store.agent_tasks == agents
    assert result['decision']['message_draft'] == decision.proposals.interaction.message_draft
    assert decision.model_dump(mode='json') == before_decision
    output = dict(source=str(SOURCE.relative_to(ROOT)), source_sha256=file_hash(SOURCE),
        validation_sha256=file_hash(ROOT/'gmagent/execution_control/validation.py'),
        old_runtime='21df2753', model_calls=0, fixture_kind='saved_real_model_proposal',
        old_plan=previous.model_dump(mode='json'), corrected_plan=current.model_dump(mode='json'),
        model_proposal=before_decision, reply=result['decision'],
        tasks_unchanged=True, agent_tasks_unchanged=True, model_proposal_unchanged=True,
        limitation='Offline exact-decision replay, not a new model accuracy or whole-suite score.')
    save(ROOT/'reports/I14R9_1_FEEDBACK_REPLAY_20260920.json', output)
    print('PASS: saved model question preserved; unauthorized mutation blocked; zero LLM calls.')


if __name__ == '__main__':
    main()
