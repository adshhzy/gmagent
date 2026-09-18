"""Bounded same-payload transport AB/BA diagnostic; no agents or state changes."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import statistics
import time

from dotenv import dotenv_values
from gmagent.llm_http_pool import llm_http_session
from gmagent.llm_http_transport import llm_http_scope, post_chat
from experiments.independent_entry_i11.common import ROOT, append, save, source_manifest


async def run(args):
    if not args.paid_authorized:
        raise ValueError('paid_authorization_required')
    source = ROOT/'eval_i14_r6_20260918/main19/I14R6_PC1/c015/transport_raw_io.jsonl'
    payload = json.loads(source.read_text(encoding='utf-8').splitlines()[0])['request']
    assert payload['model']=='deepseek-v4-flash' and payload['thinking']=={'type':'disabled'}
    body = json.dumps(payload, ensure_ascii=False, separators=(',',':')).encode()
    digest = hashlib.sha256(body).hexdigest()
    config = dotenv_values(args.env_file)
    key = config.get('DEEPSEEK_API_KEY')
    if not key: raise ValueError('missing_credential')
    runtime = source_manifest(ROOT)
    if runtime['status']: raise ValueError('freeze_source_first')
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    save(out/'plan.json', {'runtime':runtime, 'request_sha256':digest,
        'payload_source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'orders':[['ingest','worker'],['worker','ingest'],['worker','ingest'],['ingest','worker']],
        'maximum_posts':24,'maximum_tokens':100000,'requests_per_arm':3,
        'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'endpoint':'https://api.deepseek.com/chat/completions',
        'no_auto_retry':True,'no_business_execution':True}, exclusive=True)
    os.environ['GM_AGENT_CHAT_CONNECTION_REUSE']='1'
    rows=[]; total=0
    for block, order in enumerate((('ingest','worker'),('worker','ingest'),('worker','ingest'),('ingest','worker')),1):
        for arm in order:
            os.environ['GM_AGENT_CHAT_CONNECTION_POOL_SCOPE']=arm
            async with llm_http_session():
                for index in range(1,4):
                    if source_manifest(ROOT)!=runtime: raise ValueError('source_changed')
                    if total+10000>100000: raise ValueError('token_reservation_exhausted')
                    row={'block':block,'arm':arm,'index':index,'sequence':len(rows)+1,'request_sha256':digest}
                    append(out/'receipts.jsonl',{**row,'status':'pending','timestamp':time.time()})
                    try:
                        async with llm_http_scope():
                            response=await post_chat('https://api.deepseek.com/chat/completions',
                                headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'},
                                json=payload,timeout_seconds=90)
                        value=response.json()
                        usage=value.get('usage') or {}
                        settled=isinstance(usage.get('total_tokens'),int)
                        row.update(status='settled' if settled else 'usage_unknown',
                            http_status=response.status_code,usage=usage,
                            timing=response.extensions.get('gmagent_transport_timing'),
                            response=value,actual_request_sha256=hashlib.sha256(response.request.content).hexdigest())
                        assert row['actual_request_sha256']==digest
                        total+=usage.get('total_tokens',0)
                        append(out/'receipts.jsonl',row); rows.append(row)
                        print(block,arm,index,response.status_code,total,flush=True)
                        if not settled or response.status_code!=200: raise ValueError('provider_or_usage_error_no_replay')
                    except BaseException as exc:
                        # Do not write exception strings: transport libraries may include credential-bearing URLs.
                        append(out/'stop.jsonl',{**row,'error_type':type(exc).__name__,'no_replay':True})
                        raise
    def summarize(items):
        values=sorted(r['timing']['request_elapsed_ms'] for r in items)
        return {'n':len(values),'p50_ms':statistics.median(values),'p90_nearest_rank_ms':values[int(.9*len(values)+.999)-1],
            'mean_ms':statistics.mean(values),'connects':sum(r['timing']['observed_phase_events'].get('connect',0) for r in items)}
    result={'posts':len(rows),'total_tokens':total,'same_request_sha256':digest,
        'arms':{arm:{label:summarize([r for r in rows if r['arm']==arm and condition(r)])
            for label,condition in [('all',lambda r:True),('cold',lambda r:r['index']==1),('hot',lambda r:r['index']>1)]}
            for arm in ('ingest','worker')},
        'caveat':'Small interleaved transport sample; neither production load test nor provider compute measurement.'}
    save(out/'summary.json',result,exclusive=True)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    parser.add_argument('--paid-authorized',action='store_true')
    asyncio.run(run(parser.parse_args()))
