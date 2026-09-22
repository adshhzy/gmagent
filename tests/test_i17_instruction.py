import json
from copy import deepcopy
import pytest

from gmagent.lifecycle_contract.instruction_context import CONTRACT, instructions, planning_view
from gmagent.intent_v65.semantic_wire_v69 import build_sparse_semantic_schema, parse_sparse_semantic_output
from gmagent.intent_v65.schema_validation import validate_schema_data
from gmagent.intent_v65.semantic_wire_codec_v693 import compact_semantic_schema
from gmagent.intent_shared.work_retrieval import active_work_index
from gmagent.oneshot_entry.runtime import apply_request
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.runtime.agent_task_revision import reconcile_agent_task_revisions
from gmagent.agent_task_revision import agent_task_revision
from gmagent.task_decomposer import _validate_source_task, TaskPlanningBlocked
from test_v69_sparse_wire import _payload, _wire_observation
from test_oneshot_entry_runtime import _fixture


def native():
    p = _payload('m1')
    p['work_items'] = [{'type':'task', 'id':'task-1', 'title':'写四句诗',
        'text_instruction_contract':CONTRACT, 'current_instruction':'写四句诗，不押韵'}]
    raw = _wire_observation()
    raw['execution_followup'] = 'compatible_update'
    raw['task_deltas'][0].update(link_type='task', link_id='task-1', event_type='update',
        field_ops=[], current_instruction='写两句诗，不押韵')
    return p, {'message_results':[raw]}


def test_native_projection_is_three_exact_aliases_and_keeps_raw():
    p, raw = native(); before = deepcopy(raw)
    out = parse_sparse_semantic_output(json.dumps(raw), p, build_sparse_semantic_schema(p))
    ops = out.message_results[0].task_deltas[0].field_ops
    assert [(o.field,o.value,o.reason) for o in ops] == [
        (f,'写两句诗，不押韵',CONTRACT) for f in ('title','objective','deliverable')]
    assert raw == before


@pytest.mark.parametrize('mutation', ['mixed','wrong_target','empty','create','plan'])
def test_invalid_native_proposals_reject_without_mutation(mutation):
    p, raw = native(); d = raw['message_results'][0]['task_deltas'][0]
    if mutation == 'mixed': d['field_ops'] = [{'field':'deliverable','operation':'set','value':'四句'}]
    if mutation == 'wrong_target': d.update(link_type='new_intent',link_id=None)
    if mutation == 'empty': d['current_instruction'] = ' '
    if mutation == 'create': d['event_type'] = 'create'
    if mutation == 'plan': d['user_execution_plan'] = {'arbitrary':'plan'}
    before = deepcopy(raw)
    result = parse_sparse_semantic_output(json.dumps(raw), p, build_sparse_semantic_schema(p))
    assert not result.message_results and len(result.invalid_message_results) == 1
    assert raw == before


def test_query_does_not_invent_replacement():
    p, raw = native(); raw['message_results'][0]['task_deltas'][0]['current_instruction'] = None
    out = parse_sparse_semantic_output(json.dumps(raw),p,build_sparse_semantic_schema(p))
    assert not out.message_results[0].task_deltas[0].field_ops


def test_only_index_reference_still_has_native_contract():
    p, raw = native(); p['active_work_index'] = p.pop('work_items')
    assert CONTRACT in instructions('BASE', p)
    out = parse_sparse_semantic_output(json.dumps(raw),p,build_sparse_semantic_schema(p))
    assert len(out.message_results[0].task_deltas[0].field_ops) == 3
    record = {'id':'task-1','title':'诗','objective':'写四句诗，不押韵','status':'active',
        'text_instruction_contract':CONTRACT}
    index = active_work_index(tasks={'task-1':record},candidates=[],goals=[])
    assert index[0]['current_instruction'] == record['objective']


def test_compact_schema_preserves_native_constraints():
    p, _ = native()
    s = compact_semantic_schema(build_sparse_semantic_schema(p))
    d = s['properties']['r']['items']['properties']['d']['items']
    assert 'ci' in d['properties']
    assert set(d['required']) == set(d['properties'])
    rule = next(r for r in d['allOf'] if 'task:task-1' in str(r) and 'maxItems' in str(r))
    assert rule['if']['properties']['w']['enum'] == ['task:task-1']
    assert rule['then']['properties']['o'] == {'maxItems':0}


@pytest.mark.parametrize('version',['legacy','i16','i17'])
def test_creation_persistence_and_provenance(monkeypatch,version):
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION',version)
    store,item,ctx,req = _fixture(); result = apply_request(req,item,store,ctx,store.snapshot)
    restored = RuntimeStateStore(); restored.restore(result['snapshot'])
    task = next(iter(restored.tasks.values())); agent = restored.agent_tasks[0]
    assert task.get('text_instruction_contract') == agent.get('text_instruction_contract') == (
        CONTRACT if version == 'i17' else None)
    assert task['oneshot_request'] == req
    if version == 'i17':
        assert 'oneshot_request' not in planning_view(agent)
        assert task['oneshot_request'] == req
        assert agent_task_revision(agent) != agent_task_revision({k:v for k,v in agent.items()
            if k != 'text_instruction_contract'})


@pytest.mark.parametrize('status',['ready_to_dispatch','running'])
def test_source_refresh_does_not_claim_running_executor_update(status):
    src = {'id':'t','revision':2,'text_instruction_contract':CONTRACT,
        **{f:'写两句诗，不押韵' for f in ('title','objective','deliverable')}}
    env = {'id':'a','source_task_id':'t','source_task_revision':1,'status':status,
        'text_instruction_contract':CONTRACT,
        **{f:'写四句诗，不押韵' for f in ('title','objective','deliverable')}}
    reconcile_agent_task_revisions([env],source_kind='task',source_id='t',source=src,
        message_id='m2',updated_at='2026-09-22T10:00:00+08:00')
    assert env['objective'] == ('写两句诗，不押韵' if status=='ready_to_dispatch' else '写四句诗，不押韵')
    assert env['source_task_revision'] == (2 if status=='ready_to_dispatch' else 1)
    if status == 'running': assert env['source_update_sync'] == 'not_applied'


@pytest.mark.parametrize('bad', ['mirrors','parallel'])
def test_corrupt_native_planning_is_blocked_not_fixed(bad):
    task = {'text_instruction_contract':CONTRACT,
        **{f:'写两句诗' for f in ('title','objective','deliverable')}}
    if bad=='mirrors': task['objective']='写四句诗'
    else: task['constraints']=['另外的约束']
    before = deepcopy(task)
    with pytest.raises(TaskPlanningBlocked): _validate_source_task(task)
    assert task==before


def test_ordinary_schema_prompt_identical_across_flags(monkeypatch):
    p=_payload('m1',with_work=True)
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i16')
    old=build_sparse_semantic_schema(p)
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i17')
    assert build_sparse_semantic_schema(p)==old and instructions('BASE',p)=='BASE'


def test_native_update_commits_through_real_state_and_planner_payload(monkeypatch):
    from gmagent.application.action_orchestrator import build_validation_context, build_work_items
    from gmagent.action_protocol import compile_action_plan
    from gmagent.domain_contracts import ActionDecision
    from gmagent.runtime.effect_executor import execute_action_plan
    from gmagent.task_decomposer import _planner_task_payload
    monkeypatch.setenv('GM_AGENT_LIFECYCLE_CONTRACT_VERSION','i17')
    store,item,ctx,req=_fixture(); apply_request(req,item,store,ctx,store.snapshot)
    task=next(iter(store.tasks.values()))
    msg=item.message.model_copy(update={'id':'m2','text':'改成两句诗，不押韵'})
    store.add_message(msg)
    p,raw=native();p['messages']=[{'message_id':'m2','current_message':{'id':'m2'}}]
    p['work_items'][0]['id']=task['id']
    raw['message_results'][0]['task_deltas'][0]['link_id']=task['id']
    obs=parse_sparse_semantic_output(json.dumps(raw),p,build_sparse_semantic_schema(p)).message_results[0]
    context=build_validation_context(store=store,message=msg,batch_work_refs={},
        group_members=store.group_members,formation_policy='auto_authorized',work_items=build_work_items(store))
    decision=ActionDecision(message_id='m2')
    plan=compile_action_plan(obs,context,decision=decision)
    assert plan.status=='ACCEPT', plan.model_dump()
    execute_action_plan(store,msg,obs,obs.to_compatibility_intent_result(),plan,{},decision=decision)
    assert len(store.tasks)==len(store.agent_tasks)==1
    _validate_source_task(store.agent_tasks[0])
    payload=_planner_task_payload(store.agent_tasks[0])
    for f in ('title','objective','deliverable'): assert payload[f]=='写两句诗，不押韵'
    assert 'oneshot_request' not in payload and store.agent_tasks[0]['oneshot_request']==req
    assert store.agent_tasks[0]['source_task_revision']==store.tasks[task['id']]['revision']
