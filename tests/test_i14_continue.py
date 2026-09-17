"""Offline continuation mapping, no-replay, provenance and aggregate budget checks."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import i14_continue as tool


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def deny(*a, **kw):
        raise AssertionError("no_network_in_tests")
    monkeypatch.setattr(httpx.AsyncClient, "send", deny)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    campaign = tmp_path / "campaign"
    for suite, repeat in [("main19",1),("heldout5",1),("batch2",1),("notice1",1),
                          ("boundary6",1),("boundary6",2),("boundary6",3)]:
        out = campaign / f"{suite}_r{repeat}"
        ids = [f"case{i}" for i in range(1,7)] if suite == "boundary6" else ["other"]
        arms = ["I13R1_PC1","I14_PC1"]
        ledger = {a:str(out/a/"budget.json") for a in arms}
        schedule = [{"arm":a,"case_id":c,"output":str(out/a/f"c{i:03}")}
                    for i,c in enumerate(ids,1) for a in arms]
        if repeat == 1:
            for file in ledger.values():
                tool.save(Path(file),{"charged_tokens":100,"reported_total_tokens":100,"physical_requests":1,
                                     "stop_reason":"token_reservation_cap" if suite in ("notice1","boundary6") else None})
        if suite == "boundary6" and repeat == 1:
            for row in schedule[:6]:
                Path(row["output"]).mkdir(parents=True)
        value = tool.sealed({"suite":suite,"repeat_index":repeat,"case_ids":ids,"schedule":schedule,
            "arm_ledgers":ledger,"maximum_tokens":600000,"maximum_posts":80,"bundle":"exact-old-bundle",
            "runtime":{"head":"same-frozen"},"configuration":{"thinking":"disabled"}})
        tool.save(campaign/"preregister"/f"{suite}_r{repeat}.json",value)
    monkeypatch.setattr(tool.profile,"validate",lambda path:tool.checked(path))
    target = tmp_path/"continuation_plan.json"
    plan = tool.prepare(target,campaign)
    return target,plan


def reseal(path, value):
    tool.save(path,tool.sealed({k:v for k,v in value.items() if k != "sha256"}))


def test_exact_30_unstarted_mapping_and_base(prepared):
    path,p=prepared
    assert tool.validate(path)==p
    assert p['base_tokens']==1000 and p['base_posts']==10
    assert len(p['entries'])==30 and len(p['new_ledgers'])==6
    assert [e['case_id'] for e in p['entries'] if e['repeat_index']==1]==['case4','case4','case5','case5','case6','case6']
    assert sum(e['repeat_index']==2 for e in p['entries'])==12
    assert all(Path(e['original_output']).exists() is False for e in p['entries'])
    assert set(p['tool_sources'])=={str(Path(tool.__file__).resolve()),str(Path(__file__).resolve())}


def test_effective_plan_changes_only_output_budget_identity(prepared):
    _,p=prepared; e=p['entries'][0]; old=tool.checked(e['source_plan']); measured=tool.effective(p,e)
    assert measured['bundle']==old['bundle'] and measured['runtime']==old['runtime']
    assert measured['configuration']==old['configuration']
    assert measured['maximum_posts']==80 and measured['maximum_tokens']==900000
    assert measured['ledger']==p['new_ledgers'][e['ledger_key']]
    assert measured['sha256']==p['sha256']
    assert measured['schedule']==[{k:e[k] for k in ('arm','case_id','output')}]


@pytest.mark.parametrize('field,value',[('maximum_campaign_tokens',9999999),('concurrency',2),('new_arm_tokens',9999999)])
def test_resealed_relaxation_rejected(prepared,field,value):
    path,p=prepared;p[field]=value;reseal(path,p)
    with pytest.raises(ValueError,match='contract_changed'):tool.validate(path)


def test_replaying_failed_case_is_rejected(prepared):
    path,p=prepared;p['entries'][0]['case_id']='case3';reseal(path,p)
    with pytest.raises(ValueError,match='population_changed'):tool.validate(path)


def test_original_budget_cannot_be_changed(prepared):
    path,p=prepared; file=Path(next(iter(p['base_ledgers'])))
    value=tool.read(file);value['charged_tokens']+=1;tool.save(file,value)
    with pytest.raises(ValueError,match='original_budget_changed'):tool.validate(path)
    with pytest.raises(ValueError,match='original_budget_changed'):tool.reserve_check(p,1)


def test_original_missing_ledger_cannot_appear(prepared):
    path,p=prepared
    old=next(tool.checked(s) for s in p['source_plans'] if 'boundary6_r2' in s)
    tool.save(Path(next(iter(old['arm_ledgers'].values()))),{'charged_tokens':0})
    with pytest.raises(ValueError,match='ledger_population_changed'):tool.validate(path)


def test_global_reservation_counts_all_new_charged_tokens(prepared):
    _,p=prepared; one,two=list(p['new_ledgers'].values())[:2]
    tool.save(Path(one),{'charged_tokens':2000,'physical_requests':2})
    tool.save(Path(two),{'charged_tokens':3000,'physical_requests':3})
    assert tool.usage(p)==(6000,15)
    tool.reserve_check(p,tool.TOTAL_TOKENS-6000)
    with pytest.raises(ValueError,match='reservation_cap'):tool.reserve_check(p,tool.TOTAL_TOKENS-5999)
    tool.save(Path(one),{'charged_tokens':2000,'physical_requests':tool.TOTAL_POSTS})
    with pytest.raises(ValueError,match='reservation_cap'):tool.reserve_check(p,1)


def test_new_hard_stop_never_reset(prepared):
    _,p=prepared
    tool.save(Path(next(iter(p['new_ledgers'].values()))),{'charged_tokens':1,'physical_requests':1,'stop_reason':'cap'})
    with pytest.raises(ValueError,match='no_reset'):tool.usage(p)


def test_unsettled_original_blocks_registration(tmp_path,monkeypatch):
    campaign=tmp_path/'c';ledger=campaign/'budget.json'
    tool.save(ledger,{'charged_tokens':12,'reported_total_tokens':10,'physical_requests':1})
    for i in range(7):tool.save(campaign/'preregister'/f'{i}.json',tool.sealed({'arm_ledgers':{'a':str(ledger)}}))
    monkeypatch.setattr(tool.profile,'validate',lambda p:tool.checked(p))
    with pytest.raises(ValueError,match='unsettled'):tool.prepare(tmp_path/'plan.json',campaign)


def test_scheduler_is_serial_and_continues_classified_negatives(prepared,monkeypatch):
    path,p=prepared; calls=[];verified=[]
    monkeypatch.setattr(tool.runner,'verify_row',lambda plan,row:verified.append(row))
    def call(command,**kwargs):
        owner=tool.read(Path(p['campaign'])/'i14_suite.lock')
        assert kwargs['env'][tool.SCHEDULER_TOKEN_ENV]==owner['token']
        assert owner['plan_sha256']==p['sha256']
        calls.append(command)
        return 1
    monkeypatch.setattr(tool.subprocess,'call',call)
    assert tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))==0
    assert len(calls)==len(verified)==30
    assert [int(c[c.index('--index')+1]) for c in calls]==list(range(30))
    assert not (Path(p['campaign'])/'i14_suite.lock').exists()


def test_uncertain_attempt_not_replayed(prepared,monkeypatch):
    path,p=prepared;Path(p['entries'][0]['output']).mkdir(parents=True)
    def reject(*a):raise ValueError('missing_receipt')
    monkeypatch.setattr(tool.runner,'verify_row',reject)
    monkeypatch.setattr(tool.subprocess,'call',lambda *a,**kw:pytest.fail('must not rerun'))
    with pytest.raises(ValueError,match='missing_receipt'):
        tool.run_all(SimpleNamespace(plan=path,env_file=path,paid_authorized=True))


def test_direct_paid_case_requires_parent_lock(prepared):
    path,p=prepared
    with pytest.raises(ValueError,match='serial_parent'):
        asyncio.run(tool.run_case(SimpleNamespace(plan=path,index=0,dry_run=False)))


@pytest.mark.parametrize('same_token,same_plan',[(False,True),(True,False)])
def test_child_lock_token_and_exact_plan_both_required(prepared,monkeypatch,same_token,same_plan):
    path,p=prepared
    tool.save(Path(p['campaign'])/'i14_suite.lock',{'pid':99999999,'token':'abc','plan_sha256':p['sha256'] if same_plan else 'other'})
    monkeypatch.setenv(tool.SCHEDULER_TOKEN_ENV,'abc' if same_token else 'wrong')
    with pytest.raises(ValueError,match='serial_parent'):
        asyncio.run(tool.run_case(SimpleNamespace(plan=path,index=0,dry_run=False)))


def test_windows_launcher_parent_pid_is_not_required(prepared,monkeypatch):
    path,p=prepared
    tool.save(Path(p['campaign'])/'i14_suite.lock',{'pid':99999999,'token':'abc','plan_sha256':p['sha256']})
    monkeypatch.setenv(tool.SCHEDULER_TOKEN_ENV,'abc')
    async def inherited(args):return 0
    monkeypatch.setattr(tool.runner,'run_case',inherited)
    assert asyncio.run(tool.run_case(SimpleNamespace(plan=path,index=0,dry_run=False)))==0


def test_existing_paid_runner_receives_exact_unchanged_case_configuration(prepared,monkeypatch):
    path,p=prepared; captured=[]
    async def run(args):
        measured=tool.runner.validate(args.plan)
        captured.append(measured)
        assert args.arm==p['entries'][0]['arm'] and args.case_id=='case4'
        assert issubclass(tool.runner.TimingCircuit, original)
        return 0
    original=tool.runner.TimingCircuit
    monkeypatch.setattr(tool.runner,'run_case',run)
    assert asyncio.run(tool.run_case(SimpleNamespace(plan=path,index=0,dry_run=True)))==0
    assert captured==[tool.effective(p,p['entries'][0])]
    assert tool.runner.TimingCircuit is original
