from __future__ import annotations

import logging
from typing import Any

from .orchestration_contract import (
    OrchestrationTaskDecompositionRequest,
    OrchestrationTaskDecompositionResponse,
)
from .task_decomposer import TaskDecomposer, TaskPlanningBlocked
from .task_decomposition_schema import TaskDecompositionResult

logger = logging.getLogger(__name__)


class OrchestrationDecompositionService:
    """Stateless task decomposition for the orchestration chain.

    Decomposes a single structured task into an executable MAOS DAG without
    persisting the graph, uploading artifacts, or touching group state.
    ``persist=False`` and ``validate_remote=False`` are always fixed.
    """

    def __init__(
        self,
        decomposer: TaskDecomposer | None = None,
        *,
        force_mock: bool | None = None,
    ) -> None:
        self.decomposer = decomposer or TaskDecomposer()
        # Dev environments default to mock when the caller did not pin a value;
        # production must set force_mock explicitly (rejected by runtime_policy).
        self.force_mock = force_mock

    async def decompose(
        self,
        request: OrchestrationTaskDecompositionRequest,
    ) -> OrchestrationTaskDecompositionResponse:
        group_key = request.context.get("group_key") or "orchestration"
        model = request.model or "deepseek:deepseek-v4-flash"
        force_mock = (
            self.force_mock
            if self.force_mock is not None
            else bool(request.context.get("force_mock"))
        )
        logger.info(
            "orchestration decomposition force_mock=%s self.force_mock=%s ctx_force_mock=%s",
            force_mock,
            self.force_mock,
            request.context.get("force_mock"),
        )
        members = _members_to_engine(request.members)
        try:
            result: TaskDecompositionResult = await self.decomposer.decompose(
                request.task,
                group_members=members,
                group_key=group_key,
                model=model,
                force_mock=force_mock,
                persist=False,
                reasoning_effort=request.reasoning_effort,
                timeout_seconds=request.timeout_seconds,
            )
        except TaskPlanningBlocked:
            raise
        except Exception as exc:
            logger.error("orchestration decomposition failed error=%s", exc)
            raise

        return OrchestrationTaskDecompositionResponse(
            planning_mode=result.planning_mode,
            planning_strategy=result.planning_strategy,
            graph=result.graph,
            graph_sha256=result.graph_sha256,
            assignments=_dump_assignments(result.assignments),
            validation=_dump_validation(result.validation),
        )


def _dump_assignments(assignments: Any) -> list[dict[str, Any]]:
    dumped: list[dict[str, Any]] = []
    for item in assignments or []:
        if hasattr(item, "model_dump"):
            dumped.append(item.model_dump())
        elif isinstance(item, dict):
            dumped.append(dict(item))
    return dumped


def _dump_validation(validation: Any) -> dict[str, Any]:
    if hasattr(validation, "model_dump"):
        return validation.model_dump()
    if isinstance(validation, dict):
        return dict(validation)
    return {}


def _members_to_engine(members: list[Any]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for member in members:
        data = member.model_dump(by_alias=True) if hasattr(member, "model_dump") else dict(member)
        name = str(data.get("displayName") or data.get("name") or data.get("id") or "")
        if not name:
            continue
        metadata = data.get("metadata") or {}
        capabilities = metadata.get("capabilities") or []
        execution = metadata.get("execution") or {}
        converted.append({
            "id": str(data.get("id") or name),
            "name": name,
            "displayName": name,
            "actor_type": data.get("actorType") or "agent",
            "role": "agent",
            "roles": data.get("roles") or [],
            "metadata": {
                "enabled": metadata.get("enabled", True),
                "share_scope": metadata.get("share_scope", "workspace"),
                "capabilities": capabilities,
                "execution": execution,
            },
        })
    return converted
