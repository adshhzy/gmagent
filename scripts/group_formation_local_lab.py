"""Loopback-only IM host and real participant service for integration experiments.

Run through run_group_formation_im_benchmark.py. Synthetic roster only. This is a
local test host, not a Kafka/production IM connector or a real group executor.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timezone
import functools
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

ROOT = Path(__file__).resolve().parents[1]
TRACE = ContextVar("formation_lab_trace", default=None)
STAGE = ContextVar("formation_lab_stage", default="other")
LOCK = threading.Lock()


def roster():
    people = [{"id": "lab-owner", "displayName": "测试发起人", "actorType": "human"},
              {"id": "lab-han", "displayName": "韩舟", "actorType": "human", "aliases": ["韩舟"]},
              {"id": "lab-he", "displayName": "何嘉", "actorType": "human", "aliases": ["何嘉"]}]
    for i, (cap, name, description) in enumerate([
        ("research", "技术调研", "查找技术资料，比较数据库迁移方案"),
        ("architecture", "架构设计", "评估系统架构、迁移步骤和兼容性"),
        ("security", "安全评审", "评估权限和数据安全风险"),
        ("cost_analysis", "成本分析", "分析预算、采购报价和维护成本"),
        ("writing", "报告撰写", "将讨论和调研结果整理成中文报告"),
    ]):
        people.append({"id": f"lab-agent-{i}", "displayName": f"测试{name}助手",
                       "actorType": "agent", "roles": [cap], "metadata": {
                           "enabled": True, "description": description,
                           "capabilities": [{"id": cap, "name": name, "description": description,
                                             "tags": [name], "level": 1.0}]}})
    return people


def event(message_id, channel, text, reply_to=None):
    return {"schemaVersion": "1.0", "eventId": "evt-" + message_id,
            "eventType": "message.created", "tenantId": "formation-local-lab",
            "platform": "synthetic-im", "conversation": {"id": channel, "name": "本地联调", "conversationType": "group"},
            "messageId": message_id, "sender": roster()[0], "members": roster(),
            "content": {"text": text, "replyToMessageId": reply_to},
            "timestamp": datetime.now(timezone.utc).isoformat(), "traceId": message_id,
            "forceMock": False}


def record(stage, **data):
    row = {"timestamp": time.time(), "traceId": TRACE.get(), "stage": stage, **data}
    encoded = json.dumps(row, ensure_ascii=False, default=str)
    for name in ("DEEPSEEK_API_KEY", "GM_AGENT_ORCHESTRATION_TOKEN"):
        secret = os.environ.get(name)
        if secret:
            encoded = encoded.replace(secret, "[REDACTED]")
    with LOCK, (Path(os.environ["GF_LAB_OUTPUT"]) / "timings.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(encoded + "\n")


def instrument(*, legacy=False):
    """Observation only, installed in the isolated child before app construction."""
    original_send = httpx.AsyncClient.send

    async def send(self, request, **kwargs):
        if request.url.host != "api.deepseek.com" or request.url.scheme != "https":
            raise RuntimeError("local_lab_outbound_destination_blocked")
        body = json.loads(request.content)
        started = time.perf_counter()
        data = {}
        status = None
        try:
            response = await original_send(self, request, **kwargs)
            status = response.status_code
            data = response.json()
            return response
        finally:
            choices = data.get("choices") or [{}]
            message = choices[0].get("message") or {}
            proposal = message.get("content") or "".join(
                item.get("function", {}).get("arguments", "") for item in message.get("tool_calls", []))
            record("provider", parentStage=STAGE.get(), status=status,
                   elapsedMs=round((time.perf_counter() - started) * 1000, 3),
                   model=body.get("model"), thinking=body.get("thinking"),
                   maxTokens=body.get("max_tokens"), usage=data.get("usage"),
                   finishReason=choices[0].get("finish_reason"), proposal=proposal,
                   reasoningCharacters=len(message.get("reasoning_content") or ""))
    httpx.AsyncClient.send = send

    def blocked(*args, **kwargs):
        raise RuntimeError("local_lab_external_effect_blocked")
    httpx.Client.send = blocked

    def watch(owner, name, stage):
        original = getattr(owner, name)

        @functools.wraps(original)
        async def wrapped(*args, **kwargs):
            started = time.perf_counter()
            token = STAGE.set(stage)
            error = None
            reason = None
            try:
                return await original(*args, **kwargs)
            except BaseException as exc:
                error = type(exc).__name__
                reason = getattr(exc, "reason_code", None)
                raise
            finally:
                record(stage, elapsedMs=round((time.perf_counter() - started) * 1000, 3), errorType=error, reasonCode=reason)
                STAGE.reset(token)
        setattr(owner, name, wrapped)

    from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
    if legacy:
        from gmagent.group_formation.service import GroupFormationService
        watch(GroupFormationLLMInterpreter, "_run", "recommendation_parse")
        watch(GroupFormationService, "prepare_session_async", "agent_recommendation")
        return
    from gmagent.async_processing import AsyncIMProcessingService
    from gmagent.group_formation.participants import ParticipantFormationService
    from gmagent.group_formation.participant_agents import ParticipantAgentResolver
    original_job = AsyncIMProcessingService._process_job

    async def process_job(self, job, worker_id):
        token = TRACE.set(job["payload"].get("traceId") or job["payload"].get("messageId"))
        started = time.perf_counter()
        try:
            return await original_job(self, job, worker_id)
        finally:
            record("worker_processing", elapsedMs=round((time.perf_counter() - started) * 1000, 3))
            TRACE.reset(token)
    AsyncIMProcessingService._process_job = process_job
    watch(ParticipantFormationService, "interpret", "participant_parse")
    watch(ParticipantAgentResolver, "recommend", "agent_recommendation")
    watch(GroupFormationLLMInterpreter, "interpret_request", "recommendation_parse")
    from gmagent.group_formation.service import GroupFormationService
    watch(GroupFormationService, "recommend_async", "recommendation_service")

    def watch_sync(owner, name, stage):
        original = getattr(owner, name)

        @functools.wraps(original)
        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            error = None
            try:
                return original(*args, **kwargs)
            except BaseException as exc:
                error = type(exc).__name__
                raise
            finally:
                record(stage, elapsedMs=round((time.perf_counter() - started) * 1000, 3), errorType=error)
        setattr(owner, name, wrapped)

    from gmagent.group_formation import participant_operations, llm_interpreter
    from gmagent.group_formation.participant_repository import ParticipantDraftRepository
    watch_sync(participant_operations, "parse_operation_result", "operation_validation")
    watch_sync(llm_interpreter, "parse_group_formation_analysis", "recommendation_validation")
    watch_sync(ParticipantDraftRepository, "mutate", "draft_transaction")


def backend_app():
    instrument()
    from gmagent.api import create_integration_router
    from gmagent.async_processing import AsyncIMProcessingService
    from gmagent.core_service import ContextProvider, GMAgentCoreService
    from gmagent.runtime_policy import validate_runtime_policy
    validate_runtime_policy()
    core = GMAgentCoreService(db_path=os.environ["GM_AGENT_DB_PATH"], context_provider=ContextProvider())
    processing = AsyncIMProcessingService(core, worker_count=2, debounce_ms=0,
                                          poll_interval_ms=25, max_attempts=1, batching_enabled=False)

    @asynccontextmanager
    async def lifespan(app):
        await processing.start()
        yield
        await processing.stop()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_integration_router(core, processing_service=processing))

    @app.get("/healthz")
    def health():
        import inspect
        from gmagent.group_formation import participants, participant_operations, participant_pending
        from gmagent.group_formation.continuation import setting, timeout_seconds
        # Read the actual default from the loaded implementation, avoiding another
        # stale harness constant that could disagree with the provider request.
        import ast
        source = inspect.getsource(participants)
        defaults = [node.args[1].value for node in ast.walk(ast.parse(source))
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "setting" and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS"]
        default = defaults[0] if len(defaults) == 1 else None
        return {"ok": True, "realModel": True, "realRecommender": True, "realIMExecutor": False,
                "parserMaxOutputTokens": setting("GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS", default, 128, 1024)
                    if default is not None else None,
                "parserTimeoutSeconds": timeout_seconds(),
                "parserProtocol": os.getenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy"),
                "productSourceSha256": {module.__name__: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
                                        for module in (participants, participant_operations, participant_pending)}}
    return app


def legacy_backend_app():
    instrument(legacy=True)
    import gmagent.service_logging as service_logging
    service_logging.LOG_DIR = Path(os.environ["GF_LAB_OUTPUT"]) / "service-logs"
    import server

    @server.app.middleware("http")
    async def tracing(request, call_next):
        token = TRACE.set(request.headers.get("X-Lab-Trace"))
        try:
            return await call_next(request)
        finally:
            TRACE.reset(token)
    return server.app


def host_app():
    from gmagent.group_formation.im_client import FormationIMClient
    from gmagent.integration_schema import IMMessageEvent
    path = Path(os.environ["GF_LAB_OUTPUT"]) / "host.sqlite3"

    @contextmanager
    def db():
        connection = sqlite3.connect(path, timeout=20)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    with db() as conn:
        conn.executescript("""
          CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, channel TEXT, text TEXT,
            event TEXT, receipt TEXT, started REAL, accepted REAL);
          CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY, platform_id TEXT UNIQUE,
            payload TEXT, delivered REAL, rendered REAL);
        """)
    headers = {"Authorization": "Bearer " + os.environ["GM_AGENT_ORCHESTRATION_TOKEN"]}
    client = httpx.AsyncClient(base_url=os.environ["GF_LAB_BACKEND"], headers=headers, timeout=35, trust_env=False)
    bridge = FormationIMClient(client)
    consumer = "local-lab-relay"

    async def relay():
        # Separate HTTP delivery hop, then ACK. Platform ID/outbox mapping is durable.
        async with httpx.AsyncClient(timeout=10, trust_env=False) as delivery:
            while True:
                try:
                    claim = await client.post("/api/v1/outbox/claims", json={"consumer": consumer, "channel": "im", "limit": 20})
                    claim.raise_for_status()
                    for item in claim.json()["items"]:
                        response = await delivery.post(os.environ["GF_LAB_HOST"] + "/lab/delivery", json=item)
                        response.raise_for_status()
                        ack = await client.post(f"/api/v1/outbox/{item['id']}/ack", json={
                            "consumer": consumer, "deliveryId": response.json()["deliveryId"]})
                        ack.raise_for_status()
                except httpx.HTTPError as exc:
                    record("relay_error", errorType=type(exc).__name__)
                await asyncio.sleep(0.05)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(relay())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await client.aclose()

    app = FastAPI(lifespan=lifespan)

    @app.get("/healthz")
    def health():
        return {"ok": True, "localSimulation": True}

    @app.get("/")
    def page():
        return FileResponse(ROOT / "web" / "participant-im-lab.html")

    @app.get("/participant-im-card.mjs")
    def module():
        return FileResponse(ROOT / "web" / "participant-im-card.mjs", media_type="text/javascript")

    @app.post("/lab/messages")
    async def submit(body: dict):
        message_id = str(body.get("messageId") or uuid.uuid4().hex)
        text, channel = body.get("text"), str(body.get("channel") or "manual")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(422, "text_required")
        with db() as conn:
            previous = conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
            if previous and (previous["text"] != text or previous["channel"] != channel):
                raise HTTPException(409, "message_id_content_conflict")
            if previous:
                payload = json.loads(previous["event"])
            else:
                reply = body.get("replyToMessageId")
                if reply:
                    row = conn.execute("SELECT id,payload FROM deliveries WHERE platform_id=?", (reply,)).fetchone()
                    if not row:
                        raise HTTPException(409, "unknown_reply")
                    delivered_payload = json.loads(row["payload"]).get("payload", {})
                    source_id = delivered_payload.get("sourceMessageId")
                    source = conn.execute("SELECT channel FROM messages WHERE id=?", (source_id,)).fetchone()
                    if not source or source["channel"] != channel:
                        raise HTTPException(403, "reply_scope_mismatch")
                    reply = row["id"]
                payload = event(message_id, channel, text, reply)
                conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?)", (
                    message_id, channel, text, json.dumps(payload, ensure_ascii=False), None, time.time(), None))
        # Stable persisted event allows exact replay after an uncertain submission.
        outcome = await bridge.submit(IMMessageEvent.model_validate(payload))
        with db() as conn:
            conn.execute("UPDATE messages SET receipt=?,accepted=COALESCE(accepted,?) WHERE id=?", (
                json.dumps(outcome.response, ensure_ascii=False), time.time(), message_id))
        return {"messageId": message_id, "disposition": outcome.disposition,
                "receiptId": outcome.receipt_id, "acceptanceMs": outcome.request_ms}

    @app.get("/lab/messages/{message_id}")
    async def state(message_id: str):
        from gmagent.group_formation.im_client import classify_response
        with db() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if not row:
            raise HTTPException(404, "unknown_message")
        if not row["receipt"]:
            return {"messageId": message_id, "disposition": "submission_unknown"}
        outcome = classify_response(json.loads(row["receipt"]))
        if outcome.disposition == "pending":
            outcome = await bridge.resume(outcome.receipt_id)
            with db() as conn:
                conn.execute("UPDATE messages SET receipt=? WHERE id=?", (
                    json.dumps(outcome.response, ensure_ascii=False), message_id))
        with db() as conn:
            deliveries = []
            for item in conn.execute("SELECT * FROM deliveries ORDER BY delivered"):
                payload = json.loads(item["payload"])
                if payload.get("payload", {}).get("sourceMessageId") == message_id:
                    deliveries.append({"id": item["id"], "platformMessageId": item["platform_id"],
                                       "payload": payload["payload"],
                                       "deliveryMs": (item["delivered"] - row["started"]) * 1000,
                                       "renderMs": ((item["rendered"] - row["started"]) * 1000
                                                    if item["rendered"] is not None else None)})
        return {"messageId": message_id, "disposition": outcome.disposition,
                "allowGenericFallback": outcome.allow_generic_fallback,
                "genericExecuted": False, "receipt": outcome.response, "deliveries": deliveries,
                "elapsedMs": (time.time() - row["started"]) * 1000}

    @app.get("/lab/history")
    def history(channel: str = "manual"):
        with db() as conn:
            return {"messageIds": [row["id"] for row in conn.execute(
                "SELECT id FROM messages WHERE channel=? AND receipt IS NOT NULL ORDER BY started", (channel,))]}

    @app.post("/lab/delivery")
    def deliver(body: dict):
        item_id = body.get("id")
        if not isinstance(item_id, str) or not item_id.startswith("out_"):
            raise HTTPException(422, "invalid_outbox")
        platform_id = "local-im:" + item_id
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,NULL)", (
                item_id, platform_id, json.dumps(body, ensure_ascii=False), time.time()))
        return {"deliveryId": platform_id}

    @app.post("/lab/rendered/{item_id}")
    def rendered(item_id: str):
        with db() as conn:
            cursor = conn.execute("UPDATE deliveries SET rendered=COALESCE(rendered,?) WHERE id=?", (time.time(), item_id))
            if cursor.rowcount != 1:
                raise HTTPException(404, "unknown_delivery")
        return {"ok": True}

    @app.post("/lab/drafts/{draft_id}/actions")
    async def edit(draft_id: str, body: dict):
        # Single synthetic principal. Never accept arbitrary requester/tenant IDs.
        started = time.time()
        outcome = await bridge.edit(draft_id, body["command"], group_key=body["groupKey"], requester_id="lab-owner")
        message_id = body["command"]["operationId"]
        channel = outcome.result["group"]["groupId"]
        with db() as conn:
            conn.execute("INSERT OR IGNORE INTO messages VALUES(?,?,?,?,?,?,?)", (
                message_id, channel, "编辑建群草稿成员（卡片操作）", "{}",
                json.dumps(outcome.response, ensure_ascii=False), started, time.time()))
        return outcome.response

    @app.get("/lab/drafts/{draft_id}/candidates")
    async def candidates(draft_id: str, groupKey: str, kind: str = "human"):
        if kind not in {"human", "agent"}:
            raise HTTPException(422, "invalid_member_kind")
        return await bridge.candidates(draft_id, group_key=groupKey, requester_id="lab-owner", kind=kind)
    return app
