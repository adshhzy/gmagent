from __future__ import annotations

import json
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from gmagent.api import create_integration_router
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.batch_evaluation import BatchEvaluationManager
from gmagent.core_service import GMAgentCoreService
from gmagent.decision_logging import emit_decision, new_request_id
from gmagent.service_logging import emit as emit_run, request as log_request, start as start_logging
from gmagent.evaluation import evaluate_case, resolve_pending_candidate_for_track
from gmagent.group_profiles import list_group_profiles, load_group_profile
from gmagent.integration_schema import GroupProfileActivationRequest
from gmagent.openai_compatible_chat import StructuredOutputError
from gmagent.orchestration_decomposition_service import OrchestrationDecompositionService
from gmagent.orchestration_evaluation_service import OrchestrationEvaluationService
from gmagent.presets import list_presets, load_evaluation_contract, load_preset
from gmagent.runtime_policy import (
    ProductionMockDisabledError,
    ProductionModelCredentialError,
    public_runtime_policy,
    validate_runtime_policy,
)
from gmagent.schema import (
    BatchEvaluationRequest,
    CandidateActionRequest,
    ChatMessageIn,
    DemoRequest,
    GoldenHumanActionRequest,
    ModelSelectionRequest,
    ScenarioContextRequest,
    TaskGraphBatchEvaluationRequest,
)
from gmagent.storage import create_integration_store
from gmagent.task_graph_batch_evaluation import TaskGraphBatchEvaluationManager
from gmagent.task_graph_golden import (
    list_task_graph_cases,
    load_task_graph_manifest,
    validate_task_graph_golden_suite,
)
from gmagent.conversation_routing import RedisConversationRouteStore, normalize_redis_url

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"


def _load_dotenv() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()
validate_runtime_policy()

DEFAULT_GROUP_MEMBERS = [
    {"name": "Alice", "role": "decision_maker"},
    {"name": "Bob", "role": "owner_candidate"},
    {"name": "Carol", "role": "legal_reviewer"},
    {"name": "Dave", "role": "project_manager"},
]

# Production / CCE: SQL_SERVER + SQL_PASSWD → PostgreSQL (user=cellmem, db=gmagent).
# Tests may set GM_AGENT_TEST_STORE_PATH to a local SQLite file so `import server`
# works without a live Postgres.
_test_store_path = (os.getenv("GM_AGENT_TEST_STORE_PATH") or "").strip()
if _test_store_path:
    from gmagent.integration_store import IntegrationStore

    integration_store = IntegrationStore(_test_store_path)
else:
    integration_store = create_integration_store()
conversation_route_store = None
_conversation_redis_url = normalize_redis_url(os.getenv("GMAGENT_REDIS_URL", ""))
if _conversation_redis_url:
    from redis.asyncio import from_url as redis_from_url


    conversation_route_store = RedisConversationRouteStore(
        redis_from_url(
            _conversation_redis_url,
            password=os.getenv("GMAGENT_REDIS_PASSWORD") or None,
            decode_responses=False,
        ),
        prefix=os.getenv(
            "GMAGENT_REDIS_KEY_PREFIX",
            "gmagent:conversation-route:v1:",
        ),
        delivered_ttl_seconds=int(os.getenv("GMAGENT_CONTINUATION_TTL_SECONDS", "60")),
        running_ttl_seconds=int(os.getenv("GMAGENT_RUNNING_ROUTE_TTL_SECONDS", "600")),
        event_ttl_seconds=int(os.getenv("GMAGENT_ROUTE_EVENT_TTL_SECONDS", "1800")),
    )
core = GMAgentCoreService(
    store=integration_store,
    default_group_members=DEFAULT_GROUP_MEMBERS,
)
async_processing_enabled = os.getenv(
    "GM_AGENT_ASYNC_PROCESSING_ENABLED",
    "true",
).lower() not in {"0", "false", "no"}
async_processing = (
    AsyncIMProcessingService(
        core,
        worker_count=int(os.getenv("GM_AGENT_EMBEDDED_WORKERS", "4")),
        debounce_ms=int(os.getenv("GM_AGENT_DEBOUNCE_MS", "1000")),
        poll_interval_ms=int(os.getenv("GM_AGENT_WORKER_POLL_MS", "100")),
        lease_seconds=int(os.getenv("GM_AGENT_JOB_LEASE_SECONDS", "45")),
        max_attempts=int(os.getenv("GM_AGENT_JOB_MAX_ATTEMPTS", "3")),
        batching_enabled=os.getenv(
            "GM_AGENT_INTENT_BATCHING_ENABLED",
            "true",
        ).lower() not in {"0", "false", "no"},
        batch_max_messages=int(
            os.getenv("GM_AGENT_INTENT_BATCH_MAX_MESSAGES", "8")
        ),
        batch_quiet_window_ms=int(
            os.getenv(
                "GM_AGENT_INTENT_BATCH_QUIET_WINDOW_MS",
                os.getenv("GM_AGENT_DEBOUNCE_MS", "1000"),
            )
        ),
        batch_max_wait_ms=int(
            os.getenv("GM_AGENT_INTENT_BATCH_MAX_WAIT_MS", "3000")
        ),
    )
    if async_processing_enabled
    else None
)


@asynccontextmanager
async def app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if async_processing is not None:
        await async_processing.start()
    try:
        yield
    finally:
        if async_processing is not None:
            await async_processing.stop()
        if conversation_route_store is not None:
            await conversation_route_store.close()


app = FastAPI(
    title="GM Agent Intent Recognition",
    version="0.1.0",
    lifespan=app_lifespan,
)

start_logging()

@app.middleware("http")
async def access_log(request: Request, call_next: Any) -> Any:
    if request.url.path in {"/healthz", "/readyz"}:
        return await call_next(request)
    started = time.perf_counter(); response = None
    try:
        response = await call_next(request)
        return response
    finally:
        client = request.client; server = request.scope.get("server") or ("", 0)
        emit_run("access", "request completed", component="http_server", method=request.method, path=request.url.path, status_code=getattr(response,"status_code",500), duration_ms=int((time.perf_counter()-started)*1000), client_address=getattr(client,"host",""), client_port=getattr(client,"port",0), server_address=server[0], server_port=server[1])


@app.exception_handler(RequestValidationError)
async def orchestration_validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    if request.url.path.startswith("/api/v1/orchestration/"):
        try:
            raw_body = await request.body()
            body: Any = json.loads(raw_body) if raw_body else {}
        except (ValueError, UnicodeDecodeError):
            body = {"unparsed_body": True}
        event = body.get("event") if isinstance(body, dict) and isinstance(body.get("event"), dict) else {}
        conversation = event.get("conversation") if isinstance(event.get("conversation"), dict) else {}
        emit_decision(
            "gmagent.api.validation_error",
            stage="api_validation",
            correlation={
                "request_id": new_request_id(),
                "trace_id": request.headers.get("X-Trace-ID") or event.get("traceId") or "",
                "event_id": request.headers.get("X-Event-ID") or event.get("eventId") or "",
                "post_id": request.headers.get("X-Post-ID") or event.get("messageId") or "",
                "channel_id": request.headers.get("X-Channel-ID") or conversation.get("id") or "",
            },
            basis={"endpoint": request.url.path, "validation_errors": exc.errors()},
            result={"status": 422, "accepted": False},
            input_payload=body,
            level="WARNING",
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(ProductionMockDisabledError)
async def production_mock_disabled_handler(
    _request: Request,
    exc: ProductionMockDisabledError,
) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={
            "detail": {
                "code": "production_mock_disabled",
                "message": str(exc),
            }
        },
    )


@app.exception_handler(ProductionModelCredentialError)
async def production_model_credential_handler(
    _request: Request,
    exc: ProductionModelCredentialError,
) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "detail": {
                "code": "model_provider_not_configured",
                "message": str(exc),
            }
        },
    )


@app.exception_handler(StructuredOutputError)
async def structured_output_error_handler(
    _request: Request,
    exc: StructuredOutputError,
) -> JSONResponse:
    meta = getattr(exc, "planner_meta", {})
    return JSONResponse(
        status_code=502,
        content={
            "detail": {
                "code": "model_structured_output_invalid",
                "message": "模型结构化输出未通过语义校验，请重试当前消息。",
                "retryable": True,
                "category": exc.category,
                "attemptCount": int(meta.get("attempt_count") or 1),
            }
        },
    )


batch_evaluations = BatchEvaluationManager(ROOT / "evaluation_runs")
task_graph_batch_evaluations = TaskGraphBatchEvaluationManager(
    ROOT / "evaluation_runs" / "task_graph"
)

app.mount("/assets", StaticFiles(directory=WEB_ROOT), name="assets")
_gm_orchestration_enabled = os.getenv(
    "GM_AGENT_ORCHESTRATION_ENABLED", "true"
).lower() not in {"0", "false", "no"}
orchestration_evaluation = (
    OrchestrationEvaluationService(
        default_model=os.getenv("GM_AGENT_MODEL"),
        force_mock=os.getenv("GM_AGENT_ENVIRONMENT", "").lower() != "production"
        or os.getenv("GM_AGENT_FORCE_MOCK") == "true",
        conversation_route_store=conversation_route_store,
    )
    if _gm_orchestration_enabled
    else None
)
orchestration_decomposition = (
    OrchestrationDecompositionService(
        default_model=os.getenv("GM_AGENT_MODEL"),
        force_mock=os.getenv("GM_AGENT_ENVIRONMENT", "").lower() != "production"
        or os.getenv("GM_AGENT_FORCE_MOCK") == "true",
    )
    if _gm_orchestration_enabled
    else None
)
app.include_router(
    create_integration_router(
        core,
        processing_service=async_processing,
        orchestration_evaluation=orchestration_evaluation,
        orchestration_decomposition=orchestration_decomposition,
        conversation_route_store=conversation_route_store,
    )
)


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    overview = core.store.overview()
    return {
        "status": "ok",
        "service": "gm-agent-core",
        "storage": overview.get("persistence"),
        "runtimePolicy": public_runtime_policy(),
        "asyncProcessing": {
            "enabled": async_processing is not None,
            "localWorkerCount": (
                async_processing.worker_count
                if async_processing is not None
                else 0
            ),
            "intentBatching": {
                "enabled": bool(
                    async_processing
                    and async_processing.batching_enabled
                ),
                "maxMessages": (
                    async_processing.batch_max_messages
                    if async_processing is not None
                    else 1
                ),
                "quietWindowMs": (
                    async_processing.batch_quiet_window_ms
                    if async_processing is not None
                    else 0
                ),
            },
            **(core.store.processing_overview() if async_processing is not None else {}),
        },
    }


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(
        WEB_ROOT / "index.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/multi-group")
async def multi_group_simulator() -> FileResponse:
    return FileResponse(
        WEB_ROOT / "multi-group.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/chat-simulator")
async def chat_simulator() -> FileResponse:
    return FileResponse(
        WEB_ROOT / "chat-simulator.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/agent-tasks")
async def agent_task_center() -> FileResponse:
    return FileResponse(
        WEB_ROOT / "agent-tasks.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/api/task-dispatches")
async def task_dispatches(
    groupKey: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """WebUI-safe view of the dispatcher's durable task records.

    The browser stays on the GM Agent origin while this BFF endpoint talks to
    the independently deployed dispatcher.  A stopped dispatcher must not make
    persisted intent/AgentTask state unreadable, so unavailability is returned
    as data instead of failing the whole task-center page.
    """
    base_url = os.getenv(
        "GM_TASK_DISPATCHER_API_BASE",
        "http://127.0.0.1:3040",
    ).rstrip("/")
    params: dict[str, Any] = {"limit": max(1, min(limit, 500))}
    if groupKey:
        params["groupKey"] = groupKey
    started = time.perf_counter()
    status_code = 502
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(
                f"{base_url}/api/v1/dispatches",
                params=params,
            )
            status_code = response.status_code
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log_request("gm-task-dispatcher", "GET", f"{base_url}/api/v1/dispatches", status_code, int((time.perf_counter() - started) * 1000), error=type(exc).__name__)
        return {
            "available": False,
            "service": base_url,
            "items": [],
            "error": str(exc),
        }
    log_request("gm-task-dispatcher", "GET", f"{base_url}/api/v1/dispatches", status_code, int((time.perf_counter() - started) * 1000))
    items = payload.get("items") if isinstance(payload, dict) else []
    return {
        "available": True,
        "service": base_url,
        "items": items if isinstance(items, list) else [],
        "error": None,
    }


@app.get("/api/state")
async def get_state(groupKey: str | None = None) -> dict[str, Any]:
    try:
        await core.refresh_runtime_if_shared(groupKey or core.default_group_key)
        return await core.state_consistent(groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None


@app.get("/api/presets")
async def get_presets(source: str = "regular") -> dict[str, Any]:
    try:
        presets = list_presets(source)
    except KeyError:
        raise HTTPException(status_code=400, detail="invalid_preset_source") from None
    return {"source": source, "presets": presets}


@app.get("/api/simulator/group-profiles")
async def get_group_profiles() -> dict[str, Any]:
    profiles = list_group_profiles()
    return {
        "profiles": [profile.model_dump(by_alias=True) for profile in profiles],
    }


@app.post("/api/simulator/group-profiles/{profile_id}/activate")
async def activate_group_profile(
    profile_id: str,
    request: GroupProfileActivationRequest | None = None,
) -> dict[str, Any]:
    try:
        profile = load_group_profile(profile_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_profile_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None
    activation = request or GroupProfileActivationRequest()
    snapshot = await core.activate_group_profile(profile, reset=activation.reset)
    return {
        "profile": profile.model_dump(by_alias=True),
        "group": snapshot["group"],
        "snapshot": snapshot,
    }


@app.get("/api/models")
async def get_models() -> dict[str, Any]:
    return core.default_engine.get_model_config()


@app.get("/api/evaluation")
async def get_evaluation(presetId: str, groupKey: str | None = None) -> dict[str, Any]:
    try:
        case = load_preset(presetId, "golden")
    except KeyError:
        raise HTTPException(status_code=404, detail="golden_case_not_found") from None
    try:
        snapshot = core.state(groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None
    return evaluate_case(
        case,
        snapshot,
        load_evaluation_contract(str(case.get("id") or "")),
    )


@app.get("/api/evaluation/batch")
async def list_batch_evaluations(limit: int = 20) -> dict[str, Any]:
    return {"jobs": batch_evaluations.list_jobs(limit)}


@app.post("/api/evaluation/batch")
async def start_batch_evaluation(request: BatchEvaluationRequest) -> dict[str, Any]:
    try:
        return await batch_evaluations.start_job(
            model=request.model,
            difficulties=request.difficulties,
            case_ids=request.case_ids,
            repeats=request.repeats,
            force_mock=request.force_mock,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/evaluation/batch/{job_id}")
async def get_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return batch_evaluations.get_job(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="batch_evaluation_not_found") from None


@app.post("/api/evaluation/batch/{job_id}/cancel")
async def cancel_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return batch_evaluations.cancel_job(job_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="batch_evaluation_not_found") from None


@app.get("/api/evaluation/task-graph/suite")
async def get_task_graph_evaluation_suite() -> dict[str, Any]:
    try:
        validation = validate_task_graph_golden_suite()
        manifest = load_task_graph_manifest()
        cases = list_task_graph_cases()
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None
    return {
        **validation,
        "title": manifest.get("title"),
        "language": manifest.get("language"),
        "cases": [
            {
                "id": case.get("id"),
                "title": case.get("title"),
                "difficulty": case.get("difficulty"),
                "dataset_split": case.get("dataset_split"),
                "tags": case.get("tags") or [],
                "planning_strategy": (case.get("expectation") or {}).get(
                    "planning_strategy"
                ),
                "expected_outcome": (case.get("expectation") or {}).get("outcome"),
                "agent_count": len(case.get("group_members") or []),
            }
            for case in cases
        ],
    }


@app.get("/api/evaluation/task-graph/batch")
async def list_task_graph_batch_evaluations(limit: int = 20) -> dict[str, Any]:
    return {"jobs": task_graph_batch_evaluations.list_jobs(limit)}


@app.post("/api/evaluation/task-graph/batch")
async def start_task_graph_batch_evaluation(
    request: TaskGraphBatchEvaluationRequest,
) -> dict[str, Any]:
    try:
        return await task_graph_batch_evaluations.start_job(
            model=request.model,
            difficulties=request.difficulties,
            dataset_splits=request.dataset_splits,
            case_ids=request.case_ids,
            repeats=request.repeats,
            force_mock=request.force_mock,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/evaluation/task-graph/batch/{job_id}")
async def get_task_graph_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return task_graph_batch_evaluations.get_job(job_id)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="task_graph_batch_evaluation_not_found",
        ) from None


@app.post("/api/evaluation/task-graph/batch/{job_id}/cancel")
async def cancel_task_graph_batch_evaluation(job_id: str) -> dict[str, Any]:
    try:
        return task_graph_batch_evaluations.cancel_job(job_id)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="task_graph_batch_evaluation_not_found",
        ) from None


@app.post("/api/evaluation/human-action")
async def apply_golden_human_action(
    request: GoldenHumanActionRequest,
    groupKey: str | None = None,
) -> dict[str, Any]:
    try:
        runtime = core.get_runtime(groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None
    engine = runtime.engine
    try:
        case = load_preset(request.preset_id, "golden")
    except KeyError:
        raise HTTPException(status_code=404, detail="golden_case_not_found") from None

    checkpoint = next(
        (
            item for item in case.get("checkpoints") or []
            if item.get("after_message_id") == request.after_message_id
        ),
        None,
    )
    action = checkpoint.get("human_action") if isinstance(checkpoint, dict) else None
    if not isinstance(action, dict):
        return {
            "applied": False,
            "reason": "checkpoint_has_no_human_action",
            "snapshot": core.state(runtime.group_key),
        }

    track = next(
        (
            item for item in case.get("tracks") or []
            if item.get("track_key") == action.get("track_key")
        ),
        None,
    )
    if not isinstance(track, dict):
        raise HTTPException(status_code=409, detail="golden_track_not_found")

    candidate_id, match_score = resolve_pending_candidate_for_track(track, core.state(runtime.group_key))
    if not candidate_id:
        return {
            "applied": False,
            "action": action.get("type"),
            "track_key": action.get("track_key"),
            "match_score": match_score,
            "reason": "candidate_not_pending_or_match_ambiguous",
            "snapshot": core.state(runtime.group_key),
        }

    actor = str(action.get("actor") or "golden-evaluator")
    reason = str(action.get("reason") or "测评集预设人工动作（自动应用）")
    try:
        if action.get("type") == "confirm_track":
            outcome = await core.review_candidate(
                runtime.group_key,
                candidate_id,
                confirm=True,
                actor=actor,
                reason=reason,
            )
        elif action.get("type") == "reject_track":
            outcome = await core.review_candidate(
                runtime.group_key,
                candidate_id,
                confirm=False,
                actor=actor,
                reason=reason,
            )
        else:
            raise HTTPException(status_code=400, detail="unsupported_golden_human_action")
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    return {
        "applied": True,
        "action": action.get("type"),
        "human_action": action,
        "candidate_id": candidate_id,
        "match_score": round(match_score, 4),
        "outcome": outcome,
        "snapshot": core.state(runtime.group_key),
    }


@app.post("/api/scenario-context")
async def set_scenario_context(
    request: ScenarioContextRequest,
    groupKey: str | None = None,
) -> dict[str, Any]:
    group_members = (
        request.group_members
        if request.group_members is not None
        else DEFAULT_GROUP_MEMBERS
    )
    try:
        runtime = core.get_runtime(groupKey)
        if request.reset:
            await core.reset_group(runtime.group_key)
        await core.update_members(runtime.group_key, group_members)
        if request.preset_id is not None:
            await core.update_simulator_scenario(
                runtime.group_key,
                preset_id=request.preset_id,
                preset_source=request.preset_source,
                title=request.preset_title,
                description=request.preset_description,
                tags=request.preset_tags,
            )
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None
    return {
        "groupMembers": runtime.group_members,
        "presetId": request.preset_id,
        "presetSource": request.preset_source,
        "reset": request.reset,
        "snapshot": core.state(runtime.group_key),
    }


@app.post("/api/models")
async def set_model(request: ModelSelectionRequest) -> dict[str, Any]:
    try:
        return core.set_model(request.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/candidates/{candidate_id}/confirm")
async def confirm_candidate(
    candidate_id: str,
    request: CandidateActionRequest | None = None,
    groupKey: str | None = None,
) -> dict[str, Any]:
    request = request or CandidateActionRequest()
    try:
        runtime = core.get_runtime(groupKey)
        return await core.review_candidate(
            runtime.group_key,
            candidate_id,
            confirm=True,
            actor=request.actor,
            reason=request.reason,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/candidates/{candidate_id}/reject")
async def reject_candidate(
    candidate_id: str,
    request: CandidateActionRequest | None = None,
    groupKey: str | None = None,
) -> dict[str, Any]:
    request = request or CandidateActionRequest()
    try:
        runtime = core.get_runtime(groupKey)
        return await core.review_candidate(
            runtime.group_key,
            candidate_id,
            confirm=False,
            actor=request.actor,
            reason=request.reason,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="candidate_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/agent-tasks/{agent_task_id}/confirm")
async def confirm_agent_task(
    agent_task_id: str,
    request: CandidateActionRequest | None = None,
    groupKey: str | None = None,
) -> dict[str, Any]:
    request = request or CandidateActionRequest()
    try:
        runtime = core.get_runtime(groupKey)
        return await core.confirm_agent_task(
            runtime.group_key,
            agent_task_id,
            actor=request.actor,
            reason=request.reason,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="agent_task_not_found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.get("/api/preset-messages")
async def get_preset_messages(
    presetId: str | None = None,
    source: str = "regular",
) -> dict[str, Any]:
    try:
        preset = load_preset(presetId, source)
    except KeyError:
        detail = "invalid_preset_source" if source not in {"regular", "golden"} else "preset_not_found"
        raise HTTPException(status_code=404, detail=detail) from None

    return {
        "preset": {
            "id": preset.get("id"),
            "title": preset.get("title"),
            "description": preset.get("description"),
            "tags": preset.get("tags") or [],
            "source": preset.get("source") or source,
            "difficulty": preset.get("difficulty"),
        },
        "evaluation": preset.get("evaluation"),
        "group_members": preset.get("group_members") or [],
        "messages": [
            {
                **item,
                "groupId": preset.get("id") or "preset",
            }
            for item in preset.get("messages", [])
        ]
    }


@app.post("/api/messages")
async def post_message(message: ChatMessageIn, groupKey: str | None = None) -> dict[str, Any]:
    if not message.text.strip():
        raise HTTPException(status_code=400, detail="text_required")
    try:
        return await core.ingest_legacy(message, group_key=groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None


@app.post("/api/demo")
async def load_demo(
    request: DemoRequest | None = None,
    groupKey: str | None = None,
) -> dict[str, Any]:
    request = request or DemoRequest()
    try:
        preset = load_preset(request.preset_id, request.preset_source)
    except KeyError:
        raise HTTPException(status_code=404, detail="preset_not_found") from None

    try:
        runtime = core.get_runtime(groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None
    await core.reset_group(runtime.group_key)
    preset_members = preset.get("group_members")
    await core.update_members(
        runtime.group_key,
        preset_members if isinstance(preset_members, list) else DEFAULT_GROUP_MEMBERS,
    )
    results = []
    for item in preset.get("messages", []):
        results.append(
            await core.ingest_legacy(
                ChatMessageIn.model_validate({
                    **item,
                    "groupId": runtime.group_id,
                    "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }),
                group_key=runtime.group_key,
                force_mock=request.force_mock,
            )
        )
    return {
        "preset": {
            "id": preset.get("id"),
            "title": preset.get("title"),
            "source": preset.get("source") or request.preset_source,
        },
        "loaded": len(preset.get("messages", [])),
        "results": results,
        "snapshot": core.state(runtime.group_key),
    }


@app.post("/api/reset")
async def reset(groupKey: str | None = None) -> dict[str, Any]:
    try:
        return await core.reset_group(groupKey)
    except KeyError:
        raise HTTPException(status_code=404, detail="group_not_found") from None


@app.get("/{file_name:path}")
async def web_file(file_name: str) -> FileResponse:
    if file_name.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    target = (WEB_ROOT / file_name).resolve()
    if not target.is_file() or WEB_ROOT.resolve() not in target.parents:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)
