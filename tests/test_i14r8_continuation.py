"""Continuation classifies one exact preflight failure, never arbitrary errors."""
import asyncio
from types import SimpleNamespace
import pytest
from scripts import i14r8_continue as tool


@pytest.mark.parametrize('duplicate', [True, False])
def test_exception_retained_and_only_exact_identity_failure_continues(monkeypatch, tmp_path, duplicate):
    from gmagent.independent_entry.wire import IntakeWire
    class Circuit:
        def __init__(self):
            self.state = {}; self.output = tmp_path; self.ledger = tmp_path/'budget.json'
        def stop(self, reason): self.state['stop_reason'] = reason
    monkeypatch.setattr(tool.campaign.runner, 'TimingCircuit', Circuit)
    async def fake_run(args):
        c = tool.campaign.runner.TimingCircuit()
        payload = {'messages':[{'message_id':'m'}], 'group_directory':[{'id':'same'},{'id':'same'}]}
        if not duplicate: payload['messages'] = []
        with pytest.raises(ValueError) as caught:
            IntakeWire(payload)
        c.stop('ingest_exception_ValueError')
        if duplicate:
            assert str(caught.value) == 'independent_entry_ambiguous_directory_identity'
            assert not c.state.get('stop_reason')
            assert c.state['review_events'][0]['exact_error'] == str(caught.value)
        else:
            assert c.state['stop_reason'] == 'ingest_exception_ValueError'
        c.stop('http402')
        assert c.state['stop_reason'] == 'http402'
        return 1  # A rejected case remains failed, never becomes a success.
    monkeypatch.setattr(tool.campaign, 'run_case', fake_run)
    assert asyncio.run(tool.run_case(SimpleNamespace())) == 1


def test_registered_continuation_never_replays_prefix():
    if not (tool.TARGET/'plan.json').exists():
        pytest.skip('local paid evidence is not a portable unit-test prerequisite')
    # Archived evidence remains valid after documentation-only commits; this
    # test is not permission to resume paid calls from a changed checkout.
    p = tool.checked(tool.TARGET/'plan.json')
    old = tool.checked(tool.ORIGINAL)
    assert len(p['entries']) == 105
    assert {e['case_id'] for e in old['entries'][:23]}.isdisjoint(e['case_id'] for e in p['entries'])
    assert p['runtime']['sha256'] == old['runtime']['sha256']
    assert p['base_tokens'] == 565398 and p['base_posts'] == 103


@pytest.mark.parametrize('error,posts,allowed', [
    ('independent_entry_ambiguous_directory_identity',0,True),
    ('another_runtime_error',0,False),
    ('independent_entry_ambiguous_directory_identity',1,False),
])
def test_receipt_classification_requires_exact_error_and_zero_calls(tmp_path, monkeypatch, error, posts, allowed):
    from scripts import i14r8_finish as finish
    tool.append(tmp_path/'message_effects.jsonl',{'exception_type':'ValueError','physical_requests':posts})
    tool.save(tmp_path/'job/cases/c.json',{'summary':{'error':'ValueError: '+error}})
    monkeypatch.setattr(finish.campaign.runner,'_INSPECT',lambda *a: {'retained_failed':True})
    with finish.receipt_scope():
        if allowed:
            assert finish.campaign.runner._INSPECT({}, {'output':str(tmp_path)})['retained_failed']
        else:
            with pytest.raises(AssertionError): finish.campaign.runner._INSPECT({}, {'output':str(tmp_path)})


def test_late_directory_rejection_keeps_successful_prefix(tmp_path, monkeypatch):
    from scripts import i14r8_complete as complete
    tool.append(tmp_path/'message_effects.jsonl',{'exception_type':None,'physical_requests':2})
    tool.append(tmp_path/'message_effects.jsonl',{'exception_type':'ValueError','physical_requests':0})
    tool.save(tmp_path/'job/cases/c.json',{'summary':{'error':'ValueError: independent_entry_ambiguous_directory_identity'}})
    calls=[]
    monkeypatch.setattr(complete.campaign.runner,'_INSPECT',lambda *a:calls.append(a)or {'model_run_valid':False})
    with complete.receipt_scope():
        assert complete.campaign.runner._INSPECT({}, {'output':str(tmp_path)})=={'model_run_valid':False}
    assert len(calls)==1  # Original transport/provenance audit is still required.
