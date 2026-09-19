"""Compare actual first requests per message/stage, not inferred prompt similarity."""
from collections import Counter, defaultdict
import json
from pathlib import Path
from scripts.interaction_acceptability_eval import read, save, digest
from scripts.i14r7_completion_evidence import rows

ROOT = Path(__file__).resolve().parents[1]


def response_wire(record):
    result = []
    for choice in record['response'].get('choices', []):
        message = choice.get('message') or {}
        functions = []
        for call in message.get('tool_calls') or []:
            function = call.get('function') or {}
            arguments = function.get('arguments')
            try: arguments = json.loads(arguments)
            except (ValueError, TypeError): pass
            functions.append({'name':function.get('name'), 'arguments':arguments})
        result.append({'content':message.get('content'), 'functions':functions, 'refusal':message.get('refusal')})
    return result  # Ignore generated tool-call IDs and JSON whitespace only.


def requests(folder):
    raw_path = folder/'transport_raw_io.jsonl'
    raw = {r['sequence']:r for r in rows(raw_path)} if raw_path.exists() else {}
    result = {}
    for effect in rows(folder/'message_effects.jsonl'):
        for sequence in range(effect['first_request_sequence'], effect['last_request_sequence']+1):
            record = raw.get(sequence)
            if not record: continue
            request = record['request']
            names = tuple(t['function']['name'] for t in request.get('tools', []))
            key = (effect['runtime_message_id'], names)
            if key not in result: result[key] = record
    return result


def main():
    base = ROOT/'eval_i14_r9_20260920'
    plan = read(base/'plan.json')
    assert not (base/'i14_suite.lock').exists() and len(rows(base/'schedule.jsonl')) == 128
    counts, details = defaultdict(Counter), []
    for entry in plan['entries']:
        if entry['suite'] != 'full119': continue
        folder = Path(entry['output'])
        old = ROOT/'eval_i14_r8_joined_20260918/full119/I14R8_PC1'/folder.name
        assert read(old/'input.json')['case'] == read(folder/'input.json')['case']
        before, after = requests(old), requests(folder)
        for key in before.keys() & after.keys():
            a,b = before[key], after[key]
            ra,rb = a['request'], b['request']
            prompt = lambda r:[m for m in r.get('messages', []) if m['role']=='system']
            result = {'case_id':entry['case_id'],'message_id':key[0],'stage':list(key[1]),
                'same_system_prompt':prompt(ra)==prompt(rb), 'same_schema':ra.get('tools')==rb.get('tools'),
                'same_full_request':ra==rb,
                'same_first_response_message':response_wire(a)==response_wire(b),
                'before_request_sha256':digest(ra), 'after_request_sha256':digest(rb)}
            stage='|'.join(key[1]);counts[stage]['aligned_first_calls']+=1
            for field in ('same_system_prompt','same_schema','same_full_request','same_first_response_message'):
                counts[stage][field]+=int(result[field])
            if result['same_full_request'] and not result['same_first_response_message']:
                counts[stage]['identical_request_different_output']+=1
            details.append(result)
    save(ROOT/'reports/I14R9_PROMPT_SCOPE_AUDIT_20260920.json', {
        'schema':'i14r9-actual-request-comparison.1','counts':{k:dict(v) for k,v in counts.items()},
        'records':details, 'calls_performed':0,
        'limits':['Only aligned first message/stage calls; retries and missing stages remain outside this diagnostic.',
            'Wire comparison ignores tool-call IDs/JSON whitespace; free-text wording differences do not necessarily mean different actions.',
            'Identical input/different output demonstrates service variability, not equivalence of all later conversation states.',
            'Different system prompt is expected on lifecycle turns; this is not evidence that every score change was caused by it.']})
    print({k:dict(v) for k,v in counts.items()})


if __name__ == '__main__': main()
