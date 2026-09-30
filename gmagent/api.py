from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from .async_processing import AsyncIMProcessingService
from .core_service import GMAgentCoreService, OutOfOrderEventError
from .group_formation.schema import GroupRecommendationRequest
from .group_formation.schema import (
    GroupFormationFeedbackRequest,
    GroupFormationMutationRequest,
    GroupFormationSelectionRequest,
    GroupFormationSessionCreateRequest,
    GroupProvisioningApprovalRequest,
    GroupProvisioningExecutionRequest,
    GroupProvisioningMutationRequest,
    GroupProvisioningPlanCreateRequest,
)
from .group_formation.provisioning import (
    ProvisioningApprovalRequiredError,
    ProvisioningAuthorizationError,
    ProvisioningStateError,
)
from .group_formation.service import (
    FormationAuthorizationError,
    FormationFeedbackAmbiguousError,
    FormationSelectionError,
    FormationStateError,
)
from .integration_schema import (
    AgentTaskPlanEvent,
    CandidateReviewRequest,
    ContextBundle,
    GoalExecutionEvent,
    GroupCreateRequest,
    GroupMembersUpdate,
    IMMessageEvent,
    OutboxAckRequest,
    OutboxClaimRequest,
    OutboxFailRequest,
    OutboxLeaseRenewRequest,
    OutboxReplayRequest,
    TaskDecompositionRequest,
    TaskExecutionEvent,
)
from .integration_store import (
    FormationRevisionConflictError,
    OutboxLeaseConflictError,
    ProvisioningRevisionConflictError,
)
from .orchestration_contract import (
    OrchestrationIntentEvaluationRequest,
    OrchestrationTaskDecompositionRequest,
)
from .orchestration_decomposition_service import OrchestrationDecompositionService
from .orchestration_evaluation_service import OrchestrationEvaluationService
from .runtime_policy import (
    ProductionMockDisabledError,
    ProductionModelCredentialError,
    public_runtime_policy,
)
from .structured_llm import StructuredSkillConfigurationError
from .task_decomposer import TaskPlanningBlocked
from .task_decomposition_service import TaskDecompositionService
from .visualization import GroupStateGraphService
from .visualization.runtime_info import build_visualization_runtime_info
from .visualization.snapshot_reader import read_committed_graph_snapshot


def _require_orchestration_token(request: Request) -> None:
    """Require a Bearer token for the orchestration endpoints.

    Token is injected via GM_AGENT_ORCHESTRATION_TOKEN. When unset (legacy
    deployment), the check is disabled for backward compatibility. When set,
    a missing/mismatched token is rejected with a constant-time compare.
    """
    expected = os.getenv("GM_AGENT_ORCHESTRATION_TOKEN", "")
    if not expected:
        environment = os.getenv("GM_AGENT_ENVIRONMENT", "development").strip().lower()
        if environment == "production":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="GM_AGENT_ORCHESTRATION_TOKEN is required in production",
            )
        return
    provided = request.headers.get("Authorization", "")
    token = provided[7:] if provided.startswith("Bearer ") else ""
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def _run_formation_mutation(action: Any) -> dict[str, Any]:
    try:
        return action().model_dump(by_alias=True)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="group_formation_session_not_found",
        ) from None
    except FormationAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="group_formation_requester_mismatch",
        ) from None
    except FormationRevisionConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "group_formation_revision_conflict",
                "expectedRevision": exc.expected,
                "actualRevision": exc.actual,
            },
        ) from None
    except FormationFeedbackAmbiguousError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "group_formation_feedback_ambiguous",
                "references": exc.references,
            },
        ) from None
    except (FormationSelectionError, FormationStateError) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from None


async def _run_formation_mutation_async(action: Any) -> dict[str, Any]:
    try:
        result = await action()
        if result is None:
            raise KeyError("group_formation_not_created")
        return result.model_dump(by_alias=True)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="group_formation_session_not_found",
        ) from None
    except FormationAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="group_formation_requester_mismatch",
        ) from None
    except FormationRevisionConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "group_formation_revision_conflict",
                "expectedRevision": exc.expected,
                "actualRevision": exc.actual,
            },
        ) from None
    except FormationFeedbackAmbiguousError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "group_formation_feedback_ambiguous",
                "references": exc.references,
            },
        ) from None
    except (FormationSelectionError, FormationStateError) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from None


def _run_provisioning_mutation(action: Any) -> dict[str, Any]:
    try:
        return action().model_dump(by_alias=True)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="group_provisioning_plan_not_found",
        ) from None
    except (FormationAuthorizationError, ProvisioningAuthorizationError):
        raise HTTPException(
            status_code=403,
            detail="group_provisioning_actor_not_allowed",
        ) from None
    except ProvisioningApprovalRequiredError as exc:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "group_provisioning_approval_required",
                "requiredPermission": exc.permission,
            },
        ) from None
    except ProvisioningRevisionConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "group_provisioning_revision_conflict",
                "expectedRevision": exc.expected,
                "actualRevision": exc.actual,
            },
        ) from None
    except ProvisioningStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


def create_integration_router(
    core: GMAgentCoreService,
    *,
    processing_service: AsyncIMProcessingService | None = None,
    orchestration_evaluation: OrchestrationEvaluationService | None = None,
    orchestration_decomposition: OrchestrationDecompositionService | None = None,
) -> APIRouter:
    root_router = APIRouter()
    router = APIRouter(prefix="/api/v1")
    decomposition_service = TaskDecompositionService()
    state_graph_service = GroupStateGraphService()
    visualization_info = build_visualization_runtime_info(
        core.store, Path(__file__).resolve().parent.parent / "web",
    )

    @router.get("/visualization/info")
    async def visualization_runtime_info(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return visualization_info

    @router.get("/service/info")
    async def service_info() -> dict[str, Any]:
        return {
            "service": "gm-agent-core",
            "apiVersion": "v1",
            "schemaVersion": "1.0",
            "capabilities": [
                "multi-group-isolation",
                "im-event-idempotency",
                "external-context",
                "collaboration-outbox",
                "leased-outbox-relay",
                "outbox-dead-letter-replay",
                "memory-observation-outbox",
                "task-command-outbox",
                "task-execution-receipts",
                "agent-task-plan-events",
                "durable-task-execution-dispatcher",
                "deterministic-group-state-graph",
                "agent-task-decomposition",
                "maos-task-graph-output",
                "durable-async-im-processing",
                "same-group-intent-micro-batching",
                "message-act-goal-orchestration",
                "single-agent-goal-invocation",
                "state-aware-intent-routing",
                "selective-batch-stage-routing",
                "deterministic-simple-query-fast-path",
                "goal-attempt-diagnostics",
                "read-only-goal-inquiries",
                "explainable-agent-matching",
                "goal-input-preflight",
                "revision-aware-goal-execution",
                "outbox-command-supersession",
                "goal-execution-amendment",
                "stale-goal-receipt-protection",
                "batch-final-action-arbitration",
                "strict-serial-validation-fallback",
                "message-edit-and-recall",
                "postgresql-cloud-storage",
                "read-only-agent-team-recommendation",
                "revisioned-agent-team-formation-sessions",
                "natural-language-formation-feedback",
                "formation-selection-cancel-restore",
                "approved-agent-group-provisioning",
                "idempotent-provisioning-compensation",
                "special-scenario-module-gateway",
                "pre-intent-special-scenario-routing",
            ],
            "asyncProcessing": processing_service is not None,
            "localWorkerCount": (
                processing_service.worker_count
                if processing_service is not None
                else 0
            ),
            "debounceMs": (
                processing_service.debounce_ms
                if processing_service is not None
                else None
            ),
            "intentBatching": {
                "enabled": bool(
                    processing_service
                    and processing_service.batching_enabled
                ),
                "maxMessages": (
                    processing_service.batch_max_messages
                    if processing_service is not None
                    else 1
                ),
                "quietWindowMs": (
                    processing_service.batch_quiet_window_ms
                    if processing_service is not None
                    else 0
                ),
                "maxWaitMs": (
                    processing_service.batch_max_wait_ms
                    if processing_service is not None
                    else 0
                ),
                "fallbackMode": "strict_serial",
            },
            "outboxDelivery": {
                "claimLeaseEnabled": True,
                "defaultLeaseSeconds": int(
                    os.getenv("GM_OUTBOX_LEASE_SECONDS", "30")
                ),
                "maxAttempts": int(
                    os.getenv("GM_OUTBOX_MAX_ATTEMPTS", "5")
                ),
                "retryBaseSeconds": float(
                    os.getenv("GM_OUTBOX_RETRY_BASE_SECONDS", "1")
                ),
                "deadLetterReplayEnabled": True,
            },
            "runtimePolicy": public_runtime_policy(),
            "defaultGroupKey": core.default_group_key,
        }

    @router.post("/groups")
    async def create_group(request: GroupCreateRequest) -> dict[str, Any]:
        runtime = core.ensure_group(
            tenant_id=request.tenant_id,
            platform=request.platform,
            group_id=request.group_id,
            display_name=request.display_name,
            group_members=[item.model_dump(by_alias=True) for item in request.members],
            metadata=request.metadata,
        )
        return {"group": core.state(runtime.group_key)["group"]}

    @router.get("/groups")
    async def list_groups() -> dict[str, Any]:
        return {
            "defaultGroupKey": core.default_group_key,
            "groups": core.list_groups(),
        }

    @router.get("/special-scenarios/modules")
    async def list_special_scenario_modules() -> dict[str, Any]:
        return {
            "schemaVersion": "1.0",
            "modules": core.list_special_scenario_modules(),
        }

    @router.get("/special-scenarios/gateway")
    async def get_special_scenario_gateway() -> dict[str, Any]:
        return core.special_scenario_gateway_info()

    @router.get("/special-scenarios/instances/{instance_id}")
    async def get_special_scenario_instance(
        instance_id: str,
        scenario_type: str = Query(alias="scenarioType"),
    ) -> dict[str, Any]:
        try:
            projection = core.special_scenario_instance(
                scenario_type,
                instance_id,
            )
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="special_scenario_module_not_found",
            ) from None
        if projection is None:
            raise HTTPException(
                status_code=404,
                detail="special_scenario_instance_not_found",
            )
        return projection

    @router.post("/group-formations/recommendations")
    async def recommend_group_agents(
        request: GroupRecommendationRequest,
    ) -> dict[str, Any]:
        """Return a one-shot recommendation without creating a session."""
        result = await core.group_formation_service.recommend_async(request)
        return result.model_dump(
            by_alias=True
        )

    @router.post("/group-formations", status_code=status.HTTP_201_CREATED)
    async def create_group_formation_session(
        request: GroupFormationSessionCreateRequest,
    ) -> dict[str, Any]:
        return await _run_formation_mutation_async(
            lambda: core.group_formation_service.create_session_async(request)
        )

    @router.get("/group-formations/{session_id}")
    async def get_group_formation_session(
        session_id: str,
        include_history: bool = Query(default=False, alias="includeHistory"),
    ) -> dict[str, Any]:
        try:
            result = core.group_formation_service.get_session(
                session_id,
                include_history=include_history,
            )
            return result.model_dump(by_alias=True)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="group_formation_session_not_found",
            ) from None

    @router.post("/group-formations/{session_id}/feedback")
    async def apply_group_formation_feedback(
        session_id: str,
        request: GroupFormationFeedbackRequest,
    ) -> dict[str, Any]:
        return await _run_formation_mutation_async(
            lambda: core.group_formation_service.apply_feedback_async(
                session_id,
                request,
            )
        )

    @router.post("/group-formations/{session_id}/selection")
    async def select_group_formation_recommendation(
        session_id: str,
        request: GroupFormationSelectionRequest,
    ) -> dict[str, Any]:
        return _run_formation_mutation(
            lambda: core.group_formation_service.select_recommendation(
                session_id,
                request,
            )
        )

    @router.post("/group-formations/{session_id}/cancel")
    async def cancel_group_formation_session(
        session_id: str,
        request: GroupFormationMutationRequest,
    ) -> dict[str, Any]:
        return _run_formation_mutation(
            lambda: core.group_formation_service.cancel_session(
                session_id,
                request,
            )
        )

    @router.post("/group-formations/{session_id}/restore")
    async def restore_group_formation_session(
        session_id: str,
        request: GroupFormationMutationRequest,
    ) -> dict[str, Any]:
        return _run_formation_mutation(
            lambda: core.group_formation_service.restore_session(
                session_id,
                request,
            )
        )

    @router.post(
        "/group-formations/{session_id}/provisioning-plans",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def create_group_provisioning_plan(
        session_id: str,
        request: GroupProvisioningPlanCreateRequest,
    ) -> dict[str, Any]:
        return _run_provisioning_mutation(
            lambda: core.group_provisioning_service.create_plan(
                session_id,
                request,
            )
        )

    @router.get("/group-formations/{session_id}/provisioning-plan")
    async def get_session_group_provisioning_plan(
        session_id: str,
    ) -> dict[str, Any]:
        plan = core.group_provisioning_service.get_plan_for_session(session_id)
        if plan is None:
            raise HTTPException(
                status_code=404,
                detail="group_provisioning_plan_not_found",
            )
        return plan.model_dump(by_alias=True)

    @router.get("/group-provisioning-plans/{plan_id}")
    async def get_group_provisioning_plan(
        plan_id: str,
        include_history: bool = Query(default=False, alias="includeHistory"),
    ) -> dict[str, Any]:
        try:
            result = core.group_provisioning_service.get_plan(
                plan_id,
                include_history=include_history,
            )
            return result.model_dump(by_alias=True)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="group_provisioning_plan_not_found",
            ) from None

    @router.post(
        "/group-provisioning-plans/{plan_id}/approve",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def approve_group_provisioning_plan(
        plan_id: str,
        request: GroupProvisioningApprovalRequest,
    ) -> dict[str, Any]:
        return _run_provisioning_mutation(
            lambda: core.group_provisioning_service.approve_plan(
                plan_id,
                request,
            )
        )

    @router.post(
        "/group-provisioning-plans/{plan_id}/execute",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def execute_group_provisioning_plan(
        plan_id: str,
        request: GroupProvisioningExecutionRequest,
    ) -> dict[str, Any]:
        return _run_provisioning_mutation(
            lambda: core.group_provisioning_service.execute_plan(
                plan_id,
                request,
            )
        )

    @router.post(
        "/group-provisioning-plans/{plan_id}/cancel",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def cancel_group_provisioning_plan(
        plan_id: str,
        request: GroupProvisioningMutationRequest,
    ) -> dict[str, Any]:
        return _run_provisioning_mutation(
            lambda: core.group_provisioning_service.cancel_plan(
                plan_id,
                request,
            )
        )

    @router.get("/agent-directory")
    async def list_agent_directory(
        tenant_id: str = Query(default="default", alias="tenantId"),
        platform: str = "generic",
        requester_id: str = Query(default="anonymous", alias="requesterId"),
        requester_permissions: list[str] | None = Query(
            default=None,
            alias="requesterPermission",
        ),
    ) -> dict[str, Any]:
        return core.group_formation_service.directory_summary(
            tenant_id=tenant_id,
            platform=platform,
            requester_id=requester_id,
            requester_permissions=requester_permissions or [],
        )

    @router.get("/groups/{group_key}/state")
    async def group_state(group_key: str) -> dict[str, Any]:
        try:
            await core.refresh_runtime_if_shared(group_key)
            return await core.state_consistent(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.get("/groups/{group_key}/state-graph", response_model=None)
    async def group_state_graph(
        group_key: str,
        request: Request,
        response: Response,
        scope: str = Query(default="active", pattern="^(active|all|attention)$"),
        include_evidence: bool = Query(default=False, alias="includeEvidence"),
        max_nodes: int = Query(default=150, ge=20, le=500, alias="maxNodes"),
        representation: str = Query(default="records", pattern="^(records|workstreams)$"),
        expected_source_id: str | None = Query(default=None, alias="expectedSourceId"),
        history_mode: str = Query(default="full", alias="historyMode", pattern="^(full|deferred)$"),
    ) -> Any:
        if expected_source_id and expected_source_id != visualization_info["sourceId"]:
            raise HTTPException(status_code=409, detail="visualization_source_changed")
        try:
            if representation == "workstreams":
                snapshot = read_committed_graph_snapshot(core.store, group_key)
            else:
                await core.refresh_runtime_if_shared(group_key)
                snapshot = await core.state_consistent(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        # ETags identify the selected representation, not only its source
        # snapshot.  A token from ``scope=active`` must not validate ``all``,
        # and a cached graph from an older projector must not validate a newer
        # representation of the same unchanged group state.
        state_token = state_graph_service.state_token(snapshot)
        projection_version = state_graph_service.projection_version(representation)
        schema_version = "1.4" if representation == "workstreams" else "1.3"
        etag = (
            f'"graph-{schema_version}.{projection_version}.{visualization_info["buildId"]}.'
            f'{visualization_info["sourceId"]}.{state_token}.{scope}.'
            f'{int(include_evidence)}.{max_nodes}.{history_mode}"'
        )
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
        }
        if request.headers.get("If-None-Match") == etag:
            return Response(status_code=304, headers=headers)
        graph = state_graph_service.project(
            snapshot,
            scope=scope,
            include_evidence=include_evidence,
            max_nodes=max_nodes,
            representation=representation,
            state_token=state_token,
            history_mode=history_mode,
        )
        for key, value in headers.items():
            response.headers[key] = value
        payload = graph.model_dump(by_alias=True)
        payload["runtime"] = visualization_info
        return payload

    @router.get("/groups/{group_key}/business-history")
    def business_history(
        group_key: str, response: Response,
        workstream_id: str = Query(alias="workstreamId"),
        expected_source_id: str = Query(alias="expectedSourceId"),
        expected_state_token: str = Query(alias="expectedStateToken"),
        cursor: str | None = Query(default=None, max_length=4096),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict:
        from .visualization.history_api import history_page
        response.headers["Cache-Control"] = "no-store"
        return history_page(core.store, state_graph_service, visualization_info, group_key, workstream_id,
                            expected_source_id=expected_source_id, expected_state_token=expected_state_token,
                            cursor=cursor, limit=limit)

    @router.get("/groups/{group_key}/processing-overview")
    async def group_processing_overview(group_key: str) -> dict[str, Any]:
        try:
            core.get_runtime(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        return core.store.processing_overview(group_key)

    @router.post("/groups/{group_key}/reset")
    async def reset_group(group_key: str) -> dict[str, Any]:
        try:
            return await core.reset_group(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.delete("/groups/{group_key}")
    async def delete_group(group_key: str) -> dict[str, Any]:
        try:
            return await core.delete_group(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.put("/groups/{group_key}/context")
    async def update_context(group_key: str, request: ContextBundle) -> dict[str, Any]:
        try:
            return await core.update_context(group_key, request)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.put("/groups/{group_key}/members")
    async def update_members(group_key: str, request: GroupMembersUpdate) -> dict[str, Any]:
        try:
            return await core.update_members(
                group_key,
                [item.model_dump(by_alias=True) for item in request.members],
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.post("/groups/{group_key}/candidates/{candidate_id}/confirm")
    async def confirm_candidate(
        group_key: str,
        candidate_id: str,
        request: CandidateReviewRequest,
    ) -> dict[str, Any]:
        try:
            return await core.review_candidate(
                group_key,
                candidate_id,
                confirm=True,
                actor=request.actor,
                reason=request.reason,
            )
        except KeyError as exc:
            detail = "group_not_found" if str(exc).strip("'") == group_key else "candidate_not_found"
            raise HTTPException(status_code=404, detail=detail) from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/groups/{group_key}/candidates/{candidate_id}/reject")
    async def reject_candidate(
        group_key: str,
        candidate_id: str,
        request: CandidateReviewRequest,
    ) -> dict[str, Any]:
        try:
            return await core.review_candidate(
                group_key,
                candidate_id,
                confirm=False,
                actor=request.actor,
                reason=request.reason,
            )
        except KeyError as exc:
            detail = "group_not_found" if str(exc).strip("'") == group_key else "candidate_not_found"
            raise HTTPException(status_code=404, detail=detail) from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/groups/{group_key}/agent-tasks/{agent_task_id}/confirm")
    async def confirm_agent_task(
        group_key: str,
        agent_task_id: str,
        request: CandidateReviewRequest,
    ) -> dict[str, Any]:
        try:
            return await core.confirm_agent_task(
                group_key,
                agent_task_id,
                actor=request.actor,
                reason=request.reason,
            )
        except KeyError as exc:
            detail = (
                "group_not_found"
                if str(exc).strip("'") == group_key
                else "agent_task_not_found"
            )
            raise HTTPException(status_code=404, detail=detail) from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/im/events", status_code=status.HTTP_202_ACCEPTED)
    async def ingest_im_event(
        request: IMMessageEvent,
        response: Response,
        wait: bool = Query(
            default=False,
            description="Compatibility mode: process in the request and return 200.",
        ),
    ) -> dict[str, Any]:
        try:
            if processing_service is not None and not wait:
                receipt = await processing_service.submit(request)
                response.headers["Location"] = (
                    f"/api/v1/im/events/{receipt['receiptId']}"
                )
                if receipt["status"] in {"queued", "processing"}:
                    response.headers["Retry-After"] = "1"
                return receipt
            response.status_code = status.HTTP_200_OK
            if request.event_type == "message.recalled":
                return await core.apply_message_recall(request)
            if request.event_type == "message.edited":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "message_edit_requires_async_processing",
                        "message": "Submit without wait=true so versions are guarded by the durable queue.",
                    },
                )
            return await core.ingest_im_event(request)
        except OutOfOrderEventError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "out_of_order_event",
                    "expectedSequence": exc.expected,
                    "actualSequence": exc.actual,
                },
            ) from None
        except ProductionMockDisabledError as exc:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "production_mock_disabled",
                    "message": str(exc),
                },
            ) from None
        except ProductionModelCredentialError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "model_provider_not_configured",
                    "message": str(exc),
                },
            ) from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.get("/im/events/{receipt_id}")
    async def get_im_event_receipt(receipt_id: str) -> dict[str, Any]:
        if processing_service is None:
            raise HTTPException(
                status_code=503,
                detail="async_processing_not_configured",
            )
        try:
            return await processing_service.get_receipt(receipt_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="processing_receipt_not_found",
            ) from None

    @router.get("/outbox")
    async def list_outbox(
        channel: str | None = None,
        status: str | None = "pending",
        group_key: str | None = Query(default=None, alias="groupKey"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": core.store.list_outbox(
                channel=channel,
                status=status or None,
                group_key=group_key,
                limit=limit,
            )
        }

    @router.post("/outbox/claims")
    async def claim_outbox(request: OutboxClaimRequest) -> dict[str, Any]:
        return {
            "items": core.store.claim_outbox(
                channel=request.channel,
                consumer=request.consumer,
                lease_seconds=request.lease_seconds,
                limit=request.limit,
                group_key=request.group_key,
                max_attempts=int(os.getenv("GM_OUTBOX_MAX_ATTEMPTS", "5")),
                event_types=request.event_types,
            )
        }

    @router.post("/outbox/{item_id}/lease/renew")
    async def renew_outbox_lease(
        item_id: str,
        request: OutboxLeaseRenewRequest,
    ) -> dict[str, Any]:
        try:
            return core.store.renew_outbox_lease(
                item_id,
                consumer=request.consumer,
                lease_seconds=request.lease_seconds,
            )
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="outbox_item_not_found",
            ) from None
        except OutboxLeaseConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/outbox/{item_id}/ack")
    async def acknowledge_outbox(item_id: str, request: OutboxAckRequest) -> dict[str, Any]:
        try:
            return core.store.acknowledge(item_id, request.consumer, request.delivery_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="outbox_item_not_found") from None
        except OutboxLeaseConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/outbox/{item_id}/fail")
    async def fail_outbox(item_id: str, request: OutboxFailRequest) -> dict[str, Any]:
        try:
            return core.store.fail(
                item_id,
                request.consumer,
                request.error,
                request.retryable,
                retry_after_seconds=(
                    request.retry_after_seconds
                    if request.retry_after_seconds is not None
                    else float(os.getenv("GM_OUTBOX_RETRY_BASE_SECONDS", "1"))
                ),
                max_attempts=int(os.getenv("GM_OUTBOX_MAX_ATTEMPTS", "5")),
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="outbox_item_not_found") from None
        except OutboxLeaseConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/outbox/{item_id}/replay")
    async def replay_outbox(
        item_id: str,
        request: OutboxReplayRequest,
    ) -> dict[str, Any]:
        try:
            return core.store.replay_outbox(
                item_id,
                actor=request.actor,
                reason=request.reason,
                reset_attempts=request.reset_attempts,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="outbox_item_not_found") from None
        except OutboxLeaseConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.get("/integration/overview")
    async def integration_overview(
        group_key: str | None = Query(default=None, alias="groupKey"),
    ) -> dict[str, Any]:
        try:
            return core.integration_overview(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.post("/task-events")
    async def apply_task_event(request: TaskExecutionEvent) -> dict[str, Any]:
        try:
            return await core.apply_task_execution_event(request)
        except KeyError:
            raise HTTPException(status_code=404, detail="task_or_group_not_found") from None

    @router.post(
        "/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events"
    )
    async def apply_agent_task_plan_event(
        group_key: str,
        agent_task_id: str,
        request: AgentTaskPlanEvent,
    ) -> dict[str, Any]:
        if request.group_key and request.group_key != group_key:
            raise HTTPException(status_code=409, detail="group_key_mismatch")
        if request.agent_task_id != agent_task_id:
            raise HTTPException(
                status_code=409,
                detail="agent_task_id_mismatch",
            )
        event = request.model_copy(update={"group_key": group_key})
        try:
            return await core.apply_agent_task_plan_event(event)
        except KeyError as exc:
            detail = (
                "group_not_found"
                if str(exc).strip("'") == group_key
                else "agent_task_not_found"
            )
            raise HTTPException(status_code=404, detail=detail) from None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.post("/goal-events")
    async def apply_goal_event(request: GoalExecutionEvent) -> dict[str, Any]:
        try:
            return await core.apply_goal_execution_event(request)
        except KeyError:
            raise HTTPException(status_code=404, detail="goal_or_group_not_found") from None

    @router.post("/groups/{group_key}/task-decompositions")
    async def decompose_task(
        group_key: str,
        request: TaskDecompositionRequest,
    ) -> dict[str, Any]:
        try:
            runtime = await core.refresh_runtime_if_shared(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        task = request.task
        if task is None and request.agent_task_id:
            task = next(
                (
                    item for item in runtime.engine.store.agent_tasks
                    if str(item.get("id")) == request.agent_task_id
                ),
                None,
            )
            if task is None:
                raise HTTPException(status_code=404, detail="agent_task_not_found")
        try:
            result = await decomposition_service.decompose(
                task or {},
                group_members=runtime.group_members,
                group_key=group_key,
                model=request.model or runtime.engine.selected_model,
                source_agent_task_id=request.agent_task_id,
                source_task_id=request.source_task_id,
                force_mock=request.force_mock,
                persist=request.persist,
                validate_remote=request.validate_remote,
                reasoning_effort=request.reasoning_effort,
                timeout_seconds=request.timeout_seconds,
            )
        except TaskPlanningBlocked as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "task_planning_blocked",
                    "issues": exc.issues,
                    "plannerMeta": exc.planner_meta,
                    "blocker": exc.public_detail(),
                    "responseDirective": {
                        "mode": "notify_user",
                        "preferredActor": "mentioned_agent",
                        "fallbackActor": "channel_agent",
                        "replyInThread": True,
                    },
                },
            ) from None
        except StructuredSkillConfigurationError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "task_planner_not_configured", "message": str(exc)},
            ) from None
        except ProductionMockDisabledError as exc:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "production_mock_disabled",
                    "message": str(exc),
                },
            ) from None
        return result.model_dump()

    # Keep v2 directly on the returned router. FastAPI 0.139 wraps nested
    # routers lazily; two sibling /api-prefixed nested routers otherwise let
    # the v1 router return 405 before the v2 route is considered.
    @root_router.post("/api/v2/orchestration/intent-decisions", status_code=status.HTTP_200_OK, dependencies=[Depends(_require_orchestration_token)])
    async def orchestration_intent_decision(
        request: OrchestrationIntentEvaluationRequest,
    ) -> dict[str, Any]:
        if orchestration_evaluation is None:
            raise HTTPException(
                status_code=503,
                detail="orchestration_evaluation_not_configured",
            )
        try:
            response = await orchestration_evaluation.decide(request)
            return response.model_dump(by_alias=True)
        except ProductionMockDisabledError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "production_mock_disabled", "message": str(exc)},
            ) from None
        except ProductionModelCredentialError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "model_provider_not_configured", "message": str(exc)},
            ) from None

    @router.post("/orchestration/task-decompositions", status_code=status.HTTP_200_OK, dependencies=[Depends(_require_orchestration_token)])
    async def orchestration_task_decomposition(
        request: OrchestrationTaskDecompositionRequest,
    ) -> dict[str, Any]:
        if orchestration_decomposition is None:
            raise HTTPException(
                status_code=503,
                detail="orchestration_decomposition_not_configured",
            )
        try:
            response = await orchestration_decomposition.decompose(request)
            return response.model_dump(by_alias=True)
        except TaskPlanningBlocked as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "task_planning_blocked",
                    "blockers": exc.issues,
                    "blocker": exc.public_detail(),
                    "responseDirective": {
                        "mode": "notify_user",
                        "preferredActor": "mentioned_agent",
                        "fallbackActor": "channel_agent",
                        "replyInThread": True,
                    },
                },
            ) from None
        except ProductionMockDisabledError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "production_mock_disabled", "message": str(exc)},
            ) from None
        except ProductionModelCredentialError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "model_provider_not_configured", "message": str(exc)},
            ) from None

    root_router.include_router(router)
    return root_router
