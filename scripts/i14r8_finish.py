"""Finish unstarted frozen cases after audited input rejection; no runtime edits."""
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

from scripts import i14r8_continue as previous
from scripts.i14r8_continue import campaign, ROOT, checked, read, save, sealed, file_hash, append
from experiments.independent_entry_i11 import receipt as receipts

TARGET=ROOT/'eval_i14_r8_finish_20260918'
BASES=(ROOT/'eval_i14_r8_20260918',previous.TARGET)
BASE_VALIDATE=campaign.validate


def archived_entries():
    return [json.loads(s) for base in BASES for s in (base/'schedule.jsonl').read_text().splitlines()]


def prepare(path):
    old=BASE_VALIDATE(previous.ORIGINAL); prior=previous.validate(previous.TARGET/'plan.json')
    done=archived_entries()
    if any((b/'i14_suite.lock').exists() for b in BASES): raise ValueError('active_scheduler')
    assert [e['case_id'] for e in done]==[e['case_id'] for e in old['entries'][:len(done)]]
    assert len(done)==37 and done[-1]['case_id']=='generated_medium_01_normal'
    for entry in (done[22],done[-1]):
        a=read(next(Path(entry['output']).glob('*/cases/*.json')))['summary']
        assert a['error']=='ValueError: independent_entry_ambiguous_directory_identity'
        assert not (Path(entry['output'])/'network_audit.jsonl').exists()
    if TARGET.exists(): raise ValueError('fresh_finish_required')
    ledgers={str(b/'full119/budget.json'):read(b/'full119/budget.json') for b in BASES}
    assert all(v['charged_tokens']==v['reported_total_tokens'] for v in ledgers.values())
    p=deepcopy(old)
    p.update(campaign=str(TARGET), archived_count=len(done),
        original_plan_sha256=old['sha256'], previous_plan_sha256=prior['sha256'],
        entries=[{**e,'output':e['output'].replace(old['campaign'],str(TARGET))}for e in old['entries'][len(done):]],
        base_tokens=sum(v['reported_total_tokens']for v in ledgers.values()),
        base_posts=sum(v['physical_requests']for v in ledgers.values()),
        base_ledgers={f:{'sha256':file_hash(Path(f))} for f in ledgers},
        new_ledgers={k:str(TARGET/k/'budget.json')for k in old['new_ledgers']},
        finish_script_sha256=file_hash(Path(__file__)),
        archived_hashes={str(f):file_hash(f)for b in BASES for f in b.rglob('*')if f.is_file()},
        note='Both zero-POST identity failures retained. Receipt audit now explicitly classifies only this exact exception. No runtime/gold changes.')
    p.pop('sha256');save(path,sealed(p),exclusive=True)


def validate(path):
    p=checked(path);old=BASE_VALIDATE(previous.ORIGINAL)
    assert p['original_plan_sha256']==old['sha256'] and p['runtime']==old['runtime']
    assert p['finish_script_sha256']==file_hash(Path(__file__)) and p['archived_count']==37
    assert p['entries']==[{**e,'output':e['output'].replace(old['campaign'],str(TARGET))}for e in old['entries'][37:]]
    assert p['limits']==old['limits'] and p['maximum_campaign_tokens']==28000000 and p['maximum_campaign_posts']==3600
    assert p['new_ledgers']=={k:str(TARGET/k/'budget.json')for k in old['new_ledgers']}
    for f,sha in p['archived_hashes'].items():
        if file_hash(Path(f))!=sha: raise ValueError('archived_evidence_changed')
    assert p['base_tokens']==sum(read(f)['reported_total_tokens']for f in p['base_ledgers'])
    assert p['base_posts']==sum(read(f)['physical_requests']for f in p['base_ledgers'])
    return p


@contextmanager
def receipt_scope():
    inspect=campaign.runner._INSPECT
    def checked_inspect(plan,row):
        directory=Path(row['output'])
        effects=[json.loads(x)for x in (directory/'message_effects.jsonl').read_text().splitlines()]
        if any(e['exception_type']=='ValueError'for e in effects):
            summary=read(next(directory.glob('*/cases/*.json')))['summary']
            assert summary['error']=='ValueError: independent_entry_ambiguous_directory_identity'
            assert len(effects)==1 and effects[0]['physical_requests']==0
            assert not (directory/'network_audit.jsonl').exists()
        return inspect(plan,row)
    with patch.object(campaign.runner,'_INSPECT',checked_inspect), patch.object(receipts,'MODEL_FAILURES',receipts.MODEL_FAILURES|{'ValueError'}):
        yield


async def run_case(args):
    with receipt_scope(),patch.object(previous,'validate',validate):
        return await previous.run_case(args)


def run_all(args):
    p=validate(args.plan)
    if not args.paid_authorized: raise ValueError('paid_authorization_required')
    fd=os.open(TARGET/'i14_suite.lock',os.O_CREAT|os.O_EXCL|os.O_WRONLY);token=secrets.token_hex(32)
    try:
        os.write(fd,json.dumps({'pid':os.getpid(),'token':token,'plan_sha256':p['sha256']}).encode())
        for i,e in enumerate(p['entries']):
            validate(args.plan);campaign.shared.usage(p)
            if Path(e['output']).exists(): raise ValueError('no_started_case_replay')
            print('START',i+38,'/128',e['case_id'],flush=True)
            code=subprocess.call([sys.executable,'-B','-X','utf8','-m','scripts.i14r8_finish','run-case',
                '--plan',str(args.plan.resolve()),'--index',str(i),'--env-file',str(args.env_file),'--paid-authorized'],
                cwd=ROOT,env={**os.environ,campaign.shared.SCHEDULER_TOKEN_ENV:token})
            append(TARGET/'schedule.jsonl',{**e,'process_exit_code':code})
            if code not in (0,1):return code
            campaign.shared.usage(p)
            with receipt_scope():campaign.runner.verify_row(campaign.effective(p,e),{k:e[k]for k in ('arm','case_id','output')})
        print('COMPLETE 128 first attempts across three sealed segments; failed inputs retained.',flush=True)
    finally:os.close(fd);(TARGET/'i14_suite.lock').unlink()
    return 0


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command',choices=('prepare','run-all','run-case'))
    ap.add_argument('--plan',type=Path,default=TARGET/'plan.json');ap.add_argument('--index',type=int)
    ap.add_argument('--paid-authorized',action='store_true');ap.add_argument('--dry-run',action='store_true')
    ap.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    a=ap.parse_args()
    if a.command=='prepare':prepare(a.plan)
    elif a.command=='run-all':raise SystemExit(run_all(a))
    else:raise SystemExit(asyncio.run(run_case(a)))
