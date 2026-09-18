"""Opt-in ingest-scoped connections and content-free transport timing."""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
import os
import time

import httpx
from .llm_http_pool import current_pool


_SCOPE = ContextVar("gmagent_chat_http_scope", default=None)
_PHASES = {
    "connect_tcp": "connect", "start_tls": "tls",
    "send_request_headers": "send", "send_request_body": "send",
    "receive_response_headers": "receive_headers", "receive_response_body": "body",
}


def connection_reuse_enabled():
    return os.getenv("GM_AGENT_CHAT_CONNECTION_REUSE", "0").strip() == "1"


@asynccontextmanager
async def llm_http_scope(owner=None):
    if not connection_reuse_enabled():
        yield
        return
    if current_pool() is not None:
        yield
        return
    current, task = _SCOPE.get(), asyncio.current_task()
    if current and current[0] is task and current[1] is owner and not current[2].is_closed:
        yield
        return
    client = httpx.AsyncClient()
    token = _SCOPE.set((task, owner, client))
    try:
        yield
    finally:
        _SCOPE.reset(token)
        closing = asyncio.create_task(client.aclose())
        cancelled = None
        while not closing.done():
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError as exc:
                cancelled = exc
        closing.result()
        if cancelled is not None:
            raise cancelled


def scoped_chat_connections(method):
    @wraps(method)
    async def wrapped(self, *args, **kwargs):
        async with llm_http_scope(owner=self):
            return await method(self, *args, **kwargs)
    return wrapped


class _Timing:
    def __init__(self, scoped):
        self.started = time.perf_counter()
        self.pending = {}
        self.data = {
            "schema": "gmagent-http-timing.1", "connection_reuse_enabled": True,
            "scoped_client": scoped, "phase_ms": {}, "observed_phase_events": {},
            "trace_observed": False,
            "measurement": "transport phases, not TTFT or provider compute time",
        }

    async def __call__(self, name, info):
        base, _, event = name.rpartition(".")
        phase = _PHASES.get(base.rsplit(".", 1)[-1])
        if phase is None:
            return
        now = time.perf_counter()
        self.data["trace_observed"] = True
        if event == "started":
            self.pending[base] = now
        elif event in {"complete", "failed"} and base in self.pending:
            elapsed = (now - self.pending.pop(base)) * 1000
            durations, counts = self.data["phase_ms"], self.data["observed_phase_events"]
            durations[phase] = round(durations.get(phase, 0) + elapsed, 3)
            counts[phase] = counts.get(phase, 0) + 1
        self.finish()

    def finish(self):
        self.data["request_elapsed_ms"] = round((time.perf_counter() - self.started) * 1000, 3)


async def post_chat(endpoint, *, headers, json, timeout_seconds):
    if not connection_reuse_enabled():
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            return await client.post(endpoint, headers=headers, json=json)
    scope = _SCOPE.get()
    pool = current_pool()
    scoped = bool(scope and scope[0] is asyncio.current_task() and not scope[2].is_closed)
    timing = _Timing(scoped or pool is not None)
    timing.data['connection_scope'] = 'worker' if pool else 'ingest' if scoped else 'request'
    options = dict(headers=headers, json=json, timeout=timeout_seconds,
                   extensions={"trace": timing, "gmagent_transport_timing": timing.data})
    try:
        if pool is not None:
            acquiring = time.perf_counter()
            async with pool.client(endpoint, headers) as client:
                timing.data['pool_acquire_ms'] = round((time.perf_counter() - acquiring) * 1000, 3)
                response = await client.post(endpoint, **options)
        elif scoped:
            # Old per-request clients never carried provider cookies forward.
            scope[2].cookies.clear()
            response = await scope[2].post(endpoint, **options)
        else:
            async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                response = await client.post(endpoint, **options)
    except BaseException as exc:
        timing.finish()
        exc.response_meta = {**getattr(exc, "response_meta", {}),
                             "transport_timing": deepcopy(timing.data)}
        raise
    timing.finish()
    response.extensions["gmagent_transport_timing"] = timing.data
    return response


__all__ = ["connection_reuse_enabled", "llm_http_scope", "scoped_chat_connections", "post_chat"]
