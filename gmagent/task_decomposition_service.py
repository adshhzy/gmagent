from __future__ import annotations

import os
import time
from typing import Any

import httpx

from .runtime_policy import ensure_mock_allowed
from .task_decomposer import TaskDecomposer, TaskPlanningBlocked
from .task_decomposition_schema import TaskDecompositionResult
from .service_logging import request as log_request


class TaskDecompositionService:
    """Application service that validates before atomically publishing graph files."""

    def __init__(self, decomposer: TaskDecomposer | None = None) -> None:
        self.decomposer = decomposer or TaskDecomposer()

    async def decompose(
        self,
        task: dict[str, Any],
        *,
        group_members: list[dict[str, Any]],
        group_key: str,
        model: str,
        source_agent_task_id: str | None = None,
        source_task_id: str | None = None,
        force_mock: bool = False,
        persist: bool = True,
        validate_remote: bool | None = None,
        reasoning_effort: str | None = None,
        timeout_seconds: float | None = None,
    ) -> TaskDecompositionResult:
        ensure_mock_allowed(force_mock=force_mock)
        result = await self.decomposer.decompose(
            task,
            group_members=group_members,
            group_key=group_key,
            model=model,
            source_agent_task_id=source_agent_task_id,
            source_task_id=source_task_id,
            force_mock=force_mock,
            persist=False,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
        )
        base_url = os.getenv("GM_EXECUTION_CORE_URL", "").rstrip("/")
        should_validate = bool(base_url) if validate_remote is None else validate_remote
        if should_validate:
            if not base_url:
                raise TaskPlanningBlocked([
                    "请求 execution core 远程校验，但 GM_EXECUTION_CORE_URL 未配置"
                ])
            result.validation["remote_preview"] = await self._preview(base_url, result.graph)
        if persist:
            path, digest = self.decomposer.store.save(
                result.graph,
                group_key=group_key,
                source_agent_task_id=result.source_agent_task_id,
                source_task_id=result.source_task_id,
            )
            result.graph_path = str(path)
            result.graph_sha256 = digest
        return result

    @staticmethod
    async def _preview(base_url: str, graph: dict[str, Any]) -> str:
        timeout = float(os.getenv("GM_EXECUTION_CORE_PREVIEW_TIMEOUT_SECONDS", "10"))
        started = time.perf_counter()
        status_code = 502
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{base_url}/api/preview",
                    json={"graphs": [graph]},
                )
                status_code = response.status_code
        except httpx.HTTPError as exc:
            log_request("execution-core", "POST", f"{base_url}/api/preview", status_code, int((time.perf_counter() - started) * 1000), error=type(exc).__name__)
            raise TaskPlanningBlocked([
                f"execution core /api/preview 调用失败：{type(exc).__name__}: {exc}"
            ]) from exc
        log_request("execution-core", "POST", f"{base_url}/api/preview", status_code, int((time.perf_counter() - started) * 1000))
        if response.status_code >= 400:
            raise TaskPlanningBlocked([
                f"execution core 拒绝任务图（HTTP {response.status_code}）：{response.text[:800]}"
            ])
        body = response.json()
        if not body.get("ok"):
            raise TaskPlanningBlocked(["execution core /api/preview 未返回 ok=true"])
        return "passed"
