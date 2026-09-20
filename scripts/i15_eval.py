"""I15 three-arm causal check. No runtime monkeypatches or prompt overlays."""
import argparse
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch
from experiments.independent_entry_i11 import common, runner, receipt
from experiments.independent_entry_i11.common import ROOT, checked, read, save, sealed, file_hash, append
from scripts.i14_eval.transport import TimingCircuit
from scripts.i14_eval.profile import reused

PARENT = '915fcb5f'
ARMS = {'GUARDED_OFF':'off', 'ENTRY_ONLY':'i11', 'ENTRY_LIFECYCLE':'i11'}
FLAGS = {arm: {'GM_AGENT_LIFECYCLE_CONTRACT_VERSION':'i14' if arm=='ENTRY_LIFECYCLE' else 'legacy',
    'GM_AGENT_RECEIPT_CONTRACT':'2' if arm=='ENTRY_LIFECYCLE' else '0',
    'GM_AGENT_EXECUTION_CONTROL_VERSION':'i14r9' if arm=='ENTRY_LIFECYCLE' else 'legacy',
    'GM_AGENT_CHAT_CONNECTION_REUSE':'1','GM_AGENT_CHAT_CONNECTION_POOL_SCOPE':'worker'} for arm in ARMS}
MAX_POSTS, MAX_TOKENS = 1100, 6000000  # Per arm, no ledger reset.
TOKEN_ENV = 'GM_AGENT_I15_SCHEDULER_TOKEN'


def cohort():
    full = checked(reused.FULL)
    main = checked(common.BUNDLE)
    prior = read(ROOT/'reports/I14R9_FULL119_20260920_RESULT.json')
    directory = [c['case_id'] for c in prior['runs']['I14R9_PC1']['case_results']
        if 'independent_entry_ambiguous_directory_identity' in str(c.get('error'))]
    assert len(directory) == 11
    ids = set(main['case_ids']) | set(reused.HELDOUT) | set(directory)
    result = deepcopy(full); result.pop('sha256')
    result['case_ids'] = [cid for cid in full['case_ids'] if cid in ids]
    assert len(result['case_ids']) == 35
    for field in ('cases','contracts','clocks','mandatory_effect_checks','base_case_sha256'):
        if isinstance(result.get(field), dict):
            result[field] = {k:v for k,v in result[field].items() if k in ids}
    for layer in result['calibration']['layers'].values():
        layer['case_ids'] = [cid for cid in layer['case_ids'] if cid in ids]
        layer['cases'] = len(layer['case_ids'])
        layer['messages'] = sum(len(result['cases'][cid]['messages']) for cid in layer['case_ids'])
    result['i15_provenance'] = {'source':str(reused.FULL),'source_sha256':full['sha256'],
        'directory11':directory,'main19':main['case_ids'],'heldout5':list(reused.HELDOUT),
        'input_changes':0,'gold_changes':0,'globally_unseen':False}
    return sealed(result)


def schedule(root, ids):
    arms = list(ARMS)
    return [{'arm':a,'case_id':cid,'output':str(root/a/f'c{i:03}')}
        for i,cid in enumerate(ids,1) for a in arms[i%3:]+arms[:i%3]]


def prepare(path):
    root = path.parent.resolve()
    if root.exists() and any(root.iterdir()): raise ValueError('fresh_campaign_required')
    data = cohort()
    with patch.object(common,'PARENT',PARENT):
        runtime, delta = common.source_manifest(ROOT), common.runtime_delta()
    if runtime['status']: raise ValueError('commit_runtime_before_freeze')
    sources = common.source_hashes()
    for f in (Path(__file__), ROOT/'tests/test_i15_directory_availability.py',
              ROOT/'tests/test_i15_eval.py', ROOT/'docs/v696-i15-directory-isolation.md',
              Path(TimingCircuit.__module__.replace('.','/')+'.py'), reused.FULL):
        sources[str(f.resolve())] = file_hash(f)
    bundle = root/'bundle.json'
    p = sealed({'schema':'i15-directory-isolation.1','parent':PARENT,'runtime':runtime,
        'runtime_delta':delta,'source_hashes':sources,'bundle':str(bundle),'bundle_sha256':data['sha256'],
        'case_ids':data['case_ids'],'arms':ARMS,'flags':FLAGS,'repeats':1,'concurrency':1,
        'output':str(root),'suite':'i15_35','schedule':schedule(root,data['case_ids']),
        'maximum_posts':MAX_POSTS,'maximum_tokens':MAX_TOKENS,
        'arm_ledgers':{a:str(root/a/'budget.json') for a in ARMS},
        'expected_conversations':105,'expected_messages':3*sum(len(c['messages']) for c in data['cases'].values()),
        'configuration':{'provider':'official_deepseek','model':'deepseek-v4-flash','thinking':'disabled','temperature':0},
        'failure_policy':'Complete all 105 first attempts despite classified model negatives. Provider, budget, identity or source errors stop without replay.',
        'comparison':'Three arms share execution safety and PC1. GUARDED_OFF is NOT untouched V696. Historical best and Sep12 are saved outputs, not fresh baseline calls.',
        'external_effects':False})
    save(bundle,data,exclusive=True); save(path,p,exclusive=True)
    return p


def validate(path, archived=False):
    p = checked(path); data = checked(Path(p['bundle'])); root = Path(p['output'])
    if (p['schema']!='i15-directory-isolation.1' or p['arms']!=ARMS or p['flags']!=FLAGS
        or p['maximum_posts']!=MAX_POSTS or p['maximum_tokens']!=MAX_TOKENS
        or p['concurrency']!=1 or p['expected_conversations']!=105
        or data!=cohort() or p['bundle_sha256']!=data['sha256']
        or p['case_ids']!=data['case_ids'] or p['schedule']!=schedule(root,data['case_ids'])
        or p['arm_ledgers']!={a:str(root/a/'budget.json') for a in ARMS}
        or p['expected_messages']!=3*sum(len(c['messages']) for c in data['cases'].values())):
        raise ValueError('frozen_contract_changed')
    if not archived:
        with patch.object(common,'PARENT',PARENT): common.validate_sources(p)
    return p


def selected(p, arm):
    return {**p, 'ledger':p['arm_ledgers'][arm]}


def verify(p, row):
    result = receipt.verify_resume(selected(p,row['arm']),row)
    actual = read(Path(row['output'])/'preflight.json')['common_configuration']
    if any(actual.get(k)!=v for k,v in FLAGS[row['arm']].items()):
        raise ValueError('actual_flag_mismatch')
    return result


async def run_case(args):
    p = validate(args.plan); row = p['schedule'][args.index]
    owner = read(Path(p['output'])/'scheduler.lock')
    if not secrets.compare_digest(os.environ.get(TOKEN_ENV,''),owner['token']) or owner['plan_sha256']!=p['sha256']:
        raise ValueError('parent_scheduler_required')
    measured = selected(p,row['arm'])
    args.arm,args.case_id = row['arm'],row['case_id']
    sys.path.insert(0,str(common.SOURCE/'scripts'))
    import calibration_run
    from gmagent.llm_http_pool import llm_http_session
    original = calibration_run.configure
    def configure(path, arm):
        policy=original(path,arm); policy.update(FLAGS[row['arm']]); os.environ.update(policy)
        return policy
    def checked_plan(_):
        validate(args.plan)
        return measured
    with patch.object(runner,'validate',checked_plan), patch.object(runner,'DiagnosticCircuit',TimingCircuit), \
         patch.object(calibration_run,'configure',configure):
        async with llm_http_session(): return await runner.run_case(args)


def run_all(args):
    p=validate(args.plan)
    if not args.paid_authorized: raise ValueError('paid_authorization_required')
    lock=Path(p['output'])/'scheduler.lock'; token=secrets.token_hex(32)
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        os.write(fd,json.dumps({'token':token,'plan_sha256':p['sha256'],'pid':os.getpid()}).encode())
        for i,row in enumerate(p['schedule']):
            validate(args.plan); runner.hard_stop_check(selected(p,row['arm']))
            if Path(row['output']).exists():
                verify(p,row); print('RETAIN',i+1,row['arm'],row['case_id'],flush=True); continue
            print('START',i+1,'/105',row['arm'],row['case_id'],flush=True)
            code=subprocess.call([sys.executable,'-B','-X','utf8','-m','scripts.i15_eval','run-case',
                '--plan',str(args.plan.resolve()),'--index',str(i),'--env-file',str(args.env_file),'--paid-authorized'],
                cwd=ROOT,env={**os.environ,TOKEN_ENV:token})
            append(Path(p['output'])/'schedule.jsonl',{**row,'exit_code':code})
            if code not in (0,1): return code
            verify(p,row)
        print('COMPLETE 105 first attempts',flush=True)
        return 0
    finally:
        os.close(fd);lock.unlink()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('prepare','run-all','run-case'))
    parser.add_argument('--plan',type=Path,default=ROOT/'eval_i15_20260920/plan.json')
    parser.add_argument('--index',type=int)
    parser.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    parser.add_argument('--paid-authorized',action='store_true');parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.command=='prepare': print(prepare(args.plan)['sha256'])
    elif args.command=='run-case': raise SystemExit(asyncio.run(run_case(args)))
    else: raise SystemExit(run_all(args))
