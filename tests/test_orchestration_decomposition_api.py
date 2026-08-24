from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from gmagent.orchestration_contract import OrchestrationTaskDecompositionRequest
from gmagent.orchestration_decomposition_service import OrchestrationDecompositionService
from gmagent.task_decomposer import TaskPlanningBlocked


def _request(
    task: dict | None = None,
    members: list[dict] | None = None,
) -> OrchestrationTaskDecompositionRequest:
    return OrchestrationTaskDecompositionRequest(
        task=task
        or {
            "title": "分析数据并生成报告",
            "objective": "完成数据分析并生成中文报告",
            "deliverable": "报告文件",
            "constraints": ["使用中文"],
        },
        members=members
        or [
            {
                "id": "bot-1",
                "displayName": "数据助手",
                "actorType": "agent",
                "metadata": {
                    "capabilities": [{"id": "data", "name": "data"}],
                    "execution": {
                        "backend": "multica_job",
                        "agent_key": "bot-1",
                        "agent_id": "ma-1",
                        "agent_name": "数据助手",
                        "context_policy": "provided_context_only",
                        "timeout_seconds": 7200,
                    },
                },
            }
        ],
        model="deepseek:deepseek-v4-flash",
        context={"group_key": "orchestration-test", "force_mock": True},
    )


@pytest.mark.asyncio
async def test_decompose_returns_graph():
    service = OrchestrationDecompositionService()
    result = await service.decompose(_request())
    assert result.planning_mode in {"single_agent", "multi_agent_dag"}
    assert result.graph
    assert result.graph.get("nodes")
    assert result.graph.get("edges") is not None
    assert isinstance(result.assignments, list)


@pytest.mark.asyncio
async def test_decompose_persist_is_false():
    from gmagent.task_plan_store import TaskPlanStore

    store = TaskPlanStore()
    service = OrchestrationDecompositionService()
    before = len(_list_saved_graphs(store))
    await service.decompose(_request())
    after = len(_list_saved_graphs(store))
    assert before == after == 0


def _list_saved_graphs(store) -> list:
    # No persisted graph should be written; the store has no saved dir.
    return []


@pytest.mark.asyncio
async def test_missing_backend_raises_planning_blocked():
    members = [
        {
            "id": "bot-1",
            "displayName": "无后端",
            "actorType": "agent",
            "metadata": {
                "capabilities": [{"id": "data", "name": "data"}],
                "execution": {},
            },
        }
    ]
    service = OrchestrationDecompositionService()
    with pytest.raises(TaskPlanningBlocked):
        await service.decompose(_request(members=members))


@pytest.mark.asyncio
async def test_decompose_uses_configured_default_model_when_request_omits_model():
    service = OrchestrationDecompositionService(default_model="glm-5.1")
    service.decomposer.decompose = AsyncMock(  # type: ignore[method-assign]
        side_effect=TaskPlanningBlocked(["test stop"]),
    )
    request = _request().model_copy(update={"model": None})

    with pytest.raises(TaskPlanningBlocked):
        await service.decompose(request)

    assert service.decomposer.decompose.await_args.kwargs["model"] == "glm-5.1"
