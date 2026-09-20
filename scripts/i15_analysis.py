"""Offline complete-cohort analysis. No LLM calls, score changes or runtime writes."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from scripts import i15_eval as experiment
from experiments.independent_entry_i12 import analysis as previous
from scripts.i14_eval.analysis import turn_review
from scripts.i14r9_prompt_scope_audit import requests, response_wire
from audit_n123_transport import rows

ROOT = experiment.ROOT


def compare_requests(plan, left, right):
    summary, details = defaultdict(Counter), []
    directories = {(r['arm'], r['case_id']): Path(r['output']) for r in plan['schedule']}
    for cid in plan['case_ids']:
        before, after = (requests(directories[a, cid]) for a in (left, right))
        for key in sorted(before.keys() & after.keys()):
            a, b = before[key], after[key]
            ra, rb = a['request'], b['request']
            prompt = lambda r: [m for m in r.get('messages', []) if m['role'] == 'system']
            item = {'case_id': cid, 'message_id': key[0], 'stage': '|'.join(key[1]),
                'same_system_prompt': prompt(ra) == prompt(rb),
                'same_schema': ra.get('tools') == rb.get('tools'),
                'same_full_request': ra == rb,
                'same_first_response_message': response_wire(a) == response_wire(b)}
            count = summary[item['stage']]
            count['aligned_first_calls'] += 1
            for field in ('same_system_prompt', 'same_schema', 'same_full_request', 'same_first_response_message'):
                count[field] += int(item[field])
            count['identical_request_different_output'] += int(item['same_full_request'] and not item['same_first_response_message'])
            details.append(item)
    return {'counts': {k: dict(v) for k, v in summary.items()}, 'records': details,
        'limits': ['Aligned first requests only; retries/missing stages are not matched.',
            'Different wording is not necessarily a different action; matching system prompts do not imply matching conversation state.',
            'OFF retains current safety/protocol patches and is not original V696.']}


def analyze(plan):
    if (Path(plan['output'])/'scheduler.lock').exists():
        raise ValueError('campaign_still_running')
    completed = rows(Path(plan['output'])/'schedule.jsonl')
    expected = [(r['arm'], r['case_id']) for r in plan['schedule']]
    if [(r['arm'], r['case_id']) for r in completed] != expected:
        raise ValueError('all105_first_attempts_required')
    stats, review = {}, {}
    for arm in plan['arms']:
        with patch.object(previous.recorded, 'verify_resume', experiment.verify):
            result = previous.recorded.audit_arm(plan, arm)
        ledger = experiment.read(plan['arm_ledgers'][arm])
        for key in ('physical_requests', 'reported_total_tokens'):
            if ledger[key] != result['transport'][key]:
                raise ValueError('ledger_disagreement:' + arm + key)
        if ledger.get('stop_reason') or ledger['charged_tokens'] != ledger['reported_total_tokens']:
            raise ValueError('budget_or_usage_not_complete')
        stats[arm] = {**result, 'ledger': ledger}
    actual_configs = Counter()
    unavailable_calls = defaultdict(Counter)
    for row in plan['schedule']:
        turns, prior = [], []
        for effect in rows(Path(row['output'])/'message_effects.jsonl'):
            item = turn_review(effect, prior)
            turns.append(item)
            prior.extend(item['visible_actions'])
        review.setdefault(row['arm'], {})[row['case_id']] = turns
        for raw in rows(Path(row['output'])/'transport_raw_io.jsonl'):
            request = raw['request']
            if (request.get('model') != 'deepseek-v4-flash'
                    or request.get('thinking') != {'type': 'disabled'}
                    or request.get('temperature') != 0):
                raise ValueError('actual_request_configuration_mismatch')
            actual_configs[str((request.get('model'), request.get('thinking'), request.get('temperature')))] += 1
            payload = json.loads(request['messages'][-1]['content'])
            if payload.get('independent_entry_availability'):
                unavailable_calls[row['arm']]['actual_model_calls'] += 1
                responses = response_wire(raw)
                proposals = [f.get('arguments') for choice in responses for f in choice['functions']]
                pure_handoff = len(proposals) == 1 and isinstance(proposals[0], dict) and bool(proposals[0].get('message_results')) and all(
                    isinstance(r, dict) and r.get('handoff') is True and set(r) == {'message_index', 'handoff'}
                    for r in proposals[0].get('message_results', []))
                unavailable_calls[row['arm']]['raw_handoff_only_responses'] += int(pure_handoff)
    return {'schema': 'i15-offline-evidence.1', 'plan_sha256': plan['sha256'],
        'runtime_commit': plan['runtime']['head'], 'calls_performed_by_analysis': 0,
        'actual_request_configurations': dict(actual_configs), 'runs': stats,
        'ambiguous_directory_entry_calls': {k: dict(v) for k, v in unavailable_calls.items()},
        'request_comparisons': {a+'__'+b: compare_requests(plan, a, b) for a, b in
            [('GUARDED_OFF', 'ENTRY_ONLY'), ('ENTRY_ONLY', 'ENTRY_LIFECYCLE')]},
        'limitations': ['35 registered cases x 3 arms, one attempt per arm; not a full119 result.',
            'Historical saved outputs are not fresh simultaneous controlled baseline calls.',
            'Visible actions and exact text repetition are evidence, not semantic correctness or real IM delivery.']}, review


def main():
    plan = experiment.validate(ROOT/'eval_i15_20260920/plan.json', archived=True)
    prefix = ROOT/'reports/I15_35_20260920'
    outputs = {key: Path(str(prefix)+'_'+key+'.json') for key in ('RESULT', 'STATS', 'REVIEW', 'SUBSETS')}
    if any(p.exists() for p in outputs.values()):
        raise ValueError('fresh_report_paths_required')
    stats, review = analyze(plan)
    command = [sys.executable, '-B', '-X', 'utf8', 'scripts/narrow_focus_eval.py', 'score',
        '--bundle', plan['bundle'], '--reference', 'ENTRY_ONLY', '--report', str(outputs['RESULT'])]
    for arm in plan['arms']:
        command += ['--run', arm+'='+str(Path(plan['output'])/arm)]
    history = {k: v for k, v in previous.HISTORY.items() if k.startswith('V696')}
    history['I14R9_PC1'] = ROOT/'eval_i14_r9_20260920/full119/I14R9_PC1'
    for label, path in history.items():
        command += ['--historical', label+'='+str(path)]
    subprocess.run(command, cwd=ROOT, check=True)
    sys.path.insert(0, str(experiment.common.SOURCE/'scripts'))
    from calibration_compare import summarize_rows
    score = experiment.read(outputs['RESULT'])
    bundle = experiment.read(plan['bundle'])
    original = experiment.read(experiment.common.BUNDLE)
    subsets = {k: v['case_ids'] for k, v in bundle['calibration']['layers'].items()
        if k in {'full119', 'full95', 'one_shot_agent_first11', 'post_dispatch_lifecycle13', 'commercial47'}}
    subsets.update(directory11=bundle['i15_provenance']['directory11'],
        proactive8=original['calibration']['layers']['focus_proactive8']['case_ids'])
    commercial = set(subsets['commercial47'])
    groups = {group: {'expected_case_ids': ids, 'actual_expected_count': len(ids), 'runs': {
        arm: {'missing_cases': sorted(set(ids)-{r['case_id'] for r in run['case_results']}),
            'summary': summarize_rows([r for r in run['case_results'] if r['case_id'] in ids], commercial)}
        for arm, run in score['runs'].items()}} for group, ids in subsets.items()}
    experiment.save(outputs['SUBSETS'], experiment.sealed({'groups': groups,
        'warning': 'Layer identifiers are inherited names, not actual cohort sizes. Use actual_expected_count. Do not compare missing historical examples as successes.'}), exclusive=True)
    experiment.save(outputs['STATS'], experiment.sealed(stats), exclusive=True)
    experiment.save(outputs['REVIEW'], experiment.sealed({'plan_sha256': plan['sha256'], 'runs': review}), exclusive=True)
    print({a: {'fully_processed': r['fully_processed_conversations'], 'transport': r['transport']} for a, r in stats['runs'].items()})


if __name__ == '__main__':
    main()
