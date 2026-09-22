"""Offline I17 evidence, strict scores and diagnostics kept separate."""
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from scripts import i17_eval as e
from scripts import i15_analysis as reuse
from scripts.i14_eval.analysis import turn_review
from audit_n123_transport import rows
from narrow_entry_eval import percentile

ROOT=e.ROOT


def analyze(p):
    root=Path(p['output'])
    if (root/'scheduler.lock').exists(): raise ValueError('campaign_still_running')
    done=rows(root/'schedule.jsonl')
    if [(r['arm'],r['case_id']) for r in done]!=[(r['arm'],r['case_id']) for r in p['schedule']]:
        raise ValueError('all82_first_attempts_required')
    stats,review={},{}
    for arm in p['arms']:
        with patch.object(reuse.previous.recorded,'verify_resume',e.verify):
            stats[arm]=reuse.previous.recorded.audit_arm(p,arm)
        ledger=e.read(p['arm_ledgers'][arm])
        for key in ('physical_requests','reported_total_tokens'):
            if stats[arm]['transport'][key]!=ledger[key]: raise ValueError('ledger_mismatch')
        if ledger.get('stop_reason') or ledger['charged_tokens']!=ledger['reported_total_tokens']:
            raise ValueError('budget_or_usage_not_complete')
        stats[arm]['ledger']=ledger
    configs=Counter()
    for row in p['schedule']:
        prior=[];turns=[]
        records=rows(Path(row['output'])/'transport_raw_io.jsonl')
        scoped_sequences={r['sequence'] for r in records if
            (json.loads(r['request']['messages'][-1]['content']).get('trusted_action_facts',{})
                .get('lifecycle_contract') or {}).get('version') in {'i16','i17'}}
        for effect in rows(Path(row['output'])/'message_effects.jsonl'):
            item=turn_review(effect,prior)
            item['wall_duration_ms']=effect['wall_duration_ms']
            item['physical_posts']=effect['physical_requests']
            item['i17_contract_posts']=len(scoped_sequences.intersection(range(
                effect['first_request_sequence'],effect['last_request_sequence']+1)))
            turns.append(item);prior.extend(item['visible_actions'])
        review.setdefault(row['arm'],{})[row['case_id']]=turns
        for record in records:
            r=record['request']
            if r.get('model')!='deepseek-v4-flash' or r.get('thinking')!={'type':'disabled'} or r.get('temperature')!=0:
                raise ValueError('actual_request_configuration_mismatch')
            configs[str((r['model'],r['thinking'],r['temperature']))]+=1
    primary=set(e.read(p['score_bundle'])['case_ids'])
    for arm, cases in review.items():
        stats[arm]['message_cohorts']={}
        for label, ids in [('primary35',primary),('diagnostic6',set(cases)-primary)]:
            turns=[t for cid,tt in cases.items() if cid in ids for t in tt]
            values=[t['wall_duration_ms'] for t in turns]
            stats[arm]['message_cohorts'][label]={'messages':len(turns),
                'physical_posts':sum(t['physical_posts'] for t in turns),
                'processing_p50_ms':percentile(values,.5),'processing_p90_ms':percentile(values,.9),
                'i17_scoped_messages':sum(bool(t['i17_contract_posts']) for t in turns)}
    return {'schema':'i17-recorded-evidence.1','plan_sha256':p['sha256'],
        'runtime_commit':p['runtime']['head'],'calls_performed_by_analysis':0,
        'runs':stats,'request_configuration_counts':dict(configs),
        'request_comparison':reuse.compare_requests(p,'I16_CONTROL','I17_INSTRUCTION'),
        'scope':'Statistics cover41 cases per arm including6 diagnostic conversations; scores cover35 only.'}, review


def main():
    p=e.validate(ROOT/'eval_i17_20260922_fixed/plan.json',archived=True)
    prefix=ROOT/'reports/I17_20260922'
    targets={k:Path(str(prefix)+'_'+k+'.json') for k in ('RESULT','STATS','REVIEW','SUBSETS')}
    if any(f.exists() for f in targets.values()): raise ValueError('fresh_report_paths_required')
    stats,review=analyze(p)
    command=[sys.executable,'-B','-X','utf8','scripts/i16_score.py','score',
        '--runtime-bundle',p['bundle'],
        '--bundle',p['score_bundle'],'--reference','I17_INSTRUCTION','--report',str(targets['RESULT'])]
    for a in p['arms']: command+=['--run',a+'='+str(Path(p['output'])/a)]
    history={k:v for k,v in reuse.previous.HISTORY.items() if k.startswith('V696')}
    history.update({a:ROOT/'eval_i15_20260920'/folder for a,folder in
        [('I15_ENTRY_ONLY','ENTRY_ONLY'),('I15_ENTRY_LIFECYCLE','ENTRY_LIFECYCLE')]})
    history['I16_SAVED']=ROOT/'eval_i16_20260921'/'I16_NARROW'
    for a,path in history.items(): command+=['--historical',a+'='+str(path)]
    subprocess.run(command,cwd=ROOT,check=True)
    sys.path.insert(0,str(e.common.SOURCE/'scripts'))
    from calibration_compare import summarize_rows
    result=e.read(targets['RESULT']);b=e.read(p['score_bundle'])
    subsets={k:v['case_ids'] for k,v in b['calibration']['layers'].items()
        if k in {'full119','full95','commercial47','one_shot_agent_first11','post_dispatch_lifecycle13'}}
    subsets['directory11']=b['i15_provenance']['directory11']
    subsets['proactive8']=e.read(e.common.BUNDLE)['calibration']['layers']['focus_proactive8']['case_ids']
    groups={key:{'case_ids':ids,'actual_expected_count':len(ids),'runs':{
        a:{'missing_cases':sorted(set(ids)-{r['case_id'] for r in run['case_results']}),
            'summary':summarize_rows([r for r in run['case_results'] if r['case_id'] in ids],set(subsets['commercial47']))}
        for a,run in result['runs'].items()}} for key,ids in subsets.items()}
    e.save(targets['STATS'],e.sealed(stats),exclusive=True)
    e.save(targets['REVIEW'],e.sealed({'plan_sha256':p['sha256'],'runs':review,
        'diagnostics_only':list(e.cohort()['diagnostics_only']),
        'interpretation':'Plan ACCEPT/silence is not proof of model validity; inspect recorded failure metrics. Visible actions are not IM delivery.'}),exclusive=True)
    e.save(targets['SUBSETS'],e.sealed({'groups':groups,'calls_performed_by_analysis':0,
        'warning':'Inherited layer names are not cohort sizes: use actual_expected_count and missing_cases. Historical outputs are saved runs, not simultaneous controls.'}),exclusive=True)
    print({a:v['transport'] for a,v in stats['runs'].items()})


if __name__=='__main__': main()
