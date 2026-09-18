"""Continue only 105 unstarted cases; retain the original directory rejection."""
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

from scripts import i14r8_eval as campaign
from experiments.independent_entry_i11 import common
from experiments.independent_entry_i11.common import checked, read, save, sealed, file_hash, append, ROOT

ORIGINAL = ROOT/'eval_i14_r8_20260918/plan.json'
TARGET = ROOT/'eval_i14_r8_remaining_20260918'


def prepare(path):
    old = campaign.validate(ORIGINAL)
    ledger_path = Path(old['new_ledgers']['full119']); ledger = read(ledger_path)
    assert ledger['stop_reason'] == 'ingest_exception_ValueError'
    assert ledger['charged_tokens'] == ledger['reported_total_tokens'] == 565398
    assert ledger['physical_requests'] == 103
    done = [json.loads(x) for x in (Path(old['campaign'])/'schedule.jsonl').read_text().splitlines()]
    assert len(done) == 23 and done[-1]['case_id'] == 'generated_easy_source_restriction'
    failed = Path(done[-1]['output'])
    summary = read(next(failed.glob('*/cases/*.json')))['summary']
    assert summary['error'] == 'ValueError: independent_entry_ambiguous_directory_identity'
    assert not (failed/'network_audit.jsonl').exists()
    if TARGET.exists(): raise ValueError('fresh_continuation_required')
    p = deepcopy(old)
    p.update(campaign=str(TARGET), original_plan_sha256=old['sha256'],
        base_tokens=565398, base_posts=103,
        base_ledgers={str(ledger_path):{'sha256':file_hash(ledger_path)}},
        entries=[{**e,'output':e['output'].replace(old['campaign'],str(TARGET))} for e in old['entries'][23:]],
        new_ledgers={k:str(TARGET/k/'budget.json') for k in old['new_ledgers']},
        continuation_script_sha256=file_hash(Path(__file__)),
        classified_failure='Only exact duplicate-directory preflight rejection; not a successful handoff or silence.',
        archived_prefix_hashes={str(f):file_hash(f) for e in old['entries'][:23] for f in Path(e['output']).rglob('*') if f.is_file()})
    p.pop('sha256'); save(path,sealed(p),exclusive=True)


def validate(path):
    p = checked(path); old = campaign.validate(ORIGINAL)
    assert p['original_plan_sha256'] == old['sha256'] and p['runtime'] == old['runtime']
    assert p['continuation_script_sha256'] == file_hash(Path(__file__))
    expected = [{**e,'output':e['output'].replace(old['campaign'],str(TARGET))} for e in old['entries'][23:]]
    assert p['entries'] == expected and len(expected) == 105
    assert p['base_tokens'] == 565398 and p['base_posts'] == 103
    assert p['maximum_campaign_tokens'] == 28000000 and p['maximum_campaign_posts'] == 3600
    assert p['limits'] == old['limits'] and p['candidate_flags'] == old['candidate_flags']
    assert p['new_ledgers'] == {k:str(TARGET/k/'budget.json') for k in old['new_ledgers']}
    for f, sha in p['archived_prefix_hashes'].items():
        if file_hash(Path(f)) != sha: raise ValueError('archived_prefix_changed')
    for f, record in p['base_ledgers'].items():
        if file_hash(Path(f)) != record['sha256']: raise ValueError('archived_budget_changed')
    return p


async def run_case(args):
    from gmagent.independent_entry.wire import IntakeWire
    original_init = IntakeWire.__init__
    known_rejection = False
    def observed_init(self, *positional, **kwargs):
        nonlocal known_rejection
        known_rejection = False
        try: return original_init(self,*positional,**kwargs)
        except ValueError as exc:
            known_rejection = str(exc) == 'independent_entry_ambiguous_directory_identity'
            raise
    base = campaign.runner.TimingCircuit
    class ReviewedCircuit(base):
        def stop(self, reason):
            if reason == 'ingest_exception_ValueError' and known_rejection:
                self.state.setdefault('review_events',[]).append({'reason':reason,
                    'exact_error':'independent_entry_ambiguous_directory_identity','output':str(self.output)})
                save(self.ledger,self.state); return
            return super().stop(reason)
    # The exception and failed case remain unchanged; only later independent
    # fixtures may proceed. No business result is repaired or replayed.
    original_validate = campaign.validate
    def scoped_validate(path):
        with patch.object(campaign,'validate',original_validate): return validate(path)
    with patch.object(campaign,'validate',scoped_validate), patch.object(campaign.runner,'TimingCircuit',ReviewedCircuit), patch.object(IntakeWire,'__init__',observed_init):
        return await campaign.run_case(args)


def run_all(args):
    p = validate(args.plan)
    if not args.paid_authorized: raise ValueError('paid_authorization_required')
    lock = TARGET/'i14_suite.lock'; token=secrets.token_hex(32)
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    try:
        os.write(fd,json.dumps({'pid':os.getpid(),'token':token,'plan_sha256':p['sha256']}).encode())
        for i,e in enumerate(p['entries']):
            validate(args.plan); campaign.shared.usage(p)
            if Path(e['output']).exists(): raise ValueError('no_started_case_replay')
            print('START',i+24,'/128',e['case_id'],flush=True)
            code=subprocess.call([sys.executable,'-B','-X','utf8','-m','scripts.i14r8_continue','run-case',
                '--plan',str(args.plan.resolve()),'--index',str(i),'--env-file',str(args.env_file),'--paid-authorized'],
                cwd=ROOT,env={**os.environ,campaign.shared.SCHEDULER_TOKEN_ENV:token})
            append(TARGET/'schedule.jsonl',{**e,'process_exit_code':code})
            if code not in (0,1): return code
            campaign.shared.usage(p)
            campaign.runner.verify_row(campaign.effective(p,e),{k:e[k] for k in ('arm','case_id','output')})
        print('COMPLETE 23 archived + 105 new first attempts; failures retained.',flush=True)
    finally: os.close(fd); lock.unlink()
    return 0


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command',choices=('prepare','run-all','run-case'))
    ap.add_argument('--plan',type=Path,default=TARGET/'plan.json')
    ap.add_argument('--index',type=int);ap.add_argument('--paid-authorized',action='store_true')
    ap.add_argument('--dry-run',action='store_true')
    ap.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    a=ap.parse_args()
    if a.command=='prepare': prepare(a.plan)
    elif a.command=='run-all': raise SystemExit(run_all(a))
    else: raise SystemExit(asyncio.run(run_case(a)))
