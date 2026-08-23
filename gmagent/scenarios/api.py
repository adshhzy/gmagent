from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query, Request, status

from gmagent.storage import create_integration_store

from .contracts import (
    AmendScenarioRunRequest,
    ApprovalDecisionRequest,
    CancelScenarioRunRequest,
    CreateScenarioScheduleRequest,
    DeployScenarioDefinitionRequest,
    ExtendScenarioDeadlineRequest,
    InstallScenarioDefinitionRequest,
    ParticipantResultRequest,
    PublishResultRequest,
    RollbackScenarioDefinitionRequest,
    ScenarioExecutionEventRequest,
    ScenarioDefinitionValidationRequest,
    ScenarioScheduleControlRequest,
    ScenarioSchedulerTickRequest,
    StartScenarioRunRequest,
    SweepScenarioRunRequest,
    SynthesisResultRequest,
)
from .errors import (
    ScenarioAuthorizationError,
    ScenarioBindingError,
    ScenarioConflictError,
    ScenarioNotFoundError,
    ScenarioStateError,
)
from .execution import ScenarioExecutionBridge
from .service import ScenarioService
from .scheduler import ScenarioScheduler, ScenarioSchedulerRunner
from .store import ScenarioStore


def create_scenario_app(
    *,
    service: ScenarioService | None = None,
    sqlite_path: str | Path | None = None,
    scheduler_enabled: bool | None = None,
    scheduler_interval_seconds: float | None = None,
) -> FastAPI:
    root = Path(__file__).resolve().parents[2]
    owns_service = service is None
    integration_store = create_integration_store() if owns_service else None
    resolved_service = service or ScenarioService(
        store=ScenarioStore(
            sqlite_path
            or os.getenv("GM_SCENARIO_DB_PATH")
            or root / "data" / "gmagent-scenarios.db",
        ),
        execution_bridge=ScenarioExecutionBridge(integration_store),
    )

    def resolve_current_group_members(
        _tenant_id: str,
        group_key: str,
    ) -> list[dict[str, Any]] | None:
        if integration_store is None:
            return None
        group = integration_store.load_group(group_key)
        if not isinstance(group, dict):
            return None
        members = group.get("group_members")
        return members if isinstance(members, list) else None

    scheduler = ScenarioScheduler(
        service=resolved_service,
        member_resolver=(resolve_current_group_members if integration_store else None),
        occurrence_lease_seconds=int(
            os.getenv("GM_SCENARIO_SCHEDULE_LEASE_SECONDS", "60")
        ),
    )
    resolved_scheduler_enabled = (
        scheduler_enabled
        if scheduler_enabled is not None
        else _env_bool("GM_SCENARIO_SCHEDULER_ENABLED", default=owns_service)
    )
    runner = ScenarioSchedulerRunner(
        scheduler,
        enabled=resolved_scheduler_enabled,
        interval_seconds=(
            scheduler_interval_seconds
            if scheduler_interval_seconds is not None
            else float(os.getenv("GM_SCENARIO_SCHEDULER_INTERVAL_SECONDS", "5"))
        ),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await runner.start()
        try:
            yield
        finally:
            await runner.stop()
            if owns_service:
                resolved_service.store.close()
                if integration_store is not None:
                    integration_store.close()

    app = FastAPI(
        title="GM Agent Scenario SOP Service",
        version="1.0.0",
        description=(
            "SOP orchestration with deterministic MAOS execution projection. "
            "It intentionally does not register with or import the "
            "intent-recognition pipeline."
        ),
        lifespan=lifespan,
    )
    app.state.scenario_service = resolved_service
    app.state.scenario_scheduler = scheduler
    app.state.scenario_scheduler_runner = runner

    @app.middleware("http")
    async def require_private_api_token(
        request: Request,
        call_next: Any,
    ) -> Any:
        expected = os.getenv("GM_SCENARIO_API_BEARER_TOKEN", "").strip()
        if expected and request.url.path.startswith("/api/v1/"):
            authorization = request.headers.get("Authorization", "")
            provided = (
                authorization[7:].strip()
                if authorization[:7].lower() == "bearer "
                else ""
            )
            if not provided or not hmac.compare_digest(provided, expected):
                return _error_response(401, "scenario_api_unauthorized", "unauthorized")
        return await call_next(request)

    @app.exception_handler(ScenarioNotFoundError)
    async def not_found_handler(_request: Any, exc: ScenarioNotFoundError) -> Any:
        return _error_response(404, "scenario_not_found", str(exc))

    @app.exception_handler(ScenarioAuthorizationError)
    async def authorization_handler(
        _request: Any,
        exc: ScenarioAuthorizationError,
    ) -> Any:
        return _error_response(403, "scenario_not_authorized", str(exc))

    @app.exception_handler(ScenarioBindingError)
    async def binding_handler(_request: Any, exc: ScenarioBindingError) -> Any:
        return _error_response(
            422,
            "scenario_binding_failed",
            str(exc),
            issues=exc.issues,
        )

    @app.exception_handler(ScenarioConflictError)
    async def conflict_handler(_request: Any, exc: ScenarioConflictError) -> Any:
        return _error_response(409, "scenario_conflict", str(exc))

    @app.exception_handler(ScenarioStateError)
    async def state_handler(_request: Any, exc: ScenarioStateError) -> Any:
        return _error_response(409, "scenario_state_conflict", str(exc))

    @app.get("/")
    async def root_endpoint() -> dict[str, Any]:
        return {
            "service": "gm-scenario-sop-service",
            "health": "/health",
            "definitions": "/api/v1/scenario-definitions",
            "runs": "/api/v1/scenario-runs",
            "executionDispatch": "/api/v1/scenario-runs/{run_id}/dispatch",
            "outbox": "/api/v1/scenario-outbox",
            "docs": "/docs",
        }

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "gm-scenario-sop-service",
            "phase": "scenario-execution-closed-loop-v2",
            "intentIntegration": False,
            "executionIntegration": resolved_service.execution_bridge is not None,
            "scheduler": runner.health(),
            "metrics": dict(resolved_service.metrics),
        }

    @app.get("/api/v1/scenario-definitions")
    async def list_definitions(
        include_disabled: bool = Query(default=False, alias="includeDisabled"),
    ) -> dict[str, Any]:
        return {
            "items": [
                {
                    **item.definition,
                    "sha256": item.sha256,
                    "deploymentStatus": item.deployment_status,
                    "installedBy": item.installed_by,
                    "installedAt": item.installed_at.isoformat(),
                }
                for item in resolved_service.definition_manager.list_records()
                if include_disabled
                or item.definition.get("status") == "active"
            ]
        }

    @app.post("/api/v1/scenario-definitions/validate")
    async def validate_definition(
        request: ScenarioDefinitionValidationRequest,
    ) -> dict[str, Any]:
        return resolved_service.definition_manager.validate_definition(
            request.definition,
        )

    @app.post(
        "/api/v1/scenario-definitions/install",
        status_code=status.HTTP_201_CREATED,
    )
    async def install_definition(
        request: InstallScenarioDefinitionRequest,
    ) -> dict[str, Any]:
        return resolved_service.definition_manager.install(request).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.post("/api/v1/scenario-deployments")
    async def deploy_definition(
        request: DeployScenarioDefinitionRequest,
    ) -> dict[str, Any]:
        return resolved_service.definition_manager.deploy(request).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.post("/api/v1/scenario-deployments/rollback")
    async def rollback_definition(
        request: RollbackScenarioDefinitionRequest,
    ) -> dict[str, Any]:
        return resolved_service.definition_manager.rollback(request).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.get("/api/v1/scenario-bindings")
    async def list_bindings(
        tenant_id: str | None = Query(default=None, alias="tenantId"),
    ) -> dict[str, Any]:
        return {
            "items": [
                item.model_dump(mode="json", by_alias=True)
                for item in resolved_service.definition_manager.list_bindings(
                    tenant_id=tenant_id,
                )
            ]
        }

    @app.post(
        "/api/v1/scenario-runs",
        status_code=status.HTTP_201_CREATED,
    )
    async def start_run(request: StartScenarioRunRequest) -> dict[str, Any]:
        result = resolved_service.start(request)
        return result.model_dump(mode="json", by_alias=True)

    @app.get("/api/v1/scenario-runs")
    async def list_runs(
        group_key: str | None = Query(default=None, alias="groupKey"),
        run_status: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": [
                item.model_dump(mode="json", by_alias=True)
                for item in resolved_service.store.list_runs(
                    group_key=group_key,
                    status=run_status,
                    limit=limit,
                )
            ]
        }

    @app.get("/api/v1/scenario-runs/{run_id}")
    async def get_run(run_id: str) -> dict[str, Any]:
        return resolved_service.store.require_run(run_id).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.get("/api/v1/scenario-runs/{run_id}/execution-events")
    async def list_execution_events(
        run_id: str,
        limit: int = Query(default=500, ge=1, le=2_000),
    ) -> dict[str, Any]:
        resolved_service.store.require_run(run_id)
        return {
            "items": resolved_service.store.list_execution_events(
                run_id,
                limit=limit,
            ),
        }

    @app.post("/api/v1/scenario-runs/{run_id}/execution-events")
    async def record_execution_event(
        run_id: str,
        request: ScenarioExecutionEventRequest,
    ) -> dict[str, Any]:
        run, duplicate = resolved_service.record_execution_event(run_id, request)
        return {
            "duplicate": duplicate,
            "run": run.model_dump(mode="json", by_alias=True),
        }

    @app.post("/api/v1/scenario-runs/{run_id}/dispatch")
    async def dispatch_run(run_id: str) -> dict[str, Any]:
        outbox_id, execution_plan = resolved_service.dispatch_execution(run_id)
        return {
            "scenarioRunId": run_id,
            "executionDispatchOutboxId": outbox_id,
            "executionPlan": execution_plan.model_dump(mode="json", by_alias=True),
        }

    @app.post("/api/v1/scenario-runs/{run_id}/participant-results")
    async def participant_result(
        run_id: str,
        request: ParticipantResultRequest,
    ) -> dict[str, Any]:
        return resolved_service.record_participant_result(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/sweep")
    async def sweep_run(
        run_id: str,
        request: SweepScenarioRunRequest,
    ) -> dict[str, Any]:
        return resolved_service.sweep(
            run_id,
            now=request.now,
            force=request.force,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/synthesis-result")
    async def synthesis_result(
        run_id: str,
        request: SynthesisResultRequest,
    ) -> dict[str, Any]:
        return resolved_service.record_synthesis_result(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/approval-decision")
    async def approval_decision(
        run_id: str,
        request: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        return resolved_service.record_approval_decision(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/amend")
    async def amend_run(
        run_id: str,
        request: AmendScenarioRunRequest,
    ) -> dict[str, Any]:
        return resolved_service.amend(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/publish-result")
    async def publish_result(
        run_id: str,
        request: PublishResultRequest,
    ) -> dict[str, Any]:
        return resolved_service.record_publish_result(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/extend-deadline")
    async def extend_deadline(
        run_id: str,
        request: ExtendScenarioDeadlineRequest,
    ) -> dict[str, Any]:
        return resolved_service.extend_deadline(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/scenario-runs/{run_id}/cancel")
    async def cancel_run(
        run_id: str,
        request: CancelScenarioRunRequest,
    ) -> dict[str, Any]:
        return resolved_service.cancel(
            run_id,
            request,
        ).model_dump(mode="json", by_alias=True)

    @app.get("/api/v1/scenario-outbox")
    async def list_outbox(
        run_id: str | None = Query(default=None, alias="runId"),
        command_status: str | None = Query(default=None, alias="status"),
        event_type: str | None = Query(default=None, alias="eventType"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": [
                item.model_dump(mode="json", by_alias=True)
                for item in resolved_service.store.list_commands(
                    run_id=run_id,
                    status=command_status,
                    event_type=event_type,
                    limit=limit,
                )
            ]
        }

    @app.post("/api/v1/scenario-outbox/{command_id}/ack")
    async def acknowledge_outbox(command_id: str) -> dict[str, Any]:
        return resolved_service.store.acknowledge_command(command_id).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.post(
        "/api/v1/scenario-schedules",
        status_code=status.HTTP_201_CREATED,
    )
    async def create_schedule(
        request: CreateScenarioScheduleRequest,
    ) -> dict[str, Any]:
        return scheduler.create(request).model_dump(mode="json", by_alias=True)

    @app.get("/api/v1/scenario-schedules")
    async def list_schedules(
        tenant_id: str | None = Query(default=None, alias="tenantId"),
        group_key: str | None = Query(default=None, alias="groupKey"),
        schedule_status: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": [
                item.model_dump(mode="json", by_alias=True)
                for item in resolved_service.store.list_schedules(
                    tenant_id=tenant_id,
                    group_key=group_key,
                    status=schedule_status,
                    limit=limit,
                )
            ]
        }

    @app.get("/api/v1/scenario-schedules/{schedule_id}")
    async def get_schedule(schedule_id: str) -> dict[str, Any]:
        return resolved_service.store.require_schedule(schedule_id).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.post("/api/v1/scenario-schedules/{schedule_id}/control")
    async def control_schedule(
        schedule_id: str,
        request: ScenarioScheduleControlRequest,
    ) -> dict[str, Any]:
        return scheduler.control(schedule_id, request).model_dump(
            mode="json",
            by_alias=True,
        )

    @app.post("/api/v1/scenario-scheduler/tick")
    async def tick_scheduler(
        request: ScenarioSchedulerTickRequest,
    ) -> dict[str, object]:
        return scheduler.tick(now=request.now, limit=request.limit)

    return app


def _error_response(
    status_code: int,
    code: str,
    message: str,
    **extra: Any,
) -> Any:
    from fastapi.responses import JSONResponse

    return JSONResponse(
        status_code=status_code,
        content={
            "detail": {
                "code": code,
                "message": message,
                **extra,
            }
        },
    )


__all__ = ["create_scenario_app"]


def _env_bool(name: str, *, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
