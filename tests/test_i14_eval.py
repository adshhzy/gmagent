"""Offline registration/continuity/budget/receipt checks, never model accuracy."""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.i14_eval import profile, runner, fixtures, analysis, transport


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def no_network(*args, **kwargs):
        raise AssertionError("offline_only")
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)


@pytest.fixture
def make_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(profile.reused, "source_manifest", lambda _: {"head": "frozen", "status": ""})
    monkeypatch.setattr(profile, "sources", lambda: {})
    monkeypatch.setattr(profile.common, "runtime_delta", lambda: {"parent": profile.common.PARENT})
    monkeypatch.setattr(profile.common, "validate_sources", lambda _: None)
    monkeypatch.setattr(profile.reused.old_plan, "check_short_paths", lambda _: None)
    def make(suite, repeat=1):
        path = tmp_path / f"{suite}_{repeat}.json"
        return path, profile.prepare(path, tmp_path / f"{suite}_{repeat}", suite, repeat)
    return make


@pytest.mark.parametrize("suite,attempts,messages", [("main19",38,150), ("heldout5",10,16),
    ("batch2",4,10), ("notice1",2,6), ("boundary6",12,36), ("full119",238,None)])
def test_exact_paired_populations_and_source_preservation(make_plan, suite, attempts, messages):
    path, plan = make_plan(suite)
    assert profile.validate(path) == plan
    assert len(plan["schedule"]) == attempts
    if messages is not None:
        assert plan["expected_messages"] == messages
    assert plan["configuration"]["connection_reuse"] is True
    assert plan["lifecycle_versions"] == {"I13R1_PC1":"i13", "I14_PC1":"i14"}
    assert len(set(plan["arm_ledgers"].values())) == 2
    assert all(profile.arm_plan(plan, arm)["ledger"] == plan["arm_ledgers"][arm] for arm in profile.ARMS)
    assert plan["maximum_total_posts"] == 2 * profile.LIMITS[suite][0]
    assert profile.reused.PARENT == "19e2cdcc"


def test_three_repeats_same_inputs_but_distinct_outputs_and_order(make_plan):
    plans = [make_plan("boundary6", i)[1] for i in (1,2,3)]
    bundles = [profile.checked(Path(p["bundle"])) for p in plans]
    assert bundles[0] == bundles[1] == bundles[2]
    assert len({p["output"] for p in plans}) == 3
    assert plans[0]["schedule"][0]["arm"] != plans[1]["schedule"][0]["arm"]
    assert all(p["prescribed_repeats"] == 3 for p in plans)


def test_diagnostics_use_real_members_permissions_and_explicit_events():
    from gmagent.action_protocol.execution_permissions import can_start_new_own_request
    from gmagent.action_protocol.helpers import actor_member
    from gmagent.group_member_policy import member_actor_type
    b = fixtures.boundary_bundle()
    assert len(b["cases"]) == 6
    for cid, case in b["cases"].items():
        assert len(case["messages"]) == 3
        assert b["contracts"][cid]["diagnostic_only_no_golden_score_claim"]
        assert all(actor_member(case["group_members"], m["author"]) for m in case["messages"])
    c = b["cases"]["i14_visible_approval"]
    assert can_start_new_own_request(actor_member(c["group_members"], "总监-顾"))
    assert member_actor_type(actor_member(c["group_members"], "调研助手")) == "agent"
    parallel = b["cases"]["i14_parallel_child_ack"]
    assert can_start_new_own_request(actor_member(parallel["group_members"], "项目负责人林岚"))
    assert member_actor_type(actor_member(parallel["group_members"], "内容写作助手")) == "agent"
    fail = b["cases"]["i14_running_new_failure"]
    event = fail["runtime_events"][0]
    assert event["before_message_id"] == fail["messages"][1]["id"]
    assert set(event["agent_task_updates"][0]["set"]) == {"status","execution_status","execution_error"}
    assert not any(case.get("runtime_events") for cid,case in b["cases"].items() if cid != "i14_running_new_failure")
    assert b["diagnostic_reviews"]["i14_uncovered"]["required_visible_turns"] == []
    assert b["diagnostic_reviews"]["i14_uncovered"]["required_visible_windows"] == [[1,2,3]]


@pytest.mark.parametrize("mutate", [lambda p:p.update(maximum_posts=999),
    lambda p:p.update(concurrency=4), lambda p:p.update(expected_messages=1),
    lambda p:p["arm_ledgers"].update(I14_PC1=p["arm_ledgers"]["I13R1_PC1"]),
    lambda p:p["schedule"].reverse(), lambda p:p["configuration"].update(connection_reuse=False)])
def test_resealed_budget_configuration_or_population_change_rejected(make_plan, mutate):
    path, plan = make_plan("notice1")
    plan.pop("sha256"); mutate(plan)
    profile.common.save(path, profile.sealed(plan))
    with pytest.raises(ValueError):
        profile.validate(path)


def test_source_registration_includes_all_new_files_and_tests():
    registered = profile.sources()
    for path in [*profile.HERE.glob("*.py"), Path(__file__), ROOT / "docs/v696-lifecycle-i14-evaluation.md"]:
        assert registered[str(path.resolve())] == profile.file_hash(path)


def test_pair_scheduler_two_processes_and_negative_continuation(tmp_path, monkeypatch):
    out = tmp_path / "campaign/suite"
    ids = ["first", "second"]
    plan = {"output":str(out), "campaign_root":str(out.parent), "schedule":profile.schedule(out,ids,1),
        "arm_ledgers":{a:str(out/a/'budget.json') for a in profile.ARMS}}
    monkeypatch.setattr(runner, "validate", lambda _:plan)
    monkeypatch.setattr(runner.inherited.previous.inherited, "hard_stop_check", lambda _:None)
    verified=[]
    monkeypatch.setattr(runner, "verify_row", lambda p,r:verified.append((r['arm'],r['case_id'])))
    running=0;peak=0;launched=[]
    class Process:
        def __init__(self, cmd, **kwargs):
            nonlocal running,peak
            running+=1;peak=max(peak,running);launched.append(cmd)
        def wait(self):
            nonlocal running
            running-=1
            return 1  # Classified negative first attempt must not stop later case.
    monkeypatch.setattr(runner.subprocess, "Popen", Process)
    args=SimpleNamespace(plan=tmp_path/'plan', env_file=tmp_path/'unused', paid_authorized=True)
    assert runner.run_all(args)==0
    assert peak==2 and len(launched)==4 and len(verified)==4
    assert all('scripts.i14_eval.runner' in cmd for cmd in launched)
    assert not (out.parent/'i14_suite.lock').exists()


def test_missing_or_uncertain_receipt_never_retried(tmp_path, monkeypatch):
    out=tmp_path/'campaign/suite'; plan={'output':str(out),'campaign_root':str(out.parent),
        'schedule':profile.schedule(out,['one'],1),'arm_ledgers':{a:str(out/a/'budget.json') for a in profile.ARMS}}
    first=Path(plan['schedule'][0]['output']);first.mkdir(parents=True);(first/'pending_request.jsonl').touch()
    monkeypatch.setattr(runner,'validate',lambda _:plan)
    monkeypatch.setattr(runner.inherited.previous.inherited,'hard_stop_check',lambda _:None)
    def reject(*_):raise ValueError('uncertain_first_attempt')
    monkeypatch.setattr(runner,'verify_row',reject)
    monkeypatch.setattr(runner.subprocess,'Popen',lambda *a,**k:pytest.fail('must_not_retry'))
    with pytest.raises(ValueError,match='uncertain'):
        runner.run_all(SimpleNamespace(plan=tmp_path/'plan',env_file=tmp_path/'unused',paid_authorized=True))


@pytest.mark.parametrize('status,accepted', [('ACCEPT',True),('NEEDS_REVISION',False),('REJECT',False),(None,False)])
def test_rejected_silent_not_counted_as_correct_accepted_silence(status,accepted):
    plans=[] if status is None else [{'message_id':'m','status':status,'interaction':None,
        'verdicts':[{'proposal_kind':'interaction','action':'silence','verdict':'ACCEPT'}]}]
    effect={'runtime_message_id':'m','input':{},'public_actions_this_message':[],
        'snapshot_after_ingest_before_fixture_human_action':{'action_plans':plans}}
    result=analysis.turn_review(effect,[])
    assert result['is_explicit_accepted_silent']==accepted
    assert result['semantic_review']['necessary_reply_fulfilled'] is None


def test_phase_trace_additive_only_no_secret_fields(tmp_path,monkeypatch):
    async def recorded(self,original,client,request,**kwargs):
        self.state['physical_requests']+=1
        request.extensions['gmagent_transport_timing']={'schema':'gmagent-http-timing.1',
            'phase_ms':{'connect':3},'authorization':'SHOULD_NOT_LOG'}
        return httpx.Response(200,request=request,json={})
    monkeypatch.setattr(transport.DiagnosticCircuit,'send',recorded)
    circuit=object.__new__(transport.TimingCircuit);circuit.state={'physical_requests':0};circuit.output=tmp_path
    request=httpx.Request('POST','https://api.deepseek.com/beta/chat/completions',json={'model':'fixed'})
    original=request.content
    asyncio.run(circuit.send(None,None,request))
    assert request.content==original
    text=(tmp_path/'transport_phases.jsonl').read_text()
    assert 'SHOULD_NOT_LOG' not in text and 'connect' in text and 'sequence' in text


def test_run_case_scopes_arm_ledger_and_records_both_reuse_and_lifecycle(tmp_path,monkeypatch):
    monkeypatch.syspath_prepend(str(runner.SOURCE / 'scripts'))
    import calibration_run
    plan={'suite':'main19','schedule':[{'arm':'I14_PC1','case_id':'one'}],
        'arms':profile.ARMS,'lifecycle_versions':profile.LIFECYCLE,
        'arm_ledgers':{'I14_PC1':str(tmp_path/'candidate_budget.json')}}
    monkeypatch.setattr(runner,'validate',lambda _:plan)
    monkeypatch.setattr(calibration_run,'configure',lambda *_:{})
    monkeypatch.setattr(runner.inherited.previous.inherited,'hard_stop_check',lambda _:None)
    for key in ('GM_AGENT_CHAT_CONNECTION_REUSE','GM_AGENT_LIFECYCLE_CONTRACT_VERSION',
                'GM_AGENT_INDEPENDENT_ENTRY_VERSION','GM_AGENT_PROTOCOL_COMPAT_ENABLED','GM_AGENT_ONESHOT_ENTRY_VERSION'):
        monkeypatch.setenv(key,'offline-original')
    async def fake(args):
        actual=runner.inherited.previous.inherited.validate(args.plan)
        assert actual['ledger']==plan['arm_ledgers']['I14_PC1']
        policy=calibration_run.configure(args.env_file,'OFF')
        assert policy['GM_AGENT_CHAT_CONNECTION_REUSE']=='1'
        assert policy['GM_AGENT_LIFECYCLE_CONTRACT_VERSION']=='i14'
        assert policy['GM_AGENT_INDEPENDENT_ENTRY_VERSION']=='i11'
        assert runner.inherited.previous.inherited.DiagnosticCircuit is transport.TimingCircuit
        return 0
    monkeypatch.setattr(runner.inherited.previous.inherited,'run_case',fake)
    args=SimpleNamespace(plan=tmp_path/'plan',arm='I14_PC1',case_id='one',env_file=tmp_path/'unused',dry_run=True,paid_authorized=False)
    assert asyncio.run(runner.run_case(args))==0


def test_archived_analysis_cannot_drop_attempts(make_plan):
    _,plan=make_plan('notice1')
    plan['schedule']=[]
    with pytest.raises(ValueError,match='population'):
        analysis.analyze(plan)


def test_null_interaction_on_formal_dispatch_is_not_explicit_silence():
    effect={'runtime_message_id':'m','input':{},'public_actions_this_message':[],
        'snapshot_after_ingest_before_fixture_human_action':{'action_plans':[{'message_id':'m','status':'ACCEPT',
            'interaction':None,'verdicts':[{'proposal_kind':'execution','action':'dispatch_agent','verdict':'ACCEPT'}]}]}}
    assert analysis.turn_review(effect,[])['is_explicit_accepted_silent'] is False


def test_archived_real_effects_review_null_interaction_and_needs_revision():
    paths=[ROOT/'eval_i13_r1_20260917/main19/I13R1_PC1'/cid/'message_effects.jsonl' for cid in ('c01','c13')]
    if not all(p.exists() for p in paths):
        pytest.skip('historical paid artifacts are not portable test prerequisites')
    all_turns=[]
    for path in paths:
        prior=[]
        for effect in analysis.rows(path):
            result=analysis.turn_review(effect,prior)
            all_turns.append(result)
            prior.extend(result['visible_actions'])
    assert any(t['is_explicit_accepted_silent'] for t in all_turns)
    assert any(t['plan_status']=='NEEDS_REVISION' and not t['is_explicit_accepted_silent'] for t in all_turns)


def test_diagnostics_cannot_be_scored_as_golden_and_history_kept():
    with pytest.raises(ValueError,match='no_golden'):
        analysis.score_command({'suite':'boundary6'},Path('unused'))
    command=analysis.score_command({'suite':'main19','bundle':'fixed','output':'out','arms':profile.ARMS},Path('report'))
    assert command.count('--run')==2
    assert any('V696_best_20260828=' in x for x in command)
    assert any('V696_CAL20260912=' in x for x in command)
