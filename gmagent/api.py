from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from .async_processing import AsyncIMProcessingService
from .core_service import GMAgentCoreService, OutOfOrderEventError
from .group_formation.schema import GroupRecommendationRequest
from .group_formation.member_editor import MemberEditorCommand, candidates as member_editor_candidates
from .group_formation.observability import with_formation_outbox_timings, with_formation_timings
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
                "standalone-group-formation-dispatch",
                "server-authoritative-async-group-formation",
                "group-formation-receipt-recovery",
                "sse-processing-receipts",
                "llm-catalog-top-k",
                "provisioning-agent-revalidation",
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

    @router.post(
        "/group-formations/recommendations",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def recommend_group_agents(
        request: GroupRecommendationRequest,
    ) -> dict[str, Any]:
        """Return a one-shot recommendation without creating a session."""
        result = await core.group_formation_service.recommend_async(request)
        return result.model_dump(
            by_alias=True
        )

    @router.post(
        "/group-formations",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def create_group_formation_session(
        request: GroupFormationSessionCreateRequest,
    ) -> dict[str, Any]:
        return await _run_formation_mutation_async(
            lambda: core.group_formation_service.create_session_async(request)
        )

    @router.get(
        "/group-formations/{session_id}",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.post(
        "/group-formations/{session_id}/feedback",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.post(
        "/group-formations/{session_id}/dialogue",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def respond_to_group_formation_dialogue(
        session_id: str,
        request: GroupFormationFeedbackRequest,
    ) -> dict[str, Any]:
        return await _run_formation_mutation_async(
            lambda: core.group_formation_service.respond_to_feedback_async(
                session_id, request,
            )
        )

    @router.post(
        "/group-formations/{session_id}/selection",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.post(
        "/group-formations/{session_id}/cancel",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.post(
        "/group-formations/{session_id}/restore",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.get(
        "/group-formations/{session_id}/provisioning-plan",
        dependencies=[Depends(_require_orchestration_token)],
    )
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

    @router.get(
        "/group-provisioning-plans/{plan_id}",
        dependencies=[Depends(_require_orchestration_token)],
    )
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
        return await asyncio.to_thread(
            _run_provisioning_mutation,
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
        return await asyncio.to_thread(
            _run_provisioning_mutation,
            lambda: core.group_provisioning_service.execute_plan(
                plan_id,
                request,
            )
        )

    @router.post(
        "/group-provisioning-plans/{plan_id}/enqueue",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def enqueue_group_provisioning_plan(
        plan_id: str,
        request: GroupProvisioningExecutionRequest,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            _run_provisioning_mutation,
            lambda: core.group_provisioning_service.enqueue_plan(plan_id, request),
        )

    @router.post(
        "/group-provisioning-plans/{plan_id}/reconcile",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def reconcile_group_provisioning_plan(
        plan_id: str,
        request: GroupProvisioningExecutionRequest,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            _run_provisioning_mutation,
            lambda: core.group_provisioning_service.reconcile_plan(plan_id, request),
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

    @router.get(
        "/agent-directory",
        dependencies=[Depends(_require_orchestration_token)],
    )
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
    ) -> Any:
        try:
            await core.refresh_runtime_if_shared(group_key)
            snapshot = await core.state_consistent(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        graph = state_graph_service.project(
            snapshot,
            scope=scope,
            include_evidence=include_evidence,
            max_nodes=max_nodes,
        )
        # ETags identify the selected representation, not only its source
        # snapshot.  A token from ``scope=active`` must not validate ``all``,
        # and a cached graph from an older projector must not validate a newer
        # representation of the same unchanged group state.
        etag = (
            f'"graph-{graph.schema_version}.{graph.state_token}.{scope}.'
            f'{int(include_evidence)}.{max_nodes}"'
        )
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
        }
        if request.headers.get("If-None-Match") == etag:
            return Response(status_code=304, headers=headers)
        for key, value in headers.items():
            response.headers[key] = value
        return graph.model_dump(by_alias=True)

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

    def member_editor_context(group_key, requester_id):
        service = core.participant_formation_service
        if service is None:
            raise HTTPException(404, detail="participant_module_disabled")
        try:
            runtime = core.get_runtime(group_key)
        except KeyError:
            raise HTTPException(404, detail="group_not_found") from None
        actor = next((m for m in runtime.group_members if m.get("id") == requester_id), None)
        if not actor or (actor.get("actorType") or actor.get("actor_type") or "human") != "human":
            raise HTTPException(403, detail="requester_not_in_source_group")
        event = IMMessageEvent.model_validate({
            "eventId": "member-editor-read", "messageId": "member-editor-read",
            "tenantId": runtime.tenant_id, "platform": runtime.platform,
            "conversation": {"id": runtime.group_id}, "sender": {"id": actor["id"],
                "displayName": actor.get("displayName") or actor.get("name") or actor["id"],
                "actorType": "human", "roles": actor.get("roles") or [], "metadata": actor.get("metadata") or {}},
            "content": {"text": "查看建群可选成员"}})
        return runtime, event, core._scenario_dispatch_context(runtime, event)

    @router.get("/special-scenarios/group-formation/drafts/{draft_id}/candidates",
                dependencies=[Depends(_require_orchestration_token)])
    async def get_member_editor_candidates(draft_id: str, group_key: str = Query(alias="groupKey"),
            requester_id: str = Query(alias="requesterId"), kind: str = Query(default="human", pattern="^(human|agent)$"),
            query: str = Query(default="", max_length=100), cursor: int = Query(default=0, ge=0),
            limit: int = Query(default=50, ge=1, le=100)):
        try:
            await core.refresh_runtime_if_shared(group_key)
        except KeyError:
            raise HTTPException(404, detail="group_not_found") from None
        _, _, context = member_editor_context(group_key, requester_id)
        try:
            return member_editor_candidates(core.participant_formation_service, context, draft_id,
                query=query, kind=kind, offset=cursor, limit=limit)
        except ValueError as exc:
            raise HTTPException(404 if str(exc) == "draft_not_found" else 409, detail=str(exc)) from None

    @router.post("/special-scenarios/group-formation/drafts/{draft_id}/actions",
                 dependencies=[Depends(_require_orchestration_token)])
    async def update_draft_members(draft_id: str, command: MemberEditorCommand,
            group_key: str = Query(alias="groupKey"), requester_id: str = Query(alias="requesterId")):
        from .group_formation.member_editor import load_editable, command_fingerprint
        from datetime import datetime, UTC
        if command.draft_id != draft_id:
            raise HTTPException(422, detail="draft_id_mismatch")
        try:
            await core.refresh_runtime_if_shared(group_key)
        except KeyError:
            raise HTTPException(404, detail="group_not_found") from None
        _, event, context = member_editor_context(group_key, requester_id)
        try:
            # Do not create an inbox/group for an unknown or cross-actor draft.
            receipt = core.participant_formation_service.repository.load_receipt(context, command.operation_id)
            if receipt and (receipt.member_edit_receipt or {}).get("fingerprint") != command_fingerprint(command):
                raise ValueError("operation_id_reused")
            if not receipt:
                load_editable(core.participant_formation_service, context, draft_id)
        except ValueError as exc:
            raise HTTPException(404 if str(exc) == "draft_not_found" else 409, detail=str(exc)) from None
        event = event.model_copy(update={"event_id": "member-editor:" + command.operation_id,
            "message_id": command.operation_id, "timestamp": datetime.now(UTC).isoformat(),
            "content": event.content.model_copy(update={"text": "编辑建群草稿成员（卡片操作）",
                "metadata": {"participantMemberEditor": command.model_dump(by_alias=True)}})})
        result = await core.ingest_group_formation_event(event, fallback_to_core=False)
        saved_receipt = result.get("analysis", {}).get("groupDraft", {}).get("memberEditReceipt") or {}
        outcome = result.get("analysis", {}).get("memberEdit", {})
        if outcome.get("applied") and saved_receipt.get("fingerprint") != command_fingerprint(command):
            # A concurrent duplicate may have won the core event replay race
            # after preflight; never report a different payload as applied.
            raise HTTPException(409, detail="operation_id_reused")
        if outcome.get("applied") is False:
            raise HTTPException(409, detail={"code": outcome.get("code"),
                "message": outcome.get("message", "修改未执行，请核对当前名单。"), "draft": result["analysis"].get("groupDraft")})
        return result

    @router.post(
        "/special-scenarios/group-formation/events",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def ingest_group_formation_event(
        request: IMMessageEvent,
        response: Response,
        wait: bool = Query(
            default=False,
            description="Process inline instead of using the durable inbox.",
        ),
        fallback_to_core: bool = Query(
            default=False,
            alias="fallbackToCore",
            description=(
                "Bundled-host compatibility only. Standalone IM integrations "
                "should keep this false and run their own intent fallback."
            ),
        ),
    ) -> dict[str, Any]:
        accepted_started = time.perf_counter()
        if request.event_type != "message.created":
            raise HTTPException(
                status_code=409,
                detail="group_formation_dispatch_only_accepts_message_created",
            )
        dispatch_request = request.model_copy(update={
            "metadata": {
                **request.metadata,
                "specialScenarioDispatch": {
                    "scenarioType": "collaboration.group_formation",
                    "fallbackToCore": fallback_to_core,
                },
            },
        })
        try:
            if processing_service is not None and not wait:
                receipt = await processing_service.submit(dispatch_request)
                response.headers["Location"] = (
                    f"/api/v1/im/events/{receipt['receiptId']}"
                )
                if receipt["status"] in {"queued", "processing"}:
                    response.headers["Retry-After"] = "1"
                receipt = with_formation_timings(receipt)
                receipt.setdefault("formationTimings", {})["acceptanceMs"] = round(
                    (time.perf_counter() - accepted_started) * 1000
                )
                return receipt
            response.status_code = status.HTTP_200_OK
            return await core.ingest_group_formation_event(
                dispatch_request,
                fallback_to_core=fallback_to_core,
            )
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
            raise HTTPException(status_code=403, detail={
                "code": "production_mock_disabled",
                "message": str(exc),
            }) from None
        except ProductionModelCredentialError as exc:
            raise HTTPException(status_code=503, detail={
                "code": "model_provider_not_configured",
                "message": str(exc),
            }) from None

    @router.get(
        "/special-scenarios/group-formation/receipts",
        dependencies=[Depends(_require_orchestration_token)],
    )
    async def list_group_formation_receipts(
        group_key: str = Query(alias="groupKey"),
        receipt_status: list[str] | None = Query(
            default=None,
            alias="status",
        ),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        if processing_service is None:
            raise HTTPException(
                status_code=503,
                detail="async_processing_disabled",
            )
        receipts = await processing_service.list_receipts(
            group_key,
            statuses=tuple(receipt_status or ("queued", "processing")),
            scenario_type="collaboration.group_formation",
            limit=limit,
        )
        return {
            "schemaVersion": "1.0",
            "groupKey": group_key,
            "receipts": receipts,
        }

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
            return with_formation_timings(await processing_service.get_receipt(receipt_id))
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="processing_receipt_not_found",
            ) from None

    @router.get("/im/events/{receipt_id}/stream")
    async def stream_im_event_receipt(receipt_id: str) -> StreamingResponse:
        if processing_service is None:
            raise HTTPException(
                status_code=503,
                detail="async_processing_not_configured",
            )
        try:
            await processing_service.get_receipt(receipt_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="processing_receipt_not_found",
            ) from None

        async def events():
            previous = ""
            for _ in range(480):
                receipt = with_formation_timings(await processing_service.get_receipt(receipt_id))
                encoded = json.dumps(
                    receipt,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                if encoded != previous:
                    yield f"event: receipt\ndata: {encoded}\n\n"
                    previous = encoded
                if receipt["status"] in {
                    "completed", "failed", "superseded", "cancelled",
                }:
                    return
                await asyncio.sleep(0.25)
            yield "event: timeout\ndata: {}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/outbox")
    async def list_outbox(
        channel: str | None = None,
        status: str | None = "pending",
        group_key: str | None = Query(default=None, alias="groupKey"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": [with_formation_outbox_timings(item) for item in core.store.list_outbox(
                channel=channel,
                status=status or None,
                group_key=group_key,
                limit=limit,
            )]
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
            return with_formation_outbox_timings(
                core.store.acknowledge(item_id, request.consumer, request.delivery_id)
            )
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
