"""Frozen I17 paired evaluation; reuse transport/receipts, never runtime patches."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch
from scripts import i15_eval as old
from scripts.i17_fixtures import cohort

common, ROOT = old.common, old.ROOT
read, checked, save, sealed, file_hash = old.read, old.checked, old.save, old.sealed, old.file_hash
PARENT = 'a4da4e6b'
ARMS = {'I16_CONTROL':'i11', 'I17_INSTRUCTION':'i11'}
FLAGS = {a:{**old.FLAGS['ENTRY_ONLY'], 'GM_AGENT_LIFECYCLE_CONTRACT_VERSION':
    'i17' if a=='I17_INSTRUCTION' else 'i16'} for a in ARMS}
MAX_POSTS, MAX_TOKENS = 1091, 5934467  # Deduct worst prior-arm charges (9 POST / 65533 tokens).


def schedule(root, ids):
    arms=list(ARMS)
    return [{'arm':a,'case_id':cid,'output':str(root/a/f'c{i:03}')}
        for i,cid in enumerate(ids,1) for a in arms[i%2:]+arms[:i%2]]


def prepare(path):
    root=path.parent.resolve()
    if root.exists() and any(root.iterdir()): raise ValueError('fresh_campaign_required')
    b=cohort()
    with patch.object(common,'PARENT',PARENT):
        runtime,delta=common.source_manifest(ROOT),common.runtime_delta()
    if runtime['status']: raise ValueError('commit_runtime_before_freeze')
    sources=common.source_hashes()
    for f in ('scripts/i15_eval.py','scripts/i17_eval.py','scripts/i17_fixtures.py',
              'scripts/i14_eval/transport.py','tests/test_i17_instruction.py',
              'tests/test_i17_eval.py','docs/v696-i17-current-instruction.md'):
        path_source=ROOT/f; sources[str(path_source)]=file_hash(path_source)
    score=old.cohort()
    p=sealed({'schema':'i17-current-instruction.1','parent':PARENT,'runtime':runtime,'runtime_delta':delta,
        'source_hashes':sources,'bundle':str(root/'bundle.json'),'bundle_sha256':b['sha256'],
        'score_bundle':str(root/'score_bundle.json'),'score_bundle_sha256':score['sha256'],
        'case_ids':b['case_ids'],'arms':ARMS,'flags':FLAGS,'repeats':1,'concurrency':1,
        'output':str(root),'suite':'i17_35_plus6','schedule':schedule(root,b['case_ids']),
        'maximum_posts':MAX_POSTS,'maximum_tokens':MAX_TOKENS,
        'arm_ledgers':{a:str(root/a/'budget.json') for a in ARMS},
        'expected_conversations':82,'expected_messages':2*sum(len(c['messages']) for c in b['cases'].values()),
        'configuration':{'provider':'official_deepseek','model':'deepseek-v4-flash','thinking':'disabled','temperature':0},
        'failure_policy':'Complete all82 first attempts despite model negatives. Stop on provider/budget/source/unknown failures; no replay or budget reset.',
        'comparison':'41 paired; golden scores cover35 only; six diagnostics use actual continuous state and are not golden accuracy.',
        'external_effects':False})
    save(root/'bundle.json',b,exclusive=True);save(root/'score_bundle.json',score,exclusive=True)
    save(path,p,exclusive=True);return p


def validate(path, archived=False):
    p=checked(path); b=checked(Path(p['bundle']));root=Path(p['output'])
    if (p['schema']!='i17-current-instruction.1' or p['arms']!=ARMS or p['flags']!=FLAGS
        or b!=cohort() or p['case_ids']!=b['case_ids'] or p['bundle_sha256']!=b['sha256']
        or p['schedule']!=schedule(root,b['case_ids']) or p['expected_conversations']!=82
        or p['expected_messages']!=2*sum(len(c['messages']) for c in b['cases'].values())
        or p['concurrency']!=1 or p['repeats']!=1
        or p['arm_ledgers']!={a:str(root/a/'budget.json') for a in ARMS}
        or p['maximum_posts']!=MAX_POSTS or p['maximum_tokens']!=MAX_TOKENS
        or checked(Path(p['score_bundle']))!=old.cohort() or p['score_bundle_sha256']!=old.cohort()['sha256']):
        raise ValueError('frozen_contract_changed')
    if not archived:
        with patch.object(common,'PARENT',PARENT): common.validate_sources(p)
    return p


def verify(p,row):
    with patch.object(old,'FLAGS',FLAGS): return old.verify(p,row)


async def run_case(args):
    with patch.object(old,'validate',validate),patch.object(old,'FLAGS',FLAGS):
        return await old.run_case(args)


def run_all(args):
    p=validate(args.plan)
    if not args.paid_authorized: raise ValueError('paid_authorization_required')
    lock=Path(p['output'])/'scheduler.lock';token=secrets.token_hex(32)
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        os.write(fd,json.dumps({'token':token,'plan_sha256':p['sha256'],'pid':os.getpid()}).encode())
        for i,row in enumerate(p['schedule']):
            validate(args.plan);old.runner.hard_stop_check(old.selected(p,row['arm']))
            if Path(row['output']).exists(): verify(p,row);continue
            print('START',i+1,'/82',row['arm'],row['case_id'],flush=True)
            code=subprocess.call([sys.executable,'-B','-X','utf8','-m','scripts.i17_eval','run-case',
                '--plan',str(args.plan.resolve()),'--index',str(i),'--env-file',str(args.env_file),'--paid-authorized'],
                cwd=ROOT,env={**os.environ,old.TOKEN_ENV:token})
            common.append(Path(p['output'])/'schedule.jsonl',{**row,'exit_code':code})
            if code not in (0,1): return code
            verify(p,row)
        print('COMPLETE 82 first attempts',flush=True);return 0
    finally:
        os.close(fd);lock.unlink()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('prepare','run-all','run-case'))
    parser.add_argument('--plan',type=Path,default=ROOT/'eval_i17_20260922_fixed/plan.json')
    parser.add_argument('--index',type=int)
    parser.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    parser.add_argument('--paid-authorized',action='store_true');parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.command=='prepare': print(prepare(args.plan)['sha256'])
    elif args.command=='run-case': raise SystemExit(asyncio.run(run_case(args)))
    else: raise SystemExit(run_all(args))
