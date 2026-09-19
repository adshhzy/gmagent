"""Offline complete-campaign evidence and exact-subset scoring; no LLM calls."""
from collections import Counter
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from scripts import i14r9_eval as campaign
from scripts.i14r8_complete import receipt_scope
from scripts.i14r7_completion_evidence import rows, compact, TASK_FIELDS, AGENT_FIELDS
from scripts.interaction_acceptability_eval import read, save, file_hash

ROOT = campaign.ROOT
BASE = ROOT/'eval_i14_r9_20260920'
PREFIX = ROOT/'reports/I14R9'


def evidence():
    plan = campaign.validate(BASE/'plan.json', archived=True)
    schedule = rows(BASE/'schedule.jsonl')
    assert not (BASE/'i14_suite.lock').exists()
    assert len(schedule) == 128
    assert [(e['suite'], e['case_id']) for e in schedule] == [(e['suite'], e['case_id']) for e in plan['entries']]
    checks, messages, totals, provenance = [], [], Counter(), {}
    for e in plan['entries']:
        folder = Path(e['output'])
        measured = campaign.effective(plan, e)
        row = {k:e[k] for k in ('arm','case_id','output')}
        with receipt_scope(): receipt = campaign.runner.verify_row(measured, row)
        checks.append({'suite':e['suite'], 'case_id':e['case_id'], **receipt['audit']})
        policy = read(folder/'preflight.json')['common_configuration']
        assert all(policy.get(k) == v for k,v in plan['candidate_flags'].items())
        for f in folder.rglob('*'):
            if f.is_file(): provenance[str(f.relative_to(BASE))] = file_hash(f)
        for item in rows(folder/'transport_raw_io.jsonl') if (folder/'transport_raw_io.jsonl').exists() else []:
            request = item['request']
            assert request['model'] == 'deepseek-v4-flash' and request['thinking'] == {'type':'disabled'}
            assert request['temperature'] == 0
            totals['physical_posts'] += 1
            for k in ('prompt_tokens','completion_tokens','total_tokens','prompt_cache_hit_tokens'):
                totals[k] += item['response']['usage'][k]
        for t in rows(folder/'message_effects.jsonl') if (folder/'message_effects.jsonl').exists() else []:
            state = t['snapshot_after_ingest_before_fixture_human_action']
            messages.append({'suite':e['suite'], 'case_id':e['case_id'], 'message_id':t['runtime_message_id'],
                'input':compact(t['input'], ('id','text')), 'exception':t['exception_type'],
                'wall_duration_ms':t['wall_duration_ms'], 'physical_posts':t['physical_requests'],
                'public_actions':[compact(a, ('action','external_action','should_speak','message_draft','agent_task_ids'))
                    for a in t['public_actions_this_message']],
                'tasks':[compact(a,TASK_FIELDS) for a in state['tasks']],
                'agent_tasks':[compact(a, (*AGENT_FIELDS,'execution_control','wait_for_stop_agent_task_ids')) for a in state['agent_tasks']]})
    ledgers = {k:read(v) for k,v in plan['new_ledgers'].items()}
    assert all(v['charged_tokens'] == v['reported_total_tokens'] and not v['stop_reason'] for v in ledgers.values())
    assert sum(v['physical_requests'] for v in ledgers.values()) == totals['physical_posts']
    assert sum(v['reported_total_tokens'] for v in ledgers.values()) == totals['total_tokens']
    save(ROOT/'reports/I14R9_COMPLETION_EVIDENCE_20260920.json', {
        'runtime':plan['runtime'], 'plan_sha256':plan['sha256'], 'candidate_flags':plan['candidate_flags'],
        'attempted_conversations':128, 'planned_messages':835, 'totals':dict(totals), 'ledgers':ledgers,
        'cache_hit_ratio':totals['prompt_cache_hit_tokens']/totals['prompt_tokens'],
        'case_checks':checks, 'source_files':provenance, 'model_calls_performed_by_analysis':0})
    save(ROOT/'reports/I14R9_STATE_AUDIT_20260920.json', {'messages':messages})


def subsets():
    full = read(campaign.FULL)
    for suite in ('main19','heldout5'):
        bundle_path = Path(read(campaign.SOURCE/f'{suite}_r1.json')['bundle'])
        bundle = read(bundle_path)
        assert all(full[k][cid] == bundle[k][cid] for cid in bundle['case_ids'] for k in ('cases','contracts','clocks'))
        target = BASE/suite/campaign.ARM
        for source in (BASE/'full119'/campaign.ARM).iterdir():
            if read(source/'input.json')['case']['id'] not in bundle['case_ids']: continue
            dest = target/source.name
            if not dest.exists(): shutil.copytree(source,dest)
            assert {str(f.relative_to(source)):file_hash(f) for f in source.rglob('*') if f.is_file()} == {
                str(f.relative_to(dest)):file_hash(f) for f in dest.rglob('*') if f.is_file()}
        assert {read(d/'input.json')['case']['id'] for d in target.iterdir()} == set(bundle['case_ids'])
        cmd = [sys.executable,'-B','-X','utf8',str(ROOT/'scripts/narrow_focus_eval.py'),'score',
            '--bundle',str(bundle_path),'--reference',campaign.ARM,'--historical',f'{campaign.ARM}={target}',
            '--report',str(ROOT/f'reports/I14R9_{suite.upper()}_20260920_RESULT.json')]
        history = {k:v for k,v in campaign.analysis.old.HISTORY.items() if k.startswith('V696')}
        history['I14R8_PC1'] = ROOT/f'eval_i14_r8_joined_20260918/{suite}/I14R8_PC1'
        history.update({f'I14R{r}_PC1':ROOT/f'eval_i14_r{r}_20260918/{suite}/I14R{r}_PC1' for r in (5,6,7)})
        for label,path in history.items(): cmd += ['--historical',f'{label}={path}']
        subprocess.run(cmd,cwd=ROOT,check=True)


if __name__ == '__main__':
    operation = sys.argv[1]
    if operation == 'evidence': evidence()
    elif operation == 'subsets': subsets()
    elif operation == 'scores':
        for suite in campaign.COUNTS:
            campaign.analyze(SimpleNamespace(plan=BASE/'plan.json', suite=suite,
                report_prefix=ROOT/f'reports/I14R9_{suite.upper()}_20260920'))
    else: raise ValueError('expected evidence, scores or subsets')
