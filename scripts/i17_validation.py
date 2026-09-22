"""Offline I17 structural audit. No semantic grading or model calls."""
from collections import Counter
from pathlib import Path
from scripts import i17_eval as e
from gmagent.lifecycle_contract.instruction_context import planning_view, CONTRACT


def main():
    root=e.ROOT/'eval_i17_20260922_fixed';p=e.validate(root/'plan.json',archived=True)
    diagnostics=set(e.cohort()['diagnostics_only']);counts={};versions=set()
    for arm in p['arms']:
        counts[arm]=Counter()
        for row in [r for r in p['schedule'] if r['arm']==arm]:
            receipt=e.verify(p,row);counts[arm]['conversations']+=1
            counts[arm]['model_valid']+=bool(receipt['audit']['model_run_valid'])
            for file in ('runtime_source_manifest.json','runtime_source_manifest_after.json'):
                versions.add(e.read(Path(row['output'])/file)['head'])
            effects=[__import__('json').loads(l) for l in
                (Path(row['output'])/'message_effects.jsonl').read_text(encoding='utf-8').splitlines()]
            counts[arm]['messages']+=len(effects)
            if row['case_id'] not in diagnostics:continue
            for effect in effects:
                snap=effect['snapshot_after_ingest_before_fixture_human_action']
                tasks=snap['tasks'];tasks=tasks if isinstance(tasks,list) else list(tasks.values())
                byid={t['id']:t for t in tasks}
                for task in tasks:
                    if task.get('text_instruction_contract')==CONTRACT:
                        planning_view(task);counts[arm]['valid_native_task_snapshots']+=1
                for agent in snap['agent_tasks']:
                    source=byid[agent['source_task_id']]
                    assert agent['source_task_revision']==source['revision']
                    if agent.get('text_instruction_contract')==CONTRACT:
                        payload=planning_view(agent)
                        assert 'oneshot_request' not in payload and 'oneshot_request' in agent
                        assert all(agent[f]==source[f] for f in ('title','objective','deliverable'))
                        counts[arm]['valid_native_queued_snapshots']+=1
            final=effects[-1]['snapshot_after_ingest_before_fixture_human_action']
            counts[arm]['diagnostic_final_tasks']+=len(final['tasks'])
            counts[arm]['diagnostic_final_agent_tasks']+=len(final['agent_tasks'])
    assert versions=={p['runtime']['head']}
    old=e.read(e.ROOT/'eval_i17_20260922_run/plan.json')
    aborted={a:e.read(e.ROOT/'eval_i17_20260922_run'/a/'budget.json') for a in p['arms']}
    live={a:e.read(root/a/'budget.json') for a in p['arms']}
    cumulative={a:{k:aborted[a][k]+live[a][k] for k in
        ('physical_requests','reported_total_tokens','charged_tokens')} for a in p['arms']}
    assert all(v['physical_requests']<=1100 and v['charged_tokens']<=6000000 for v in cumulative.values())
    result={'schema':'i17-structural-audit.1','runtime_commit':p['runtime']['head'],
        'plan_sha256':p['sha256'],'bundle_sha256':p['bundle_sha256'],
        'counts':{a:dict(v) for a,v in counts.items()},'cumulative_cost_including_aborted':cumulative,
        'aborted_plan_sha256':old['sha256'],'aborted_runtime':old['runtime']['head'],
        'aborted_reason':'HTTP400: Required properties must match all properties in the object',
        'calls_performed_by_validation':0,
        'limits':'Queued synthetic diagnostics only; mirror equality is not semantic accuracy. No Agent/IM execution. HTTP400 usage unknown; reported and reserved tokens differ.'}
    e.save(e.ROOT/'reports/I17_20260922_VALIDATION.json',e.sealed(result),exclusive=True)
    print(result)


if __name__=='__main__':main()
