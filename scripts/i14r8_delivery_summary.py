"""Offline delivery evidence summary. Reads immutable runs; makes no model calls."""
from collections import Counter, defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from narrow_focus_eval import transport_metrics
from interaction_acceptability_eval import read, save

ROOT = Path(__file__).resolve().parents[1]


def main():
    evidence = read(ROOT/'reports/I14R8_COMPLETION_EVIDENCE_20260918.json')
    result = read(ROOT/'reports/I14R8_FULL119_20260918_RESULT.json')
    checks = evidence['case_checks']
    full = [c for c in checks if c['suite'] == 'full119']
    assert len(checks) == 128 and len(full) == 119
    failures = []
    for c in full:
        if c.get('model_run_valid'):
            continue
        artifact = read(c['artifact'])
        errors = [{k: v for k, v in row.items() if k in (
            'action_decision_error', 'action_arbiter_error', 'action_revision_error', 'error') and v}
            for row in artifact['snapshot'].get('llm_calls', [])]
        failures.append(dict(case_id=c['case_id'], conversation_complete=c['conversation_complete'],
            ingest_exceptions=c.get('ingest_exceptions'), model_errors=[e for e in errors if e]))
    stages, recovery = defaultdict(Counter), defaultdict(Counter)
    fields = ('physical_posts', 'observed_message_stage_groups', 'first_raw_schema_valid_groups',
        'additional_posts_beyond_first_per_message_stage', 'input_tokens', 'output_tokens', 'reported_total_tokens')
    for segment in evidence['stage_segments_full119']:
        for label, stage in segment['stages'].items():
            stages[label].update({k: stage.get(k, 0) for k in fields})
        for label, values in segment['classified_recovery_costs'].items():
            recovery[label].update({k: values.get(k, 0) for k in fields})
    subset_transport = {s: transport_metrics(ROOT/f'eval_i14_r8_joined_20260918/{s}/I14R8_PC1')
        for s in ('main19', 'heldout5')}
    layers = {name: {layer: data['all_submissions'] for layer, data in run['layers'].items()}
        for name, run in result['runs'].items()}
    candidate = result['runs']['I14R8_PC1']
    valid95 = {c['case_id'] for c in candidate['case_results'] if c['model_run_valid']} & set(
        candidate['layers']['full95']['expected_case_ids'])
    survivor_comparison = {}
    for name, run in result['runs'].items():
        selected = [c for c in run['case_results'] if c['case_id'] in valid95]
        survivor_comparison[name] = dict(cases=len(selected), mean=sum(c['total_score'] for c in selected)/len(selected))
    diagnostic = {}
    for suite in ('BATCH2', 'NOTICE1', 'BOUNDARY6_R1'):
        data = read(ROOT/f'reports/I14R8_{suite}_20260918_REVIEW.json')['runs']['I14R8_PC1']
        diagnostic[suite] = {}
        for case, record in data.items():
            turns = []
            for turn in record['turns']:
                plan = turn.get('final_plan') or {}
                turns.append(dict(message_id=turn['message_id'], input=turn.get('input'),
                    replies=[a.get('message_draft') for a in turn.get('visible_actions', [])],
                    plan_status=turn.get('plan_status'),
                    execution_actions=[a['action'] for a in plan.get('execution_actions', [])],
                    agent_tasks=[{k: a.get(k) for k in ('id', 'status', 'execution_status', 'source_task_revision')}
                        for a in turn.get('state_after', {}).get('agent_tasks', [])]))
            diagnostic[suite][case] = dict(receipt=record['receipt'], turns=turns,
                warning='Batch rows use a different projection; empty compact replies do not mean silence. See original REVIEW.')
    output = dict(schema='i14r8-delivery-summary.1', model_calls_performed=0,
        runtime_head=evidence['runtime']['head'], recommendation='V6.9.6 conservative integration-test baseline; I14r8 not promoted',
        completion=dict(attempted=128, full119_complete=sum(c['conversation_complete'] for c in full),
            full119_model_valid=sum(c['model_run_valid'] for c in full),
            observed_full119_messages=sum(c['observed_messages'] for c in full),
            unprocessed_full119_messages=sum(c['unprocessed_messages'] for c in full)),
        core128_tokens=evidence['totals'], layers=layers, stages=dict(stages), recovery=dict(recovery),
        full119_transport=candidate['transport'], subset_transport=subset_transport, failures=failures,
        exploratory_survivor_full95=survivor_comparison,
        survivor_warning='Selection conditioned on candidate validity; descriptive only, not replacement full score.',
        diagnostic=diagnostic,
        limits=['Historical versions are archived rescoring, not fresh same-time A/B.',
            'A1 review covers 24 cases only, not full119.', 'No real IM/Agent completion or production load validation.'])
    save(ROOT/'reports/I14R8_DELIVERY_SUMMARY_20260918.json', output)
    print(output['completion'])
    print(survivor_comparison)
    print(dict(stages))
    print(dict(recovery))


if __name__ == '__main__':
    main()
