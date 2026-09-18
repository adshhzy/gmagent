"""Real queue/storage/workers with offline model: not an LLM performance claim."""
import asyncio
from collections import defaultdict
import pytest
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.core_service import GMAgentCoreService
from gmagent.llm_http_pool import current_pool
from test_async_processing import _event


@pytest.mark.parametrize('groups,burst',[(1,1),(1,3),(2,3)])
def test_sparse_bursts_cross_batch_lifetime_and_group_isolation(tmp_path,monkeypatch,groups,burst):
    monkeypatch.setenv('GM_AGENT_CHAT_CONNECTION_REUSE','1')
    monkeypatch.setenv('GM_AGENT_CHAT_CONNECTION_POOL_SCOPE','worker')
    core=GMAgentCoreService(db_path=tmp_path/'isolated.db')
    # A 10ms window can legitimately expire during SQLite submissions on Windows.
    # Use a real bounded burst window, not a claim that arbitrary arrivals coalesce.
    service=AsyncIMProcessingService(core,worker_count=2,debounce_ms=100,poll_interval_ms=5,
                                     batch_quiet_window_ms=100,batch_max_wait_ms=300)
    seen=[]; active=defaultdict(int); peak=0; both_groups_entered=None
    def wrap(original):
        async def run(event,*args,**kwargs):
            nonlocal peak
            events=event if isinstance(event,list) else [event]
            group=events[0].conversation.id
            assert all(e.conversation.id==group for e in events)
            active[group]+=1
            assert active[group]==1
            peak=max(peak,sum(active.values()))
            p=current_pool();assert p is not None
            seen.append((asyncio.current_task().get_name(),p,len(events)))
            try:
                if groups>1:
                    # Prove independent workers can enter concurrently, without
                    # assuming SQLite scheduling finishes within a 50ms sleep.
                    if sum(active.values())==groups: both_groups_entered.set()
                    await asyncio.wait_for(both_groups_entered.wait(),3)
                await asyncio.sleep(.05)
                return await original(event,*args,**kwargs)
            finally: active[group]-=1
        return run
    monkeypatch.setattr(core,'ingest_im_event',wrap(core.ingest_im_event))
    monkeypatch.setattr(core,'ingest_im_event_batch',wrap(core.ingest_im_event_batch))
    async def scenario():
        nonlocal both_groups_entered
        both_groups_entered=asyncio.Event()
        receipts=[]
        async def submit_wave(wave):
            for g in range(groups):
                for i in range(burst):
                    n=wave*burst+i+1
                    receipts.append(await service.submit(_event(f'e-{g}-{n}',f'm-{g}-{n}',group_id=f'g-{g}',sequence=n)))
        async def complete():
            for _ in range(300):
                states=[await service.get_receipt(r['receiptId']) for r in receipts]
                if all(r['status']=='completed' for r in states): return states
                await asyncio.sleep(.01)
            raise AssertionError('queue did not complete')
        await submit_wave(0)
        await service.start()
        try:
            await complete()
            await asyncio.sleep(.03)
            await submit_wave(1)
            states=await complete()
            if burst>1:
                assert all(r['analysisMode']=='micro_batch' and r['batchSize']==burst for r in states), [(r.get('analysisMode'),r.get('batchSize'),r.get('fallbackReason')) for r in states]
            for g in range(groups):
                r=next(r for r in receipts if core.state(r['groupKey'])['messages'][0]['id']==f'm-{g}-1')
                assert [m['id'] for m in core.state(r['groupKey'])['messages']]==[f'm-{g}-{n}' for n in range(1,2*burst+1)]
            by_worker=defaultdict(set)
            for w,p,_ in seen: by_worker[w].add(id(p))
            assert all(len(ids)==1 for ids in by_worker.values())
        finally: await service.stop()
        assert all(p.closed for _,p,_ in seen)
    asyncio.run(scenario())
    if groups>1: assert peak==2
