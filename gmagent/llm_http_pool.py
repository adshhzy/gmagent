"""Explicit worker-lifetime, loop-bound HTTP pool. No dialogue or model policy."""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
from http.cookiejar import CookieJar, DefaultCookiePolicy
import os

import httpx


_POOL = ContextVar('gmagent_worker_http_pool', default=None)


class _NoCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


async def close_safely(awaitable):
    closing = asyncio.create_task(awaitable)
    cancelled = None
    while not closing.done():
        try:
            await asyncio.shield(closing)
        except asyncio.CancelledError as exc:
            cancelled = exc
    closing.result()
    if cancelled is not None:
        raise cancelled


class WorkerHTTPPool:
    def __init__(self, capacity=8):
        self.loop = asyncio.get_running_loop()
        self.capacity = capacity
        self.slots = asyncio.Semaphore(capacity)
        self.entries = {}
        self.closed = False
        self.idle = asyncio.Event()
        self.idle.set()
        self.active = 0

    @asynccontextmanager
    async def client(self, endpoint, headers):
        if self.closed or self.loop is not asyncio.get_running_loop():
            raise RuntimeError('http_pool_closed_or_wrong_loop')
        # Origin + opaque auth/config identity; neither raw credentials nor key are logged.
        url = httpx.URL(endpoint)
        identity = repr(sorted((k.lower(), str(v)) for k, v in headers.items()))
        key = (url.scheme, url.host, url.port, sha256(identity.encode()).digest())
        async with self.slots:
            if self.closed:
                raise RuntimeError('http_pool_closed')
            entry = self.entries.get(key)
            retired = None
            if entry is None:
                if len(self.entries) >= self.capacity:
                    old_key = next(k for k, value in self.entries.items() if value[1] == 0)
                    retired = self.entries.pop(old_key)[0]
                entry = [httpx.AsyncClient(
                    cookies=CookieJar(policy=_NoCookies()),
                    limits=httpx.Limits(max_connections=self.capacity,
                                       max_keepalive_connections=2, keepalive_expiry=30),
                ), 0]
                self.entries[key] = entry
            entry[1] += 1
            self.active += 1
            self.idle.clear()
            try:
                if retired is not None:
                    await close_safely(retired.aclose())
                yield entry[0]
            finally:
                entry[1] -= 1
                self.active -= 1
                if not self.active:
                    self.idle.set()

    async def aclose(self):
        self.closed = True
        await self.idle.wait()
        clients = [entry[0] for entry in self.entries.values()]
        self.entries.clear()
        results = await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result


def current_pool():
    pool = _POOL.get()
    return pool if pool and not pool.closed and pool.loop is asyncio.get_running_loop() else None


@asynccontextmanager
async def llm_http_session():
    scope = os.getenv('GM_AGENT_CHAT_CONNECTION_POOL_SCOPE', 'worker').strip()
    if scope not in {'worker', 'ingest'}:
        raise ValueError('GM_AGENT_CHAT_CONNECTION_POOL_SCOPE must be worker or ingest')
    if os.getenv('GM_AGENT_CHAT_CONNECTION_REUSE', '0').strip() != '1' or scope == 'ingest' or current_pool():
        yield
        return
    pool = WorkerHTTPPool()
    token = _POOL.set(pool)
    try:
        yield
    finally:
        _POOL.reset(token)
        await close_safely(pool.aclose())


def worker_chat_connections(method):
    @wraps(method)
    async def wrapped(*args, **kwargs):
        async with llm_http_session():
            return await method(*args, **kwargs)
    return wrapped
