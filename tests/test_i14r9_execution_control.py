"""Finite command protocol tests; no model calls or external side effects."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS
import pytest
from gmagent.execution_control.validation import reject_incomplete
from gmagent.execution_control.projection import bind_controls, bind_replacements, request_stop
from gmagent.action_protocol.contracts import ProposalVerdict
from gmagent.agent_task_revision import agent_task_revision
from gmagent.dispatch_safety import DispatchSafetyError, validate_dispatch_context
from gmagent.task_dispatch_store import TaskDispatchStore
from gmagent.core_service import GMAgentCoreService
from test_i12_lifecycle_action_contract import observation, payload
from gmagent.intent_v65.action_schema_scope import scoped_action_schema
from gmagent.intent_v65.action_schema_execution import execution_actions
from gmagent.lifecycle_contract.prompt import lifecycle_instructions


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'i14r9')
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION', 'i14')
    monkeypatch.setenv('GM_AGENT_RECEIPT_CONTRACT', '2')


def setup_plan(stop=True):
    actions = [NS(proposal_id='new', action='dispatch_agent')]
    if stop:
        actions.insert(0, NS(proposal_id='stop', action='stop_execution'))
    verdicts = [ProposalVerdict(proposal_id=p.proposal_id, proposal_kind='execution',
        action=p.action, verdict='ACCEPT', resolved_work_ref='task:t') for p in actions]
    decision = NS(proposals=NS(execution=actions, state=[]))
    context = NS(active_execution_work_refs=['task:t'], execution_envelopes=[{
        'agent_task_id': 'old', 'status': 'running', 'source_work_refs': ['task:t']}])
    return decision, context, verdicts


def test_reassign_schema_allows_stop_and_dispatch_without_widening_retry():
    for followup, stop in [('reassign', True), ('retry', False)]:
        obs = observation(followup)
        actions = execution_actions(scoped_action_schema(obs, payload(obs, status='running')))
        assert ('stop_execution' in actions) == stop


def test_missing_stop_is_atomic_rejection_not_repair():
    decision, context, verdicts = setup_plan(False)
    rejected = reject_incomplete(NS(execution_followup='reassign'), decision, context, verdicts)
    assert all(v.verdict == 'REJECT' for v in rejected)
    assert [p.action for p in decision.proposals.execution] == ['dispatch_agent']


@pytest.mark.parametrize('ambiguous', [False, True])
def test_complete_pair_requires_unique_target(ambiguous):
    decision, context, verdicts = setup_plan()
    if ambiguous:
        context.execution_envelopes *= 2
    result = reject_incomplete(NS(execution_followup='reassign'), decision, context, verdicts)
    assert (result is not None) == ambiguous


def test_stop_refusal_blocks_remaining_actions():
    decision, context, verdicts = setup_plan()
    verdicts[0] = verdicts[0].model_copy(update={'verdict': 'REJECT'})
    assert all(v.verdict == 'REJECT' for v in reject_incomplete(
        NS(execution_followup='reassign'), decision, context, verdicts))


def test_wrong_agent_target_rejected_not_rebound():
    decision, context, verdicts = setup_plan()
    context.execution_envelopes[0]['target_agent'] = '旧助手'
    verdicts[0] = verdicts[0].model_copy(update={'resolved_agent_refs': ('新助手',)})
    assert reject_incomplete(NS(execution_followup='reassign'), decision, context, verdicts)


def test_stop_is_persisted_without_forging_terminal_and_blocks_new_start():
    decision, _, verdicts = setup_plan()
    old = dict(id='old', source_task_id='t', source_task_revision=1,
        status='running', execution_status='running', execution_id='external-1')
    plan = NS(status='ACCEPT', action_plan_id='p', execution_actions=decision.proposals.execution, verdicts=verdicts)
    store = NS(agent_tasks=[old])
    controls = bind_controls(store, NS(id='m'), plan)
    first = deepcopy(old)
    bind_controls(store, NS(id='m'), plan)
    assert old == first and old['status'] == 'running'
    new = dict(id='new', status='ready_to_dispatch', source_task_id='t', source_task_revision=2)
    bind_replacements([new], controls)
    snapshot = {'tasks': [{'id': 't', 'revision': 2}], 'agentTasks': [old, new]}
    dispatch = {'agent_task_id': 'new', 'source_revision': agent_task_revision(new)}
    with pytest.raises(DispatchSafetyError, match='predecessor_stop'):
        validate_dispatch_context({'snapshot': snapshot}, dispatch, submitting=True)
    old['execution_control']['status'] = 'confirmed_terminal'
    with pytest.raises(DispatchSafetyError, match='predecessor_stop'):
        validate_dispatch_context({'snapshot': snapshot}, dispatch, submitting=True)
    old['status'] = 'cancelled'
    assert validate_dispatch_context({'snapshot': snapshot}, dispatch, submitting=True) is new


def test_control_outbox_is_distinct_and_idempotent(tmp_path):
    store = TaskDispatchStore(sqlite_path=tmp_path/'dispatch.db')
    task = dict(id='old', source_task_revision=3, status='running', execution_id='ex')
    original = store.record_outbox(dict(id='o1', groupKey='g', eventType='gm.agent-task.dispatch-requested', payload={'agentTask': deepcopy(task)}))
    request_stop(task, message_id='m', plan_id='p')
    item = dict(id='o2', groupKey='g', eventType='gm.agent-task.cancel-requested', payload={'agentTask': task})
    control = store.record_outbox(item)
    assert control['id'] != original['id']
    assert store.record_outbox({**item, 'id': 'o3'})['id'] == control['id']


@pytest.mark.parametrize('confirmed', [True, False])
def test_cancel_http_acceptance_needs_terminal_receipt(confirmed):
    from gmagent.execution_control.dispatcher import process
    task = dict(id='old', execution_id='external', source_task_revision=3, status='running')
    request_stop(task, message_id='m', plan_id='p')
    requests, events, updates = [], [], []
    async def request(method, url):
        requests.append((method, url))
        if url.endswith('/state'): return {'agentTasks': [task]}
        if method == 'POST': return {'accepted': True}
        return {'status': 'cancelled' if confirmed and len(requests) >= 4 else 'running'}
    async def post(*args, **kwargs): events.append(kwargs)
    dispatcher = NS(config=NS(gm_api_base='http://gm', execution_api_base='http://engine'),
        _request=request, _post_task_event=post, dispatch_store=NS(update=lambda *a, **k: updates.append(k)))
    item = dict(id='control', group_key='g', agent_task_id='old', payload={'agentTask': task})
    if confirmed:
        asyncio.run(process(dispatcher, item, 'w'))
        assert events[0]['status'] == 'cancelled' and updates[0]['completed']
        assert 'execution_id' not in updates[0]  # original row owns unique execution id
    else:
        with pytest.raises(DispatchSafetyError, match='terminal_ack'):
            asyncio.run(process(dispatcher, item, 'w'))
        assert not events and not updates


def test_old_execution_ack_does_not_cancel_new_source_revision():
    from gmagent.integration_schema import TaskExecutionEvent
    task = dict(id='t', status='active', revision=4)
    old = dict(id='old', source_task_id='t', source_task_revision=3, status='running', execution_id='ex')
    request_stop(old, message_id='m', plan_id='p')
    runtime = NS(engine=NS(store=NS(tasks={'t': task}, agent_tasks=[old])))
    event = TaskExecutionEvent(eventId='e', groupKey='g', taskId='t', agentTaskId='old', executionId='ex', status='cancelled')
    GMAgentCoreService._apply_execution_state(runtime, event)
    assert old['status'] == 'cancelled' and old['execution_control']['status'] == 'confirmed_terminal'
    assert task['status'] == 'active'


@pytest.mark.parametrize('execution,revision', [('wrong', None), ('ex', 'wrong')])
def test_stale_receipt_is_atomic_before_source_task_write(execution, revision):
    from gmagent.integration_schema import TaskExecutionEvent
    task = dict(id='t', status='active', revision=3)
    old = dict(id='old', source_task_id='t', source_task_revision=3, status='running', execution_id='ex')
    runtime = NS(engine=NS(store=NS(tasks={'t': task}, agent_tasks=[old])))
    before = deepcopy((task, old))
    event = TaskExecutionEvent(eventId='e', groupKey='g', taskId='t', agentTaskId='old',
        executionId=execution, status='cancelled', metadata={'sourceRevision': revision})
    assert GMAgentCoreService._apply_execution_state(runtime, event)['stale']
    assert (task, old) == before


def test_ordinary_prompt_is_unchanged(monkeypatch):
    obs = observation('none')
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'legacy')
    before = lifecycle_instructions('original', obs, {})
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'i14r9')
    assert lifecycle_instructions('original', obs, {}) == before
