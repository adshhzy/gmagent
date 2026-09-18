"""Retain all first 40 attempts; finish the 88 unstarted ones, no decision changes."""
import argparse
import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from unittest.mock import patch

from scripts import i14r8_finish as previous
from scripts.i14r8_finish import ROOT,campaign,checked,read,save,sealed,file_hash,append,receipts
from scripts import i14r8_continue as first

BASES=(*previous.BASES,previous.TARGET)
TARGET=ROOT/'eval_i14_r8_complete_20260918'
BASE_VALIDATE=campaign.validate


def prepare(path):
    old=BASE_VALIDATE(first.ORIGINAL)
    done=[json.loads(s)for b in BASES for s in (b/'schedule.jsonl').read_text().splitlines()]
    assert not any((b/'i14_suite.lock').exists()for b in BASES)
    assert len(done)==40 and [e['case_id']for e in done]==[e['case_id']for e in old['entries'][:40]]
    if TARGET.exists():raise ValueError('fresh_completion_required')
    ledgers={str(b/'full119/budget.json'):read(b/'full119/budget.json')for b in BASES}
    assert all(v['charged_tokens']==v['reported_total_tokens']for v in ledgers.values())
    p=deepcopy(old);p.pop('sha256')
    p.update(campaign=str(TARGET),original_plan_sha256=old['sha256'],archived_count=40,
        entries=[{**e,'output':e['output'].replace(old['campaign'],str(TARGET))}for e in old['entries'][40:]],
        base_tokens=sum(v['reported_total_tokens']for v in ledgers.values()),base_posts=sum(v['physical_requests']for v in ledgers.values()),
        base_ledgers={f:{'sha256':file_hash(Path(f))}for f in ledgers},
        new_ledgers={k:str(TARGET/k/'budget.json')for k in old['new_ledgers']},
        continuation_script_sha256=file_hash(Path(__file__)),
        archived_hashes={str(f):file_hash(f)for b in BASES for f in b.rglob('*')if f.is_file()},
        note='Directory identity errors can arise after prior successful turns; exact failing turn has zero POST. Prior turns remain settled and audited. No replay or business change.')
    save(path,sealed(p),exclusive=True)


def validate(path):
    p=checked(path);old=BASE_VALIDATE(first.ORIGINAL)
    assert p['original_plan_sha256']==old['sha256'] and p['runtime']==old['runtime']
    assert p['continuation_script_sha256']==file_hash(Path(__file__)) and p['archived_count']==40
    assert p['entries']==[{**e,'output':e['output'].replace(old['campaign'],str(TARGET))}for e in old['entries'][40:]]
    assert p['limits']==old['limits'] and p['maximum_campaign_tokens']==28000000 and p['maximum_campaign_posts']==3600
    assert p['new_ledgers']=={k:str(TARGET/k/'budget.json')for k in old['new_ledgers']}
    for f,sha in p['archived_hashes'].items():
        if file_hash(Path(f))!=sha:raise ValueError('archived_evidence_changed')
    assert p['base_tokens']==sum(read(f)['reported_total_tokens']for f in p['base_ledgers'])
    assert p['base_posts']==sum(read(f)['physical_requests']for f in p['base_ledgers'])
    return p


@contextmanager
def receipt_scope():
    inspect=campaign.runner._INSPECT
    def exact_failure(plan,row):
        d=Path(row['output']);effects=[json.loads(x)for x in (d/'message_effects.jsonl').read_text().splitlines()]
        errors=[e for e in effects if e['exception_type']=='ValueError']
        if errors:
            summary=read(next(d.glob('*/cases/*.json')))['summary']
            assert summary['error']=='ValueError: independent_entry_ambiguous_directory_identity'
            assert len(errors)==1 and errors[0]==effects[-1] and errors[0]['physical_requests']==0
        return inspect(plan,row)  # Original audit verifies every prior request/pending/response.
    with patch.object(campaign.runner,'_INSPECT',exact_failure),patch.object(receipts,'MODEL_FAILURES',receipts.MODEL_FAILURES|{'ValueError'}):yield


async def run_case(args):
    with receipt_scope(),patch.object(first,'validate',validate):return await first.run_case(args)


def run_all(args):
    p=validate(args.plan)
    if not args.paid_authorized:raise ValueError('paid_authorization_required')
    fd=os.open(TARGET/'i14_suite.lock',os.O_CREAT|os.O_EXCL|os.O_WRONLY);token=secrets.token_hex(32)
    try:
        os.write(fd,json.dumps({'pid':os.getpid(),'token':token,'plan_sha256':p['sha256']}).encode())
        for i,e in enumerate(p['entries']):
            validate(args.plan);campaign.shared.usage(p)
            if Path(e['output']).exists():raise ValueError('no_started_case_replay')
            print('START',i+41,'/128',e['case_id'],flush=True)
            code=subprocess.call([sys.executable,'-B','-X','utf8','-m','scripts.i14r8_complete','run-case','--plan',str(args.plan.resolve()),
                '--index',str(i),'--env-file',str(args.env_file),'--paid-authorized'],cwd=ROOT,env={**os.environ,campaign.shared.SCHEDULER_TOKEN_ENV:token})
            append(TARGET/'schedule.jsonl',{**e,'process_exit_code':code})
            if code not in (0,1):return code
            campaign.shared.usage(p)
            with receipt_scope():campaign.runner.verify_row(campaign.effective(p,e),{k:e[k]for k in ('arm','case_id','output')})
        print('COMPLETE 128 first attempts; failures retained.',flush=True)
    finally:os.close(fd);(TARGET/'i14_suite.lock').unlink()
    return 0


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('command',choices=('prepare','run-all','run-case'))
    ap.add_argument('--plan',type=Path,default=TARGET/'plan.json');ap.add_argument('--index',type=int)
    ap.add_argument('--paid-authorized',action='store_true');ap.add_argument('--dry-run',action='store_true')
    ap.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'));a=ap.parse_args()
    if a.command=='prepare':prepare(a.plan)
    elif a.command=='run-all':raise SystemExit(run_all(a))
    else:raise SystemExit(asyncio.run(run_case(a)))
