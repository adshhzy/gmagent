"""Offline single-candidate registration/continuity/provenance checks."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import i14_repair as tool


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def deny(*a,**kw):raise AssertionError('offline_only')
    monkeypatch.setattr(httpx.AsyncClient,'send',deny)


@pytest.fixture
def prepared(tmp_path,monkeypatch):
    campaign=tmp_path/'campaign'
    for suite in tool.COUNTS:
        original=tool.checked(tool.ROOT/'eval_i14_20260917/preregister'/f'{suite}_r1.json')
        tool.save(campaign/'preregister'/f'{suite}_r1.json',original)
        tool.save(campaign/'old'/suite/'budget.json',{'charged_tokens':100,'reported_total_tokens':100,
            'physical_requests':2,'stop_reason':'old_known_failure' if suite=='notice1' else None})
    monkeypatch.setattr(tool.common,'source_manifest',lambda _: {'head':'new-frozen','status':'','files':{},'sha256':'fake'})
    monkeypatch.setattr(tool.common,'runtime_delta',lambda: {'parent_commit':tool.PARENT})
    monkeypatch.setattr(tool.common,'validate_sources',lambda _:None)
    monkeypatch.setattr(tool,'sources',lambda: {str(Path(tool.__file__).resolve()):tool.file_hash(tool.__file__)})
    path=tmp_path/'repair_plan.json'
    return path,tool.prepare(path,campaign)


def reseal(path,p):tool.save(path,tool.sealed({k:v for k,v in p.items() if k!='sha256'}))


def test_exact_33_109_first_attempt_population(prepared):
    path,p=prepared
    assert tool.validate(path)==p
    assert len(p['entries'])==33 and p['expected_messages']==109
    assert {s:sum(e['suite']==s for e in p['entries']) for s in tool.COUNTS}=={s:n[0] for s,n in tool.COUNTS.items()}
    assert p['base_tokens']==500 and p['base_posts']==10
    assert len(p['new_ledgers'])==5 and p['arms']=={'I14R1_PC1':'i11'}
    assert {p['lifecycle_versions'][e['arm']] for e in p['entries']}=={'i14'}


def test_effective_plan_preserves_exact_inputs_schema_clock_model(prepared):
    _,p=prepared
    for suite in tool.COUNTS:
        e=next(e for e in p['entries'] if e['suite']==suite)
        plan=tool.effective(p,e);old=tool.checked(p['source_plans'][suite]['path'])
        for field in ('case_ids','bundle','bundle_sha256','diagnostic_cases','configuration'):
            if field in old:assert plan[field]==old[field]
        assert plan['runtime']==p['runtime'] and plan['runtime']!=old['runtime']
        assert plan['arms']==tool.ARMS and plan['lifecycle_versions']==tool.LIFECYCLE
        assert len(plan['schedule'])==tool.COUNTS[suite][0]
        assert plan['maximum_tokens']==(1800000 if suite=='main19' else 900000)
        assert plan['arm_ledgers']=={tool.ARM:p['new_ledgers'][suite]}


@pytest.mark.parametrize('field,value',[('concurrency',2),('expected_messages',108),
    ('maximum_campaign_tokens',9000000),('maximum_campaign_posts',1173),('arms',{'I14R1_PC1':'off'})])
def test_resealed_contract_relaxation_rejected(prepared,field,value):
    path,p=prepared;p[field]=value;reseal(path,p)
    with pytest.raises(ValueError,match='contract_changed'):tool.validate(path)


def test_population_loss_rejected(prepared):
    path,p=prepared;p['entries'].pop();reseal(path,p)
    with pytest.raises(ValueError,match='population_or_output'):tool.validate(path)


def test_old_budget_failure_kept_but_mutation_rejected(prepared):
    path,p=prepared
    assert any(v['stop_reason']=='old_known_failure' for v in p['base_ledgers'].values())
    file=Path(next(iter(p['base_ledgers'])))
    value=tool.read(file);value['reported_total_tokens']+=1;tool.save(file,value)
    with pytest.raises(ValueError,match='prior_campaign_budget_changed'):tool.validate(path)


def test_unknown_prior_ledger_rejected(prepared):
    path,p=prepared
    tool.save(Path(p['campaign'])/'elsewhere/budget.json',{'charged_tokens':1})
    with pytest.raises(ValueError,match='ledger_population_changed'):tool.validate(path)


def test_prepare_cannot_overlap_continuation(prepared,tmp_path):
    _,p=prepared;campaign=Path(p['campaign']);(campaign/'i14_suite.lock').touch()
    with pytest.raises(ValueError,match='still_running'):tool.prepare(tmp_path/'other.json',campaign)


def test_prepare_requires_settled_old_usage(prepared,tmp_path):
    _,p=prepared;file=Path(next(iter(p['base_ledgers'])))
    value=tool.read(file);value['charged_tokens']+=10000;tool.save(file,value)
    with pytest.raises(ValueError,match='unsettled'):tool.prepare(tmp_path/'other.json',Path(p['campaign']))


def test_scheduler_single_nonce_33_calls_and_model_negatives_continue(prepared,monkeypatch):
    path,p=prepared;calls=[];verified=[]
    def call(cmd,**kw):
        lock=tool.read(Path(p['campaign'])/'i14_suite.lock')
        assert kw['env'][tool.shared.SCHEDULER_TOKEN_ENV]==lock['token']
        assert lock['plan_sha256']==p['sha256']
        calls.append(cmd);return 1
    monkeypatch.setattr(tool.subprocess,'call',call)
    monkeypatch.setattr(tool.runner,'verify_row',lambda plan,row:verified.append(row))
    assert tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))==0
    assert len(calls)==len(verified)==33
    assert [int(cmd[cmd.index('--index')+1]) for cmd in calls]==list(range(33))
    assert not (Path(p['campaign'])/'i14_suite.lock').exists()


def test_uncertain_output_never_replayed(prepared,monkeypatch):
    path,p=prepared;Path(p['entries'][0]['output']).mkdir(parents=True)
    def fail(*a):raise ValueError('no_receipt')
    monkeypatch.setattr(tool.runner,'verify_row',fail)
    monkeypatch.setattr(tool.subprocess,'call',lambda *a,**kw:pytest.fail('no retries'))
    with pytest.raises(ValueError,match='no_receipt'):
        tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))


def test_network_exit20_stops_after_first_attempt(prepared,monkeypatch):
    path,p=prepared;calls=[]
    monkeypatch.setattr(tool.subprocess,'call',lambda *a,**kw:calls.append(a) or 20)
    assert tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))==20
    assert len(calls)==1


def test_shared_per_post_guard_includes_every_suite_and_old_usage(prepared):
    _,p=prepared
    for path in p['new_ledgers'].values():tool.save(Path(path),{'charged_tokens':1000,'physical_requests':10})
    assert tool.shared.usage(p)==(5500,60)
    tool.shared.reserve_check(p,tool.shared.TOTAL_TOKENS-5500)
    with pytest.raises(ValueError,match='reservation_cap'):
        tool.shared.reserve_check(p,tool.shared.TOTAL_TOKENS-5499)


def test_new_alias_uses_inherited_runner_and_guard_without_runtime_patch(prepared,monkeypatch):
    path,p=prepared;captured=[]
    async def inherited(args):
        plan=tool.runner.validate(args.plan)
        selected=tool.runner.arm_plan(plan,args.arm)
        captured.append(selected)
        assert args.arm=='I14R1_PC1' and selected['lifecycle_versions'][args.arm]=='i14'
        return 0
    monkeypatch.setattr(tool.runner,'run_case',inherited)
    assert asyncio.run(tool.run_case(SimpleNamespace(plan=path,index=0,dry_run=True)))==0
    assert captured==[tool.effective(p,p['entries'][0])]
    assert tool.profile.ARMS=={'I13R1_PC1':'i11','I14_PC1':'i11'}


def test_sources_include_new_adapter_borrowed_guard_and_tests():
    registered=tool.sources()
    for file in (Path(tool.__file__).resolve(),Path(tool.shared.__file__).resolve(),Path(__file__).resolve(),
                 tool.ROOT/'tests/test_i14_continue.py'):
        assert registered[str(file)]==tool.file_hash(file)


def test_analysis_includes_saved_current_arms_and_historical_best(prepared,monkeypatch,tmp_path):
    path,p=prepared;commands=[]
    monkeypatch.setattr(tool.analysis,'analyze',lambda plan:{'arms':plan['arms']})
    monkeypatch.setattr(tool.analysis,'review',lambda plan:{'messages':plan['expected_messages']})
    monkeypatch.setattr(tool.subprocess,'run',lambda command,**kwargs:commands.append(command))
    tool.analyze(SimpleNamespace(plan=path,suite='main19',report_prefix=tmp_path/'out'))
    command=commands[0]
    assert command[command.index('--reference')+1]=='I14R1_PC1'
    assert any(v.startswith('V696_best_20260828=') for v in command)
    assert any(v.startswith('V696_CAL20260912=') for v in command)
    assert any(v.startswith('saved_I14_campaign_I13R1_PC1=') for v in command)
    assert any(v.startswith('saved_I14_campaign_I14_PC1=') for v in command)


def test_diagnostics_never_receive_gold_accuracy(prepared,monkeypatch,tmp_path):
    path,p=prepared
    monkeypatch.setattr(tool.analysis,'analyze',lambda plan:{'no_gold':True})
    monkeypatch.setattr(tool.analysis,'review',lambda plan:{'review_pending':True})
    monkeypatch.setattr(tool.subprocess,'run',lambda *a,**kw:pytest.fail('diagnostics must not be scored as gold'))
    tool.analyze(SimpleNamespace(plan=path,suite='boundary6',report_prefix=tmp_path/'out'))
    assert not (tmp_path/'out_RESULT.json').exists()
