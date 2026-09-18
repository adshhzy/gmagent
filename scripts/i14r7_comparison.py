"""Offline reproducible numeric comparison; semantic assessments stay explicit."""
from collections import Counter
import statistics
from scripts.i14r7_completion_evidence import ROOT, rows
from scripts.interaction_acceptability_eval import read, save

def main():
    stats={}
    for r in (3,4,5,6,7):
        prefix=f'I14R{r}'
        s=read(ROOT/f'reports/{prefix}_MAIN19_20260918_STATS.json') if r>=5 else read(ROOT/f'reports/{prefix}_MAIN19_20260917_STATS.json')
        v=s['runs'][prefix+'_PC1']
        stats[prefix]={k:v[k] for k in ('transport','stages')}
    result=read(ROOT/'reports/I14R7_MAIN19_20260918_RESULT.json')
    candidate=result['runs']['I14R7_PC1']
    baseline=result['runs']['I14R6_PC1']
    case_delta=[]
    old={c['case_id']:c for c in baseline['case_results']}
    for c in candidate['case_results']:
        p=old[c['case_id']]
        case_delta.append({'case_id':c['case_id'],'r6':p['total_score'],'r7':c['total_score'],
            'delta':round(c['total_score']-p['total_score'],3)})
    phases={}
    for r in (5,6,7):
        data=[]
        for path in (ROOT/f'eval_i14_r{r}_20260918/main19/I14R{r}_PC1').glob('c*/transport_phases.jsonl'):
            data+=rows(path)
        def phase(name):
            values=[x['timing']['phase_ms'][name] for x in data if name in x['timing'].get('phase_ms',{})]
            return {'n':len(values),'median_ms':statistics.median(values),'sum_ms':sum(values)}
        phases[f'I14R{r}']={'physical_posts':len(data),'scope_counts':dict(Counter(x['timing'].get('connection_scope','pre_scope_telemetry') for x in data)),
            'phases':{k:phase(k) for k in ('connect','tls','receive_headers','body')}}
    p8={}
    for name in ('V696_best_20260828','V696_CAL20260912','saved_I14R3','saved_I14R4','I14R5_PC1','I14R6_PC1','I14R7_PC1'):
        p8[name]=result['runs'][name]['layers']['focus_proactive8']
    evidence=read(ROOT/'reports/I14R7_COMPLETION_EVIDENCE_20260918.json')
    bench=read(ROOT/'eval_i14_r7_transport_20260918/summary.json')
    all_a1=read(ROOT/'reports/ACCEPTABILITY_I14R7_20260918_COMPARISON.json')
    save(ROOT/'reports/I14R7_COMPARISON_20260918.json',{
        'schema':'i14r7-numeric-comparison.1','runtime_commit':evidence['runtime']['head'],
        'main19_latency_tokens_stages':stats,'main19_case_score_changes':sorted(case_delta,key=lambda x:x['delta']),
        'legacy_p8':p8,'a1_same24':all_a1['panels']['combined_available'],
        'a1_p8':all_a1['panels']['focus_proactive8'],
        'transport_phases_main19':phases,'transport_ab':bench,
        'all_paid_posts':evidence['total']['physical_posts']+bench['posts'],
        'all_paid_total_tokens':evidence['total']['total_tokens']+bench['total_tokens'],
        'limits':['Historical data rescored, not contemporaneously rerun.',
                  'Old external-action selector undercounts paired dispatch+reply; A1 is separate and evidence-bound.',
                  'Small AB transport sample does not isolate provider generation or production queue latency.']})
    print({'case_delta':case_delta,'phases':phases,'total':evidence['total']})

if __name__=='__main__': main()
