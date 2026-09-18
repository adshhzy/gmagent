"""Create allowlisted, offline completion/attempt/state evidence for the frozen I14r7 run."""
from collections import Counter
import json
from pathlib import Path

from scripts.interaction_acceptability_eval import read, save, file_hash, digest

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'eval_i14_r7_20260918'
AGENT_FIELDS = ('id', 'source_task_id', 'target_agent', 'status', 'execution_status',
                'source_task_revision', 'execution_applied_revision', 'dispatch_ready',
                'last_error', 'latest_result_summary', 'result_artifacts')
TASK_FIELDS = ('id', 'revision', 'status', 'title', 'objective', 'deliverable', 'execution_owner',
               'scope', 'constraints', 'acceptance_criteria', 'dependencies', 'risks')


def rows(path):
    return [json.loads(l) for l in path.read_text(encoding='utf-8').splitlines() if l.strip()]


def compact(value, fields):
    return {k: value[k] for k in fields if k in value}


def tools_shape(row):
    calls = row.get('response', {}).get('choices', [{}])[0].get('message', {}).get('tool_calls', [])
    return {'count': len(calls), 'names': [c.get('function', {}).get('name') for c in calls]}


def main():
    plan = read(RUN/'plan.json')
    schedule = rows(RUN/'schedule.jsonl')
    assert len(schedule) == 33 and all(s['process_exit_code'] == 0 for s in schedule)
    assert not (RUN/'i14_suite.lock').exists()
    total, knobs = Counter(), Counter()
    suites, feedback, audit, hashes = {}, [], [], {}
    for entry in plan['entries']:
        folder = Path(entry['output'])
        path = folder/'transport_raw_io.jsonl'
        raw = rows(path)
        hashes[str(path.relative_to(ROOT))] = file_hash(path)
        effects = rows(folder/'message_effects.jsonl') if (folder/'message_effects.jsonl').exists() else []
        if effects:
            hashes[str((folder/'message_effects.jsonl').relative_to(ROOT))] = file_hash(folder/'message_effects.jsonl')
        for r in raw:
            request, response = r['request'], r['response']
            knobs[(request.get('model'), str(request.get('thinking')), request.get('temperature'))] += 1
            u = response['usage']
            for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_cache_hit_tokens'):
                total[key] += u[key]
            total['physical_posts'] += 1
            for m in request.get('messages', []):
                try:
                    payload = json.loads(m.get('content', ''))
                except (ValueError, TypeError):
                    continue
                fb = payload.get('structured_retry_feedback', {}) if isinstance(payload, dict) else {}
                if not fb.get('tool_contract'):
                    continue
                prior = next(p for p in raw if p['sequence'] == r['sequence']-1)
                effect = next(e for e in effects if e['first_request_sequence'] <= r['sequence'] <= e['last_request_sequence'])
                feedback.append({'suite': entry['suite'], 'case_id': entry['case_id'],
                    'request_sequence': r['sequence'], 'feedback': fb,
                    'previous_shape': tools_shape(prior), 'new_shape': tools_shape(r),
                    'system_and_schema_unchanged': request['tools'] == prior['request']['tools'] and request['messages'][0] == prior['request']['messages'][0],
                    'request_changed': digest(request) != digest(prior['request']),
                    'physical_posts_in_message': effect['physical_requests'], 'message_wall_ms': effect['wall_duration_ms'],
                    'ingest_exception': effect['exception_type'],
                    'public_actions': [compact(a, ('action','external_action','should_speak','message_draft')) for a in effect['public_actions_this_message']],
                    'feedback_usage': u})
        for e in effects:
            s = e['snapshot_after_ingest_before_fixture_human_action']
            audit.append({'suite': entry['suite'], 'case_id': entry['case_id'], 'message_id': e['runtime_message_id'],
                'input': compact(e['input'], ('id','text')), 'physical_posts': e['physical_requests'],
                'wall_duration_ms': e['wall_duration_ms'], 'exception': e['exception_type'],
                'public_actions': [compact(a, ('action','external_action','should_speak','message_draft','agent_task_ids')) for a in e['public_actions_this_message']],
                'tasks': [compact(t, TASK_FIELDS) for t in s['tasks']],
                'agent_tasks': [compact(a, AGENT_FIELDS) for a in s['agent_tasks']],
                'lifecycle_evidence': s.get('action_plans', [])[-1:] and [compact(s['action_plans'][-1], ('status','execution_actions'))]})
    for suite in sorted({e['suite'] for e in plan['entries']}):
        stats = read(ROOT/f'reports/I14R7_{suite.upper()}_20260918_STATS.json')['runs']['I14R7_PC1']
        ledger = read(RUN/suite/'budget.json')
        assert ledger['blocked_attempts'] == 0 and ledger['stop_reason'] is None
        assert ledger['physical_requests'] == stats['transport']['physical_requests']
        suites[suite] = {'transport': stats['transport'], 'ledger': ledger,
            'valid_cases': sum(c['model_run_valid'] for c in stats.get('case_completion', [])) if suite != 'batch2' else None}
    assert len(audit) == 104 and total['physical_posts'] == sum(s['ledger']['physical_requests'] for s in suites.values())
    assert sum(s['ledger']['reported_total_tokens'] for s in suites.values()) == total['total_tokens']
    assert all(k == ('deepseek-v4-flash', "{'type': 'disabled'}", 0.0) for k in knobs)
    save(ROOT/'reports/I14R7_COMPLETION_EVIDENCE_20260918.json', {
        'schema': 'i14r7-completion-evidence.1', 'runtime': plan['runtime'], 'plan_sha256': plan['sha256'],
        'schedule_count': len(schedule), 'schedule_exit_codes': dict(Counter(s['process_exit_code'] for s in schedule)),
        'total': dict(total), 'cache_hit_ratio': total['prompt_cache_hit_tokens']/total['prompt_tokens'],
        'model_parameters_checked_posts': total['physical_posts'], 'model': 'deepseek-v4-flash', 'thinking': 'disabled',
        'suites': suites, 'protocol_feedback_events': feedback, 'source_hashes': hashes,
        'limits': ['No new paid calls; no IM/Agent execution.', 'Recovery observations are not a reliability guarantee.',
                   'First malformed envelope remains failed; final recovery is separate.', 'Existing lossless JSON representation parsing is unchanged.']})
    save(ROOT/'reports/I14R7_STATE_AUDIT_20260918.json', {'schema': 'i14r7-state-audit.1',
        'source_hashes': hashes, 'messages': audit, 'scope': '104 nonbatch turns; 5 batch messages separately in BATCH2_REVIEW. No accuracy pass inferred.'})
    print(json.dumps({'total': dict(total), 'feedback': len(feedback), 'nonbatch_messages':len(audit)}))


if __name__ == '__main__':
    main()
