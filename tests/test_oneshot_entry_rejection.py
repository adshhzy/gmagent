from types import SimpleNamespace
import pytest
from test_oneshot_entry_runtime import _fixture
from gmagent.oneshot_entry.entrypoint import apply_entry


@pytest.mark.parametrize('metadata', [{'messageVersion': 'bad'}, {'messageVersion': 1.9},
                                    {'messageVersion': True}, {'messageVersion': 0}, {'sequence': 3.9}])
def test_entry_rejection_preserves_proposal_not_cost_router_silence(metadata):
    store, item, context, request = _fixture()
    item.oneshot_request = request
    item.message.metadata.update(metadata)
    orchestrator = SimpleNamespace(store=store, snapshot=store.snapshot)
    result = apply_entry(orchestrator, item, batch_work_refs={},
                         group_members=list(context.group_members), formation_policy=context.formation_policy)
    assert result['processing_status'] == 'rejected'
    assert result['oneshot_entry_committed'] is False
    assert store.decisions[-1]['source'] == 'oneshot_entry_rejection'
    assert store.decisions[-1]['action'] == 'processing_failed'
    assert store.llm_calls[-1]['oneshot_request'] == request
    assert store.tasks == {} and store.agent_tasks == []
