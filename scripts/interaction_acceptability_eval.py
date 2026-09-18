"""Offline, evidence-bound three-axis review. Never rewrites gold or runtime output."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

VERSIONS = ('V696_best_20260828', 'V696_CAL20260912', 'saved_I14R3', 'saved_I14R4', 'I14R5_PC1')
AXES = {
    'timing': {'appropriate', 'unnecessary', 'inappropriate', 'uncertain'},
    'content': {'supported', 'unsupported', 'uncertain', 'not_applicable'},
    'execution': {'correct', 'incorrect', 'unverified', 'not_applicable'},
}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def inventory(paths, versions=VERSIONS, reference_version='I14R5_PC1'):
    cases, sources = [], {}
    for path in paths:
        report = read(path)
        sources[str(Path(path).resolve())] = file_hash(path)
        for version in versions:
            run = report['runs'][version]
            artifacts = {}
            for source in run['source_artifacts']:
                artifact = read(source)
                artifacts[artifact['summary']['case_id']] = (source, artifact)
            for score in run['case_results']:
                cid = score['case_id']
                source, artifact = artifacts[cid]
                snapshot = artifact['snapshot']
                proactive = score['sections']['proactive_collaboration']
                unexpected = {e['decision_id'] for e in proactive['unexpected_interventions']}
                events = []
                for decision in snapshot.get('decisions', []):
                    external = decision.get('external_action') not in (None, '', 'none')
                    if not (external or decision.get('should_speak') or decision.get('action') == 'execute_agent'):
                        continue
                    event = {k: decision.get(k) for k in (
                        'id', 'message_id', 'action', 'external_action', 'should_speak',
                        'message_draft', 'agent_task_ids', 'execution_kind', 'action_plan_id')}
                    event['old_unexpected'] = decision['id'] in unexpected
                    event['fingerprint'] = digest(event)
                    events.append(event)
                cases.append({'key': version + '/' + cid, 'version': version, 'case_id': cid,
                    'source': source, 'source_sha256': file_hash(source),
                    'inputs': [{k: m.get(k) for k in ('id', 'author', 'text')} for m in snapshot['messages']],
                    'events': events, 'opportunities': proactive['opportunities'],
                    'legacy': {k: score.get(k) for k in ('total_score', 'strict_gold_pass', 'model_run_valid')},
                    'legacy_interventions': proactive['intervention_counts'],
                    'final_tasks': snapshot.get('tasks', []),
                    'final_agent_tasks': snapshot.get('agent_tasks', []),
                    'plans': snapshot.get('action_plans', []),
                    'llm_failure_count': score.get('reliability', {}).get('failed_calls'),
                })
    if len({c['key'] for c in cases}) != len(cases):
        raise ValueError('duplicate_case')
    body = {'schema': 'interaction-acceptability-inventory.1', 'sources': sources, 'cases': cases,
            'versions': list(versions), 'reference_version': reference_version}
    return {**body, 'sha256': digest(body)}


def evaluate(inv, review):
    if inv['sha256'] != digest({k: v for k, v in inv.items() if k != 'sha256'}):
        raise ValueError('inventory_changed')
    if review['inventory_sha256'] != inv['sha256']:
        raise ValueError('review_inventory_mismatch')
    for path, sha in inv['sources'].items():
        if file_hash(path) != sha:
            raise ValueError('source_report_changed')
    contract = Path(review['contract'])
    if not contract.is_absolute():
        contract = Path(__file__).resolve().parents[1] / contract
    if file_hash(contract) != review['contract_sha256']:
        raise ValueError('review_contract_changed')
    annotations = review['cases']
    if set(annotations) != {c['key'] for c in inv['cases']}:
        raise ValueError('review_population_mismatch')
    result = []
    for case in inv['cases']:
        if file_hash(case['source']) != case['source_sha256']:
            raise ValueError('source_artifact_changed')
        note = annotations[case['key']]
        if set(note['events']) != {e['id'] for e in case['events']}:
            raise ValueError('event_review_coverage')
        counts = {axis: Counter() for axis in AXES}
        acceptable, problematic, uncertain = 0, 0, 0
        for event in case['events']:
            item = note['events'][event['id']]
            if item['fingerprint'] != event['fingerprint'] or not item.get('reason'):
                raise ValueError('review_not_bound_to_evidence')
            for axis, allowed in AXES.items():
                if item.get(axis) not in allowed:
                    raise ValueError('invalid_review_axis')
                counts[axis][item[axis]] += 1
            bad = item['timing'] in {'unnecessary', 'inappropriate'} or item['content'] == 'unsupported' or item['execution'] == 'incorrect'
            unknown = item['timing'] == 'uncertain' or item['content'] == 'uncertain' or item['execution'] == 'unverified'
            problematic += int(bad)
            uncertain += int(not bad and unknown)
            acceptable += int(not bad and not unknown)
        dispatch_windows = []
        for plan in case['plans']:
            if plan.get('status') != 'ACCEPT' or not any(
                e.get('action') in {'dispatch_agent', 'execute_agent', 'invoke_agent'} for e in plan.get('execution_actions', [])
            ):
                continue
            linked = [e for e in case['events'] if e['message_id'] == plan['message_id']]
            dispatch_windows.append({'message_id': plan['message_id'],
                'visible_receipt': any(e.get('should_speak') and e.get('message_draft') for e in linked),
                'scope': 'same-turn visible receipt presence, not correctness or delivery'})
        opportunities = []
        overrides = note.get('opportunities', {})
        if set(overrides) - {o['id'] for o in case['opportunities']}:
            raise ValueError('unknown_opportunity')
        for old in case['opportunities']:
            current = overrides.get(old['id'])
            if current:
                if current.get('status') not in {'satisfied', 'missed', 'unverified'} or not current.get('reason'):
                    raise ValueError('invalid_opportunity_review')
                ids = current.get('evidence_events', [])
                if not set(ids) <= set(note['events']) or (current['status'] == 'satisfied' and not ids):
                    raise ValueError('opportunity_without_event_evidence')
            opportunities.append({'id': old['id'], 'level': old['requirement_level'],
                'old_status': old['status'], 'new_status': current['status'] if current else old['status'],
                'changed': bool(current), 'review': current})
        result.append({'key': case['key'], 'version': case['version'], 'case_id': case['case_id'],
            'legacy': case['legacy'], 'legacy_interventions': case['legacy_interventions'],
            'events': len(case['events']), 'dimensions': {k: dict(v) for k, v in counts.items()},
            'acceptable': acceptable, 'problematic': problematic, 'uncertain': uncertain,
            'opportunities': opportunities, 'dispatch_receipt_windows': dispatch_windows,
            'notes': note.get('notes', [])})
    return {'schema': 'interaction-acceptability-result.1', 'inventory_sha256': inv['sha256'],
        'review_sha256': digest(review), 'llm_calls': 0, 'mode': 'archived_output_rescore_not_fresh_model_run',
        'reviewer': review['reviewer'], 'cases': result,
        'limits': ['Assistant semantic review, not human-panel ground truth.',
                   'Execution correct means recorded initiation/update only, not external completion.',
                   'Unknown is not pass. Legacy scores unchanged. No composite replacement score.']}


def summarize(result, inv, review):
    if result['inventory_sha256'] != inv['sha256'] or result['review_sha256'] != digest(review):
        raise ValueError('summary_evidence_mismatch')
    panels = {}
    for source in inv['sources']:
        report = read(source)
        current = report['runs'][inv.get('reference_version', 'I14R5_PC1')]
        panels[Path(source).stem] = {c['case_id'] for c in current['case_results']}
        for layer in ('focus_proactive8', 'one_shot_agent_first11', 'post_dispatch_lifecycle13'):
            panels.setdefault(layer, set()).update(
                set(current['layers'].get(layer, {}).get('expected_case_ids', [])) & panels[Path(source).stem])
    panels['combined_available'] = {c['case_id'] for c in result['cases']}
    output = {}
    evidence = {c['key']: c for c in inv['cases']}
    for panel, ids in panels.items():
        output[panel] = {}
        for version in inv.get('versions', VERSIONS):
            cases = [c for c in result['cases'] if c['version'] == version and c['case_id'] in ids]
            dims = {k: Counter() for k in AXES}
            public = {k: Counter() for k in AXES}
            for c in cases:
                for k in AXES:
                    dims[k].update(c['dimensions'][k])
                for e in evidence[c['key']]['events']:
                    if e.get('should_speak') and e.get('message_draft'):
                        for k in AXES:
                            public[k][review['cases'][c['key']]['events'][e['id']][k]] += 1
            required = [o for c in cases for o in c['opportunities'] if o['level'] == 'required']
            receipts = [w for c in cases for w in c['dispatch_receipt_windows']]
            output[panel][version] = {
                'covered_cases': len(cases), 'expected_cases': len(ids),
                'missing_case_ids': sorted(ids - {c['case_id'] for c in cases}),
                'legacy_mean': sum(c['legacy']['total_score'] for c in cases) / len(cases) if cases else None,
                'legacy_strict_passed': sum(bool(c['legacy']['strict_gold_pass']) for c in cases),
                'model_valid': sum(bool(c['legacy']['model_run_valid']) for c in cases),
                'legacy_unexpected': sum(c['legacy_interventions']['unexpected'] for c in cases),
                'events': sum(c['events'] for c in cases),
                'dimensions': {k: dict(v) for k, v in dims.items()},
                'public_reply_dimensions': {k: dict(v) for k, v in public.items()},
                'required_total': len(required),
                'required_old_status_counts': dict(Counter(o['old_status'] for o in required)),
                'required_new_status_counts': dict(Counter(o['new_status'] for o in required)),
                'same_turn_dispatch_windows': len(receipts),
                'same_turn_visible_receipts': sum(w['visible_receipt'] for w in receipts),
                'fully_acceptable_events': sum(c['acceptable'] for c in cases),
                'problematic_events': sum(c['problematic'] for c in cases),
                'uncertain_events': sum(c['uncertain'] for c in cases),
            }
    return {'schema': 'interaction-acceptability-comparison.1', 'panels': output,
        'inventory_sha256': inv['sha256'], 'review_sha256': digest(review),
        'mode': result['mode'], 'llm_calls': 0, 'limits': result['limits'],
        'warning': 'Missing cases are untested, not passes. Full satisfaction counts exclude partial windows. No causal latency or human acceptance claim.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['inventory', 'score', 'summary'])
    parser.add_argument('--source', action='append')
    parser.add_argument('--version', action='append')
    parser.add_argument('--reference-version', default='I14R5_PC1')
    parser.add_argument('--inventory')
    parser.add_argument('--review')
    parser.add_argument('--result')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    if args.command == 'inventory':
        result = inventory(args.source, args.version or VERSIONS, args.reference_version)
    elif args.command == 'score':
        result = evaluate(read(args.inventory), read(args.review))
    else:
        inv, review = read(args.inventory), read(args.review)
        verified = evaluate(inv, review)
        if verified != read(args.result):
            raise ValueError('saved_result_changed')
        result = summarize(verified, inv, review)
    save(args.output, result)
    print(json.dumps({'output': args.output, 'llm_calls': 0}))


if __name__ == '__main__':
    main()
