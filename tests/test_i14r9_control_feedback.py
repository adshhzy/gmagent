"""A rejected state mutation cannot veto an independent authority question."""
from types import SimpleNamespace as NS
from gmagent.action_protocol.contracts import ProposalVerdict, Violation
from gmagent.execution_control.validation import reject_incomplete


def test_denied_cancel_keeps_model_authority_question(monkeypatch):
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'i14r9')
    observation = NS(execution_followup='cancel', task_deltas=[NS(link_type='task',link_id='t')])
    decision = NS(proposals=NS(execution=[], state=[NS(proposal_id='s',action='cancel_task',source_delta_indexes=[0])]))
    context = NS(active_execution_work_refs=['task:t'], execution_envelopes=[])
    verdicts = [ProposalVerdict(proposal_id='interaction',proposal_kind='interaction',
        action='ask_clarification',verdict='ACCEPT'),
        ProposalVerdict(proposal_id='s',proposal_kind='state',action='cancel_task',verdict='REJECT',
            violations=(Violation(code='WORK_MUTATION_REQUIRES_AUTHORITY',path='state',message='denied'),))]
    assert reject_incomplete(observation,decision,context,verdicts) is None
    # When cancellation WOULD mutate state, missing explicit stop is still atomic.
    verdicts[1] = verdicts[1].model_copy(update={'verdict':'ACCEPT','violations':()})
    assert all(v.verdict == 'REJECT' for v in reject_incomplete(observation,decision,context,verdicts))


def test_compiler_preserves_permission_question_without_cancel_effect(monkeypatch):
    from copy import deepcopy
    from gmagent.action_protocol import compile_action_plan
    from gmagent.application.action_orchestrator import build_validation_context, build_work_items
    from test_i12_lifecycle_atomicity import _fixture, _execute

    store, message, obs, decision, context = _fixture(monkeypatch, 'state_permission')
    monkeypatch.setenv('GM_AGENT_EXECUTION_CONTROL_VERSION', 'i14r9')
    store.tasks['task-1']['status'] = 'active'
    store.agent_tasks[0].update(status='running', execution_status='running')
    context = build_validation_context(store=store, message=message, batch_work_refs={},
        group_members=list(context.group_members), formation_policy='auto_authorized',
        work_items=build_work_items(store))
    obs = obs.model_copy(update={'execution_followup': 'cancel', 'task_deltas': [
        obs.task_deltas[0].model_copy(update={'event_type': 'cancel', 'field_ops': []})]})
    question = decision.proposals.interaction.model_copy(update={
        'action': 'ask_clarification', 'message_draft': '请任务负责人确认是否停止。'})
    decision = decision.model_copy(update={'proposals': decision.proposals.model_copy(update={
        'interaction': question, 'state': (decision.proposals.state[0].model_copy(update={
            'action': 'cancel_task'}),)})})
    original = decision.model_dump(mode='json')
    before_tasks, before_agents = deepcopy(store.tasks), deepcopy(store.agent_tasks)
    plan = compile_action_plan(obs, context, decision=decision)
    assert plan.interaction == question
    assert not plan.state_actions and not plan.execution_actions
    assert any(v.proposal_kind == 'state' and v.verdict == 'NEEDS_APPROVAL'
        and any(i.code == 'WORK_MUTATION_REQUIRES_AUTHORITY' for i in v.violations)
        for v in plan.verdicts)
    result = _execute(store, message, obs, decision, plan)
    assert result['decision']['message_draft'] == question.message_draft
    assert store.tasks == before_tasks and store.agent_tasks == before_agents
    assert decision.model_dump(mode='json') == original
    # A claimed successful cancellation remains atomic: it must NOT be spoken.
    false_ack = decision.model_copy(update={'proposals': decision.proposals.model_copy(update={
        'interaction': question.model_copy(update={'action': 'direct_answer',
            'message_draft': '已停止执行。'})})})
    rejected = compile_action_plan(obs, context, decision=false_ack)
    assert rejected.status == 'REJECT' and rejected.interaction is None
    assert not rejected.state_actions and not rejected.execution_actions
