"""Read-only source verification and provenance-bound copy for offline scoring."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from scripts import i14r8_complete as finish
from scripts.i14r8_complete import ROOT, BASES, TARGET, campaign, checked, read, save, file_hash
from scripts.i14r7_completion_evidence import rows, compact, TASK_FIELDS, AGENT_FIELDS
from scripts.analyze_i11_recorded_stats import audit_arm

JOIN=ROOT/'eval_i14_r8_joined_20260918'
ARM='I14R8_PC1'


def build():
    bases=(*BASES,TARGET)
    plans=[checked(b/'plan.json') for b in bases]
    schedules=[rows(b/'schedule.jsonl') for b in bases]
    all_entries=[e for s in schedules for e in s]
    assert len(all_entries)==128 and all(not (b/'i14_suite.lock').exists() for b in bases)
    assert [e['case_id'] for e in all_entries]==[e['case_id'] for e in plans[0]['entries']]
    assert len({(e['suite'],e['case_id'])for e in all_entries})==128
    if JOIN.exists(): raise ValueError('fresh_readonly_projection_required')
    totals, audit, provenance, stage_segments, case_checks=Counter(),[],{},[],[]
    for p,schedule in zip(plans,schedules):
        for e in schedule:
            source=Path(e['output']); effective=campaign.effective(p,e)
            row={k:e[k]for k in ('arm','case_id','output')}
            with finish.receipt_scope():
                if not (source/'run_receipt.json').exists() and e['suite']=='full119':
                    assert e['case_id'] in {'generated_easy_source_restriction','generated_medium_01_normal','generated_medium_04_blocker_resolved'}
                    verified={'audit':campaign.runner.inspect(effective,row),'no_success_receipt':True}
                    assert not verified['audit']['model_run_valid']
                else: verified=campaign.runner.verify_row(effective,row)
            case_checks.append({'suite':e['suite'],'case_id':e['case_id'],**verified['audit']})
            dest=JOIN/e['suite']/ARM/source.name
            shutil.copytree(source,dest)
            for f in source.rglob('*'):
                if f.is_file():
                    sha=file_hash(f);copied=dest/f.relative_to(source)
                    assert file_hash(copied)==sha
                    provenance[str(copied.relative_to(JOIN))]={'source':str(f),'sha256':sha}
            for r in rows(source/'transport_raw_io.jsonl') if (source/'transport_raw_io.jsonl').exists() else []:
                q=r['request'];assert q['model']=='deepseek-v4-flash' and q['thinking']=={'type':'disabled'} and q['temperature']==0
                for key in ('prompt_tokens','completion_tokens','total_tokens','prompt_cache_hit_tokens'):
                    totals[key]+=r['response']['usage'][key]
                totals['physical_posts']+=1
            if (source/'message_effects.jsonl').exists():
                for t in rows(source/'message_effects.jsonl'):
                    snapshot=t['snapshot_after_ingest_before_fixture_human_action']
                    audit.append({'suite':e['suite'],'case_id':e['case_id'],'message_id':t['runtime_message_id'],
                        'input':compact(t['input'],('id','text')),'exception':t['exception_type'],
                        'wall_duration_ms':t['wall_duration_ms'],'physical_posts':t['physical_requests'],
                        'public_actions':[compact(a,('action','external_action','should_speak','message_draft','agent_task_ids'))for a in t['public_actions_this_message']],
                        'tasks':[compact(a,TASK_FIELDS)for a in snapshot['tasks']],
                        'agent_tasks':[compact(a,AGENT_FIELDS)for a in snapshot['agent_tasks']]})
        selected=[e for e in schedule if e['suite']=='full119']
        if selected:
            part=campaign.effective(p,selected[0]);part['schedule']=[{k:e[k]for k in ('arm','case_id','output')}for e in selected]
            known={v['case_id']:{'audit':v}for v in case_checks if v['suite']=='full119'}
            with patch('scripts.analyze_i11_recorded_stats.verify_resume',lambda _,r:known[r['case_id']]):
                stage_segments.append(audit_arm(part,ARM))
    ledgers={str(f):read(f)for b in bases for f in b.rglob('budget.json')}
    assert all(v['reported_total_tokens']==v['charged_tokens']for v in ledgers.values())
    assert sum(v['reported_total_tokens']for v in ledgers.values())==totals['total_tokens']
    assert sum(v['physical_requests']for v in ledgers.values())==totals['physical_posts']
    save(JOIN/'provenance.json',{'source_plans':[str(b/'plan.json')for b in bases],
        'runtime':plans[0]['runtime'],'files':provenance,'case_checks':case_checks,
        'note':'Byte-identical copies solely for scoring. Original failure receipts/budgets unchanged; sequences unique only within source ledger.'})
    save(ROOT/'reports/I14R8_COMPLETION_EVIDENCE_20260918.json',{
        'runtime':plans[0]['runtime'],'attempted_conversations':128,'planned_messages':835,
        'observed_nonbatch_messages':len(audit),'totals':dict(totals),'ledgers':ledgers,
        'cache_hit_ratio':totals['prompt_cache_hit_tokens']/totals['prompt_tokens'],
        'case_checks':case_checks,'stage_segments_full119':stage_segments})
    save(ROOT/'reports/I14R8_STATE_AUDIT_20260918.json',{'messages':audit,'provenance':str(JOIN/'provenance.json')})
    def schedule_for(root,ids,repeat):
        return [{'arm':ARM,'case_id':cid,'output':str(root/ARM/f'c{i:03}')}for i,cid in enumerate(ids,1)]
    for suite in ('batch2','notice1','boundary6_r1'):
        e=next(e for e in plans[-1]['entries']if e['suite']==suite)
        measured=campaign.effective(plans[-1],e)
        with patch.multiple(campaign.analysis,SCHEMA=campaign.SCHEMA,ARMS=campaign.ARMS,LIFECYCLE=campaign.LIFECYCLE,schedule=schedule_for),patch.object(campaign.profile,'ARMS',campaign.ARMS):
            stats=campaign.analysis.analyze(measured);review=campaign.analysis.review(measured)
        save(ROOT/f'reports/I14R8_{suite.upper()}_20260918_STATS.json',stats)
        save(ROOT/f'reports/I14R8_{suite.upper()}_20260918_REVIEW.json',review)
    print(dict(totals))


if __name__=='__main__': build()
