from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .context import HTTPContextProvider
from .contracts import Feedback, Preflight, Principal, RunRequest, SessionCreate, VersionSelection, WorkspaceSave
from .errors import ReplyError
from .model import ModelGateway
from .service import ReplyService
from .examples import ExampleProvider, mount_examples


def create_app(settings=None, *, provider=None, model=None, search=None, simulator=False):
    settings = settings or Settings.from_env()
    provider = provider or HTTPContextProvider(settings.context_url, settings.context_token)
    if simulator:
        provider = ExampleProvider(provider)
    service = ReplyService(settings, provider,
                           model or ModelGateway(settings), search=search)
    cookie_secret = secrets.token_bytes(32)
    credentials = json.loads(settings.auth_tokens)
    if not isinstance(credentials, dict):
        raise ValueError("REPLY_ASSIST_AUTH_TOKENS must be an object")

    @asynccontextmanager
    async def lifespan(app):
        yield
        await service.stop()
        service.store.close()

    app = FastAPI(title="Reply Assistant", version="0.1.0", lifespan=lifespan)
    app.state.reply_service = service
    app.mount("/assets", StaticFiles(directory=Path(__file__).parent / "web"), name="reply-assets")

    @app.exception_handler(ReplyError)
    async def error_handler(request, error):
        return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def loopback(request):
        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1", "testclient"}:
            raise ReplyError("simulator_local_only", "模拟身份仅限本机；远程接入需配置可信身份", 403)
        parsed = urlsplit(str(request.url))
        if parsed.hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
            raise ReplyError("host_denied", "模拟身份仅允许本机域名", 403)
        origin = request.headers.get("origin")
        if origin and origin != f"{parsed.scheme}://{parsed.netloc}":
            raise ReplyError("origin_denied", "请求来源不匹配", 403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise ReplyError("origin_denied", "不接受跨站辅助请求", 403)

    async def identity(request: Request, group=None):
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
            value = next((v for k, v in credentials.items() if hmac.compare_digest(k, token)), None)
            if value:
                return Principal.model_validate(value)
        if simulator:
            loopback(request)
            cookie = request.cookies.get("reply_assist_browser", "")
            browser, _, signature = cookie.partition(".")
            expected = hmac.new(cookie_secret, browser.encode(), hashlib.sha256).hexdigest()
            actor = request.headers.get("x-reply-actor", "")
            if not browser or not hmac.compare_digest(signature, expected) or not actor or len(actor) > 160:
                raise ReplyError("unauthorized", "请重新打开智能辅助回复", 401)
            group = group or request.headers.get("x-reply-group", "")
            return Principal(tenant_id="local-simulator", user_id=browser + ":" + actor,
                             actor_id=actor, groups=[group])
        raise ReplyError("unauthorized", "需要宿主提供的回复服务身份凭证", 401)

    @app.get("/healthz")
    async def health():
        return {"service": "reply-assistant", "model_configured": bool(settings.api_key),
                "search_provider": settings.search_provider,
                "search_configured": bool(settings.search_api_key) and settings.search_provider in {"tavily", "bocha"},
                "identity": "loopback-simulator" if simulator else "bearer",
                "worker_mode": "single-process"}

    @app.post("/v1/bootstrap")
    async def bootstrap(request: Request):
        if not simulator:
            await identity(request)
            return {"ready": True}
        loopback(request)
        # Preserve a valid browser identity across opening/closing the widget.
        old = request.cookies.get("reply_assist_browser", "")
        browser, _, signature = old.partition(".")
        expected = hmac.new(cookie_secret, browser.encode(), hashlib.sha256).hexdigest()
        if not browser or not hmac.compare_digest(expected, signature):
            browser = secrets.token_hex(24)
        signature = hmac.new(cookie_secret, browser.encode(), hashlib.sha256).hexdigest()
        response = JSONResponse({"ready": True})
        response.set_cookie("reply_assist_browser", browser + "." + signature,
                            httponly=True, samesite="strict", secure=request.url.scheme == "https", max_age=7200)
        return response

    @app.post("/v1/sessions", status_code=201)
    async def create_session(body: SessionCreate, request: Request):
        principal = await identity(request, body.group_id)
        await service.snapshot(principal, body.group_id, [], allow_draft_only=True)
        session = service.store.create(principal, body)
        return service.store.workspace_public(session)

    @app.get("/v1/sessions/{sid}")
    async def get_session(sid: str, request: Request):
        return await service.restore(sid, await identity(request))

    @app.put("/v1/sessions/{sid}/workspace")
    async def save_workspace(sid: str, body: WorkspaceSave, request: Request):
        return await service.save_workspace(sid, await identity(request), body)

    @app.post("/v1/sessions/{sid}/selection")
    async def select_version(sid: str, body: VersionSelection, request: Request):
        return await service.select(sid, await identity(request), body)

    @app.post("/v1/sessions/{sid}/runs", status_code=202)
    async def start_run(sid: str, body: RunRequest, request: Request):
        return await service.start(await identity(request), sid, body)

    @app.get("/v1/runs/{rid}")
    async def get_run(rid: str, request: Request):
        return await service.result(rid, await identity(request))

    @app.get("/v1/runs/{rid}/progress")
    async def get_progress(rid: str, request: Request):
        return service.progress(rid, await identity(request))

    @app.post("/v1/runs/{rid}/cancel")
    async def cancel_run(rid: str, request: Request):
        principal = await identity(request)
        service.store.cancel(rid, principal)
        if rid in service.tasks:
            service.tasks[rid].cancel()
        return {"cancelled": True}

    @app.post("/v1/runs/{rid}/preflight")
    async def preflight(rid: str, body: Preflight, request: Request):
        return await service.preflight(rid, await identity(request), body)

    @app.post("/v1/runs/{rid}/feedback")
    async def feedback(rid: str, body: Feedback, request: Request):
        await service.feedback(rid, await identity(request), body)
        return {"recorded": True}

    @app.delete("/v1/sessions/{sid}")
    async def delete_session(sid: str, request: Request):
        principal = await identity(request)
        service.store.delete(sid, principal)
        service.cache.clear_user(principal)
        service.research_cache.clear_user(principal)
        return {"deleted": True}

    if simulator:
        mount_examples(app, provider, identity, loopback)
    return app
