from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from .core_service import GMAgentCoreService, OutOfOrderEventError
from .integration_schema import (
    CandidateReviewRequest,
    ContextBundle,
    GroupCreateRequest,
    GroupMembersUpdate,
    IMMessageEvent,
    OutboxAckRequest,
    OutboxFailRequest,
    TaskDecompositionRequest,
    TaskExecutionEvent,
)
from .structured_llm import StructuredSkillConfigurationError
from .task_decomposer import TaskPlanningBlocked
from .task_decomposition_service import TaskDecompositionService


def create_integration_router(core: GMAgentCoreService) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    decomposition_service = TaskDecompositionService()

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
                "memory-observation-outbox",
                "task-command-outbox",
                "task-execution-receipts",
                "agent-task-decomposition",
                "maos-task-graph-output",
            ],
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

    @router.get("/groups/{group_key}/state")
    async def group_state(group_key: str) -> dict[str, Any]:
        try:
            return core.state(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

    @router.post("/groups/{group_key}/reset")
    async def reset_group(group_key: str) -> dict[str, Any]:
        try:
            return await core.reset_group(group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None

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

    @router.post("/im/events")
    async def ingest_im_event(request: IMMessageEvent) -> dict[str, Any]:
        try:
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

    @router.post("/outbox/{item_id}/ack")
    async def acknowledge_outbox(item_id: str, request: OutboxAckRequest) -> dict[str, Any]:
        try:
            return core.store.acknowledge(item_id, request.consumer, request.delivery_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="outbox_item_not_found") from None

    @router.post("/outbox/{item_id}/fail")
    async def fail_outbox(item_id: str, request: OutboxFailRequest) -> dict[str, Any]:
        try:
            return core.store.fail(
                item_id,
                request.consumer,
                request.error,
                request.retryable,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="outbox_item_not_found") from None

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

    @router.post("/groups/{group_key}/task-decompositions")
    async def decompose_task(
        group_key: str,
        request: TaskDecompositionRequest,
    ) -> dict[str, Any]:
        try:
            runtime = core.get_runtime(group_key)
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
                },
            ) from None
        except StructuredSkillConfigurationError as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "task_planner_not_configured", "message": str(exc)},
            ) from None
        return result.model_dump()

    return router
