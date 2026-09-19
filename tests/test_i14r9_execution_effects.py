"""Real compiler/projector persistence, using explicit offline model proposals."""
from copy import deepcopy
import pytest
from gmagent.action_protocol import compile_action_plan
from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.domain_contracts import ActionProposalSet
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.schema import IntentResult
from test_runtime_execution_consistency import _retry_fixture


@pytest.mark.parametrize('target_changed', [False, True])
def test_compiled_stop_replacement_persists_atomically(monkeypatch, tmp_path, target_changed):
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'i14r9')
    store, message, obs, _ = _retry_fixture()
    store.tasks['task-1'].update(status='active', is_runnable=True, dispatch_ready=True)
    store.agent_tasks[0].update(status='running', execution_status='running')
    dispatch = obs.proposals.execution[0]
    stop = dispatch.model_copy(update={'proposal_id': 'stop-1', 'action': 'stop_execution'})
    delta = obs.task_deltas[0].model_copy(update={'event_type': 'update'})
    obs = obs.model_copy(update={'execution_followup': 'reassign', 'task_deltas': [delta],
        'proposals': ActionProposalSet(execution=(stop, dispatch))})
    context = build_validation_context(store=store, message=message, batch_work_refs={},
        group_members=store.group_members, formation_policy='auto_authorized', work_items=build_work_items(store))
    plan = compile_action_plan(obs, context)
    assert plan.status == 'ACCEPT', [(v.action, [i.model_dump() for i in v.violations]) for v in plan.verdicts]
    missing = obs.model_copy(update={'proposals': ActionProposalSet(execution=(dispatch,))})
    rejected = compile_action_plan(missing, context)
    from gmagent.intent_v65.action_revision_v65 import needs_action_revision
    assert rejected.status == 'REJECT' and needs_action_revision(rejected)
    assert not rejected.execution_actions and not rejected.state_actions
    if target_changed:
        store.agent_tasks.append({**deepcopy(store.agent_tasks[0]), 'id': 'another'})
    before = deepcopy(store.snapshot())
    if target_changed:
        with pytest.raises(ValueError, match='target_changed'):
            execute_action_plan(store, message, obs, IntentResult(), plan, {})
        assert store.snapshot() == before
        return
    result = execute_action_plan(store, message, obs, IntentResult(), plan, {})
    assert len(result['agent_tasks']) == 1
    assert result['agent_tasks'][0]['wait_for_stop_agent_task_ids'] == ['failed-attempt-1']
    assert store.agent_tasks[0]['status'] == 'running'
    assert store.agent_tasks[0]['execution_control']['status'] == 'requested'
    restored = RuntimeStateStore(); restored.restore(store.snapshot())
    assert restored.agent_tasks == store.agent_tasks
    from gmagent.core_service import GMAgentCoreService
    core = GMAgentCoreService(db_path=tmp_path/'core.db')
    events = core._task_change_outbox(core.get_runtime(), None, before, store.snapshot())
    cancels = [e for e in events if e['event_type'] == 'gm.agent-task.cancel-requested']
    assert len(cancels) == 1
    assert cancels[0]['payload']['agentTask']['execution_control']['agent_task_id'] == 'failed-attempt-1'
    snapshot = deepcopy(store.snapshot())
    assert execute_action_plan(store, message, obs, IntentResult(), plan, {})['duplicate']
    assert store.snapshot() == snapshot
