import asyncio
import httpx
import pytest

from gmagent import llm_http_pool as pool
from gmagent import llm_http_transport as transport
from gmagent.async_processing import AsyncIMProcessingService


@pytest.fixture
def network(monkeypatch):
    monkeypatch.setenv('GM_AGENT_CHAT_CONNECTION_REUSE', '1')
    monkeypatch.setenv('GM_AGENT_CHAT_CONNECTION_POOL_SCOPE', 'worker')
    clients, requests = [], []
    original = httpx.AsyncClient

    async def handle(request):
        requests.append(request)
        await asyncio.sleep(0)
        return httpx.Response(200, headers={'set-cookie': 'private=blocked; Path=/'}, json={'ok':True})

    def factory(**kwargs):
        c = original(**kwargs, transport=httpx.MockTransport(handle), trust_env=False)
        clients.append(c)
        return c
    monkeypatch.setattr(pool.httpx, 'AsyncClient', factory)
    return clients, requests


async def call(key='test-a', host='one.invalid', timeout=7):
    async with transport.llm_http_scope(owner=object()):
        return await transport.post_chat(f'https://{host}/v1/chat/completions',
            headers={'Authorization':f'Bearer {key}'}, json={'model':'test','messages':[]}, timeout_seconds=timeout)


def test_cross_message_batch_and_concurrent_scope_isolated(network):
    clients, requests = network
    async def run():
        async with pool.llm_http_session():
            first = await call()
            async with pool.llm_http_session():
                await asyncio.gather(call(timeout=3), call(timeout=11), call('test-b'),call(host='two.invalid'))
            await call()
            assert len(clients)==3 and not any(c.is_closed for c in clients)
            assert first.extensions['gmagent_transport_timing']['connection_scope']=='worker'
        assert all(c.is_closed for c in clients)
    asyncio.run(run())
    assert all('cookie' not in r.headers for r in requests)
    assert all(not list(c.cookies.jar) for c in clients)
    assert requests[1].extensions['timeout']['read']==3
    assert requests[2].extensions['timeout']['read']==11
    assert requests[3].headers['authorization']=='Bearer test-b'
    assert requests[0].content==requests[-1].content


def test_ingest_comparison_mode_and_fresh_event_loops(network,monkeypatch):
    clients,_=network
    async def run():
        async with pool.llm_http_session():
            await call(); await call()
    asyncio.run(run()); asyncio.run(run())
    assert len(clients)==2 and all(c.is_closed for c in clients)
    monkeypatch.setenv('GM_AGENT_CHAT_CONNECTION_POOL_SCOPE','ingest')
    asyncio.run(run())
    assert len(clients)==4 and all(c.is_closed for c in clients)


def test_bounded_partitions_rotation_and_closed_pool(network):
    clients,_=network
    async def run():
        p=pool.WorkerHTTPPool(capacity=2)
        for key in ('a','b','c','a'):
            async with p.client('https://one.invalid',{'authorization':key}): pass
            assert len(p.entries)<=2
        await p.aclose()
        with pytest.raises(RuntimeError):
            async with p.client('https://one.invalid',{}): pass
    asyncio.run(run())
    assert len(clients)==4 and all(c.is_closed for c in clients)


def test_cancel_releases_session_and_does_not_close_other_worker(network):
    clients,_=network
    async def run():
        entered=asyncio.Event()
        async def worker():
            async with pool.llm_http_session():
                await call(); entered.set(); await asyncio.Event().wait()
        task=asyncio.create_task(worker())
        await entered.wait()
        async with pool.llm_http_session():
            await call()
            task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
            assert clients[0].is_closed and not clients[1].is_closed
        assert all(c.is_closed for c in clients)
    asyncio.run(run())
    assert hasattr(AsyncIMProcessingService._worker_loop,'__wrapped__')


def test_active_lease_drains_before_close(network):
    async def run():
        p=pool.WorkerHTTPPool(capacity=1)
        async with p.client('https://one.invalid',{}) as c:
            closing=asyncio.create_task(p.aclose())
            await asyncio.sleep(0)
            assert not c.is_closed and not closing.done()
        await closing
        assert c.is_closed
    asyncio.run(run())
