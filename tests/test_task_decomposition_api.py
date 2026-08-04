from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService


def _member(agent_id: str, capability: str) -> dict:
    return {
        "id": agent_id,
        "displayName": agent_id,
        "actorType": "agent",
        "roles": ["specialist"],
        "metadata": {
            "capabilities": [{"id": capability, "name": capability}],
            "execution": {
                "backend": "hermes",
                "agent_key": agent_id,
                "agent_name": agent_id,
                "artifact_transfer_mode": "inline",
            },
        },
    }


def test_task_decomposition_api_resolves_agent_task_and_writes_maos_graph() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        db_path = Path(temp_dir) / "gmagent.db"
        graph_dir = Path(temp_dir) / "graphs"
        core = GMAgentCoreService(db_path=db_path)
        runtime = core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="decomposition-group",
            group_members=[
                _member("agent-research", "research"),
                _member("agent-risk", "risk_review"),
            ],
        )
        runtime.engine.store.agent_tasks.append({
            "id": "agent_task_api",
            "title": "形成调研与风险报告",
            "objective": "完成调研和风险审查",
            "deliverable": "最终报告",
            "execution_steps": ["调研证据", "审查风险"],
            "acceptance_criteria": ["结果可追溯"],
            "status": "ready_to_dispatch",
        })
        app = FastAPI()
        with patch.dict("os.environ", {
            "GM_TASK_GRAPH_DIR": str(graph_dir),
            "GM_EXECUTION_CORE_URL": "",
        }):
            app.include_router(create_integration_router(core))
            with TestClient(app) as client:
                response = client.post(
                    f"/api/v1/groups/{runtime.group_key}/task-decompositions",
                    json={
                        "agentTaskId": "agent_task_api",
                        "forceMock": True,
                        "persist": True,
                    },
                )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["planning_mode"] == "multi_agent_dag"
        assert body["graph"]["graph_type"] == "dag"
        assert body["graph"]["default_join"] == "all"
        assert Path(body["graph_path"]).exists()
        assert len({item["agent_id"] for item in body["assignments"]}) == 2


def test_task_decomposition_api_reports_missing_agent_route() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        runtime = core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="no-route-group",
            group_members=[{
                "id": "agent-no-route",
                "displayName": "NoRouteAgent",
                "actorType": "agent",
                "metadata": {"capabilities": ["research"]},
            }],
        )
        app = FastAPI()
        app.include_router(create_integration_router(core))
        with patch.dict("os.environ", {"GM_EXECUTION_CORE_URL": ""}):
            with TestClient(app) as client:
                response = client.post(
                    f"/api/v1/groups/{runtime.group_key}/task-decompositions",
                    json={
                    "task": {"title": "调研任务"},
                    "forceMock": True,
                    "persist": False,
                    },
                )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "task_planning_blocked"


def test_agent_task_confirmation_api_unlocks_execution_graph_planning() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        runtime = core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="confirm-agent-task-group",
            group_members=[_member("agent-ops", "fulfillment")],
        )
        runtime.engine.store.agent_tasks.append({
            "id": "agent_task_pending",
            "title": "履约恢复包",
            "target_agent": "FulfillmentOpsAgent",
            "suggestion_ready": True,
            "planning_ready": False,
            "dispatch_ready": False,
            "reason_codes": [
                "agent_task_runnable",
                "requires_human_confirmation",
            ],
            "status": "pending_human_confirmation",
        })
        app = FastAPI()
        app.include_router(create_integration_router(core))

        with TestClient(app) as client:
            response = client.post(
                (
                    f"/api/v1/groups/{runtime.group_key}/agent-tasks/"
                    "agent_task_pending/confirm"
                ),
                json={"actor": "web-ui"},
            )

        assert response.status_code == 200, response.text
        agent_task = response.json()["agent_task"]
        assert agent_task["status"] == "ready_to_plan"
        assert agent_task["planning_ready"] is True
        assert agent_task["dispatch_ready"] is False
        assert agent_task["target_agent"] is None
        assert agent_task["suggested_target_agent"] == "FulfillmentOpsAgent"
        planning_outbox = core.store.list_outbox(
            group_key=runtime.group_key,
            channel="task",
            status="pending",
        )
        assert len(planning_outbox) == 1
        assert (
            planning_outbox[0]["eventType"]
            == "gm.agent-task.planning-requested"
        )


def test_task_decomposition_api_compiles_user_defined_plan_without_llm() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        runtime = core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="user-plan-group",
            group_members=[
                _member("agent-research", "research"),
                _member("agent-risk", "risk_review"),
            ],
        )
        app = FastAPI()
        app.include_router(create_integration_router(core))
        with patch.dict("os.environ", {"GM_EXECUTION_CORE_URL": ""}):
            with TestClient(app) as client:
                response = client.post(
                    f"/api/v1/groups/{runtime.group_key}/task-decompositions",
                    json={
                    "task": {
                        "title": "发布评审",
                        "deliverable": "发布评审包",
                        "user_execution_plan": {
                            "origin": "user",
                            "mode": "user_defined",
                            "preserve_topology": True,
                            "subtasks": [
                                {
                                    "id": "research",
                                    "label": "收集证据",
                                    "objective": "收集证据",
                                    "deliverable": "证据集",
                                    "assigned_agent": "agent-research",
                                    "deps": [],
                                    "acceptance_criteria": [],
                                    "required_capabilities": ["research"],
                                },
                                {
                                    "id": "risk_review",
                                    "label": "风险审查",
                                    "objective": "审查风险",
                                    "deliverable": "风险清单",
                                    "assigned_agent": "agent-risk",
                                    "deps": ["research"],
                                    "acceptance_criteria": [],
                                    "required_capabilities": ["risk_review"],
                                },
                            ],
                        },
                    },
                    "persist": False,
                    },
                )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["planning_strategy"] == "user_defined"
        assert body["plan_origin"] == "user"
        assert body["planner_meta"]["llm_called"] is False
        assert body["validation"]["user_plan_fidelity"]["status"] == "passed"
