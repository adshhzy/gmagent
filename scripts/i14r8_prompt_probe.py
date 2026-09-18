"""Fixed-context r7/r8 prompt ablation. Sixteen calls, no state or execution."""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from dotenv import dotenv_values
from experiments.independent_entry_i11.common import ROOT, read, save, append, source_manifest, digest
from gmagent.lifecycle_contract import receipt_contract, receipt_v2
from gmagent.llm_http_pool import llm_http_session
from gmagent.llm_http_transport import post_chat

CASES=(('followup','c001',2),('dispatch','c007',2),('ledger','c013',12),('blocker','c014',2))

def inputs():
    requests=[]
    os.environ['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']='i14'
    for label,case,turn in CASES:
        folder=ROOT/f'eval_i14_r7_20260918/main19/I14R7_PC1/{case}'
        effects=[json.loads(x) for x in (folder/'message_effects.jsonl').read_text('utf-8').splitlines()]
        effect=effects[turn-1]
        raw=[json.loads(x) for x in (folder/'transport_raw_io.jsonl').read_text('utf-8').splitlines()]
        old=next(r['request'] for r in raw if effect['first_request_sequence']<=r['sequence']<=effect['last_request_sequence']
            and r['request'].get('tool_choice',{}).get('function',{}).get('name')=='emit_gm_agent_action_arbiter_v69')
        context=json.loads(next(m['content'] for m in old['messages'] if m['role']=='user'))
        # Archived action context is a compact projection, not a new Observer
        # result. Bind its existing fields without adding semantic defaults.
        obs=SimpleNamespace(**context['semantic_observation'])
        for field in ('task_deltas','message_acts','context_links'):
            setattr(obs,field,[SimpleNamespace(**v) for v in getattr(obs,field)])
        new=deepcopy(old)
        system=next(m for m in new['messages'] if m['role']=='system')
        base=system['content'].replace('\n\n'+receipt_contract.INSTRUCTIONS,'').replace('\n\n'+receipt_contract.EVIDENCE,'')
        system['content']=receipt_v2.instructions(base,obs,context)
        assert new['messages'][1:]==old['messages'][1:] and new['tools']==old['tools']
        requests.append({'case':label,'r7':old,'r8':new,'same_user_and_schema':True,
            'removed_dispatch_fragment':receipt_contract.INSTRUCTIONS in old['messages'][0]['content'] and receipt_contract.INSTRUCTIONS not in system['content']})
    return requests

async def run(args):
    prepared=inputs()
    if args.dry_run:
        print([{k:v for k,v in r.items() if k not in ('r7','r8')} for r in prepared]); return
    if not args.paid_authorized: raise ValueError('paid_authorization_required')
    runtime=source_manifest(ROOT)
    if runtime['status']: raise ValueError('freeze_runtime_first')
    key=dotenv_values(args.env_file).get('DEEPSEEK_API_KEY')
    if not key: raise ValueError('missing_credential')
    out=args.output.resolve(); out.mkdir(parents=True,exist_ok=False)
    save(out/'plan.json',{'runtime':runtime,'inputs':prepared,'maximum_posts':16,'maximum_tokens':400000,
        'same_fixed_context':True,'pairs_per_case':2,'no_auto_retry':True,
        'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},exclusive=True)
    os.environ.update(GM_AGENT_CHAT_CONNECTION_REUSE='1',GM_AGENT_CHAT_CONNECTION_POOL_SCOPE='worker')
    total=0; count=0
    async with llm_http_session():
        for item in prepared:
            for repeat,order in enumerate((('r7','r8'),('r8','r7')),1):
                for arm in order:
                    request=item[arm]
                    reserve=len(json.dumps(request).encode())+request.get('max_tokens',16384)+4096
                    if count>=16 or total+reserve>400000: raise ValueError('budget_cap')
                    if source_manifest(ROOT)!=runtime: raise ValueError('source_changed')
                    row={'case':item['case'],'repeat':repeat,'arm':arm,'sequence':count+1,'request_sha256':digest(request)}
                    append(out/'receipts.jsonl',{**row,'status':'pending'})
                    count+=1
                    try:
                        response=await post_chat('https://api.deepseek.com/beta/chat/completions',
                            headers={'Authorization':'Bearer '+key},json=request,timeout_seconds=90)
                        result=response.json(); usage=result.get('usage') or {}
                        total+=usage.get('total_tokens',0)
                        append(out/'receipts.jsonl',{**row,'status':'received','http_status':response.status_code,
                            'response':result,'timing':response.extensions.get('gmagent_transport_timing')})
                        print(item['case'],repeat,arm,response.status_code,total,flush=True)
                        if response.status_code!=200 or not isinstance(usage.get('total_tokens'),int): raise ValueError('unsettled_or_provider_error')
                    except BaseException as exc:
                        save(out/'stop.json',{'error_type':type(exc).__name__,'no_replay':True,'sequence':count});raise
    save(out/'summary.json',{'posts':count,'total_tokens':total,'no_business_execution':True,
        'caveat':'Two fixed-context samples per arm/case, diagnostic not statistical proof or end-to-end accuracy.'})

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,default=Path('eval_i14_r8_probe_20260918'))
    p.add_argument('--env-file',type=Path,default=Path('D:/dev/MAOS/gmagent/.env'))
    p.add_argument('--dry-run',action='store_true');p.add_argument('--paid-authorized',action='store_true')
    asyncio.run(run(p.parse_args()))
