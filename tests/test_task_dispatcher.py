from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from gmagent.agent_task_revision import agent_task_revision
from gmagent.integration_store import IntegrationStore
from gmagent.task_dispatch_store import TaskDispatchStore
from gmagent.task_dispatcher import (
    TaskDispatcherConfig,
    TaskExecutionDispatcher,
)
from gmagent.task_dispatcher_api import create_task_dispatcher_app


def _sha(graph: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            graph,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _save_ephemeral(integration, agent_id, status):
    integration.save_group({
        "group_key": "group-a", "tenant_id": "test", "platform": "test",
        "group_id": "a", "snapshot": {"agentTasks": [{
            "id": agent_id, "status": status,
            "execution_kind": "ephemeral", "formal_task_required": False,
        }]},
    })


def test_chat_simulator_dispatch_is_plan_only_without_real_runtime_binding(
    tmp_path: Path,
) -> None:
    dispatcher = TaskExecutionDispatcher(
        integration_store=IntegrationStore(tmp_path / "gmagent.db"),
        dispatch_store=TaskDispatchStore(sqlite_path=tmp_path / "dispatch.db"),
        config=TaskDispatcherConfig(auto_submit=True),
        instance_id="plan-only-test",
    )

    assert not dispatcher._auto_submit_allowed({
        "payload": {"group": {"platform": "gm-chat-simulator"}},
    })
    assert dispatcher._auto_submit_allowed({
        "payload": {"group": {"platform": "wechat-work"}},
    })


async def _goal_command_compiles_single_node_plan(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-command.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/state"):
            return httpx.Response(200, json={
                "goalTracks": [{
                    "id": "goal-1",
                    "goal": "调整竖版海报",
                    "revision": 1,
                    "execution_generation": 1,
                    "last_execution_command_id": "command-1",
                    "execution_binding": {
                        "command_id": "command-1",
                        "goal_revision": 1,
                        "generation": 1,
                    },
                }],
            })
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(auto_submit=True, retry_base_seconds=0),
        http_client=client,
        instance_id="goal-plan-test",
    )
    integration.enqueue(
        "group-a",
        "task",
        "gm.goal-execution.requested",
        {
            "group": {
                "groupKey": "group-a",
                "platform": "gm-chat-simulator",
                "members": [{
                    "id": "creative-agent",
                    "name": "CreativeAgent",
                    "actor_type": "agent",
                    "metadata": {
                        "capabilities": [{"id": "creative_resize"}],
                        "execution": {
                            "backend": "hermes",
                            "agent_key": "creative",
                        },
                    },
                }],
            },
            "goalId": "goal-1",
            "goal": {
                "id": "goal-1",
                "goal": "调整竖版海报",
                "facts": {"target_size": "1080×1440"},
            },
            "command": {
                "id": "command-1",
                "command_type": "invoke_agent",
                "goal_id": "goal-1",
                "based_on_revision": 1,
                "execution_generation": 1,
                "executor": {"id": "creative-agent", "name": "CreativeAgent"},
                "executor_selector": {
                    "required_capabilities": ["creative_resize"],
                },
                "payload": {
                    "goal": "调整竖版海报",
                    "facts": {"target_size": "1080×1440"},
                },
            },
        },
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    planned = dispatches.list()[0]
    assert planned["status"] == "plan_ready"
    graph = planned["plan"]["graph"]
    assert len(graph["nodes"]) == 1
    assert graph["nodes"][0]["metadata"]["gmagent_member_id"] == "creative-agent"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "awaiting_dispatch"
    await client.aclose()


def test_goal_command_compiles_single_node_plan(tmp_path: Path) -> None:
    asyncio.run(_goal_command_compiles_single_node_plan(tmp_path))


async def _schedule_command_compiles_single_node_plan(tmp_path: Path) -> None:
    db_path = tmp_path / "schedule-command.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/state"):
            return httpx.Response(200, json={
                "goalTracks": [{
                    "id": "goal-schedule",
                    "goal": "把支付复盘会改到 16:30",
                    "revision": 1,
                    "execution_generation": 1,
                    "last_execution_command_id": "command-schedule",
                    "execution_binding": {
                        "command_id": "command-schedule",
                        "goal_revision": 1,
                        "generation": 1,
                    },
                }],
            })
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(auto_submit=True, retry_base_seconds=0),
        http_client=client,
        instance_id="schedule-plan-test",
    )
    integration.enqueue(
        "group-a",
        "task",
        "gm.goal-execution.requested",
        {
            "group": {
                "groupKey": "group-a",
                "platform": "gm-chat-simulator",
                "members": [{
                    "id": "schedule-agent",
                    "name": "ScheduleAgent",
                    "actor_type": "agent",
                    "metadata": {
                        "capabilities": [{"id": "schedule_update"}],
                        "execution": {
                            "backend": "hermes",
                            "agent_key": "schedule",
                        },
                    },
                }],
            },
            "goalId": "goal-schedule",
            "goal": {
                "id": "goal-schedule",
                "goal": "把支付复盘会改到 16:30",
                "facts": {"new_time": "16:30"},
            },
            "command": {
                "id": "command-schedule",
                "command_type": "schedule",
                "goal_id": "goal-schedule",
                "based_on_revision": 1,
                "execution_generation": 1,
                "executor": {"id": "schedule-agent", "name": "ScheduleAgent"},
                "executor_selector": {
                    "required_capabilities": ["schedule_update"],
                },
                "payload": {"facts": {"new_time": "16:30"}},
            },
        },
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    planned = dispatches.list()[0]
    assert planned["status"] == "plan_ready"
    assert planned["plan"]["planner_meta"]["command_type"] == "schedule"
    assert planned["plan"]["graph"]["nodes"][0]["metadata"]["gmagent_member_id"] == "schedule-agent"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "awaiting_dispatch"
    await client.aclose()


def test_schedule_command_compiles_single_node_plan(tmp_path: Path) -> None:
    asyncio.run(_schedule_command_compiles_single_node_plan(tmp_path))


async def _goal_revision_command_is_consumed_and_recompiled(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "goal-revision-command.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/state"):
            return httpx.Response(200, json={
                "goalTracks": [{
                    "id": "goal-contract",
                    "goal": "查询北辰合同上线承诺",
                    "revision": 2,
                    "execution_generation": 1,
                    "last_execution_command_id": "command-revised",
                    "execution_binding": {
                        "command_id": "command-revised",
                        "goal_revision": 2,
                        "generation": 1,
                    },
                }],
            })
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(auto_submit=True, retry_base_seconds=0),
        http_client=client,
        instance_id="goal-revision-test",
    )
    integration.enqueue(
        "group-a",
        "task",
        "gm.goal-execution.revision-requested",
        {
            "group": {
                "groupKey": "group-a",
                "platform": "gm-chat-simulator",
                "members": [{
                    "id": "contract-agent",
                    "name": "ContractLookupAgent",
                    "actor_type": "agent",
                    "metadata": {
                        "capabilities": [{"id": "contract_lookup"}],
                        "execution": {
                            "backend": "hermes",
                            "agent_key": "contract",
                        },
                    },
                }],
            },
            "goalId": "goal-contract",
            "goal": {
                "id": "goal-contract",
                "goal": "查询北辰合同上线承诺",
                "facts": {"date_hint": "8 月 12 日"},
            },
            "command": {
                "id": "command-revised",
                "command_type": "revise_execution",
                "goal_id": "goal-contract",
                "based_on_revision": 2,
                "execution_generation": 1,
                "executor": {
                    "id": "contract-agent",
                    "name": "ContractLookupAgent",
                },
                "executor_selector": {
                    "required_capabilities": ["contract_lookup"],
                },
                "payload": {
                    "goal": "查询北辰合同上线承诺",
                    "facts": {"date_hint": "8 月 12 日"},
                    "target_command_id": "command-original",
                },
            },
        },
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    planned = dispatches.list()[0]
    assert planned["status"] == "plan_ready"
    assert planned["plan"]["planner_meta"]["command_type"] == (
        "revise_execution"
    )
    assert planned["plan"]["graph"]["metadata"]["source_task_id"] == (
        "goal-contract"
    )
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "awaiting_dispatch"
    await client.aclose()


def test_goal_revision_command_is_consumed_and_recompiled(
    tmp_path: Path,
) -> None:
    asyncio.run(_goal_revision_command_is_consumed_and_recompiled(tmp_path))


async def _goal_cancel_command_cancels_existing_execution(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-cancel-command.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path.endswith("/state"):
            return httpx.Response(200, json={
                "goalTracks": [{
                    "id": "goal-1",
                    "revision": 2,
                    "execution_generation": 1,
                    "last_execution_command_id": "command-cancel",
                    "execution_binding": {
                        "command_id": "command-cancel",
                        "goal_revision": 2,
                        "generation": 1,
                    },
                }],
            })
        if (
            request.method == "POST"
            and request.url.path == "/api/tasks/execution-old/cancel"
        ):
            return httpx.Response(200, json={"status": "cancel_requested"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(retry_base_seconds=0),
        http_client=client,
        instance_id="goal-cancel-test",
    )
    integration.enqueue(
        "group-a",
        "task",
        "gm.goal-execution.cancel-requested",
        {
            "group": {"groupKey": "group-a", "platform": "test-im"},
            "goalId": "goal-1",
            "goal": {"id": "goal-1"},
            "command": {
                "id": "command-cancel",
                "command_type": "cancel_execution",
                "goal_id": "goal-1",
                "based_on_revision": 2,
                "execution_generation": 1,
                "payload": {"target_execution_id": "execution-old"},
            },
        },
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    record = dispatches.list()[0]
    assert record["status"] == "cancelled"
    assert record["execution_id"] == "execution-old"
    assert ("POST", "/api/tasks/execution-old/cancel") in calls
    await client.aclose()


def test_goal_cancel_command_cancels_existing_execution(tmp_path: Path) -> None:
    asyncio.run(_goal_cancel_command_cancels_existing_execution(tmp_path))


async def _dispatcher_plans_submits_and_tracks_execution(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "gmagent.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    graph = {
        "schema_version": "1.0",
        "id": "graph-1",
        "name": "Graph",
        "graph_type": "dag",
        "nodes": [],
        "edges": [],
        "metadata": {"plan_version": 1},
    }
    digest = _sha(graph)
    calls: list[tuple[str, str]] = []
    execution_polls = 0
    _save_ephemeral(integration, "agent-task-1", "ready_to_plan")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal execution_polls
        calls.append((request.method, request.url.path))
        if (
            request.method == "GET"
            and request.url.path.endswith("/state")
        ):
            return httpx.Response(
                200,
                json={
                    "agentTasks": [{
                        "id": "agent-task-1",
                        "status": "ready_to_plan",
                        "planning_ready": True,
                    }]
                },
            )
        if request.url.path.endswith("/task-decompositions"):
            return httpx.Response(
                200,
                json={
                    "status": "ready",
                    "planning_mode": "single_agent",
                    "planning_strategy": "llm_planned",
                    "plan_origin": "system",
                    "graph": graph,
                    "graph_path": "s3://plans/graph-1.json",
                    "graph_sha256": digest,
                    "assignments": [],
                    "planner_meta": {"llm_called": True},
                    "validation": {"remote_preview": "passed"},
                },
            )
        if request.url.path.endswith("/plan-events"):
            _save_ephemeral(integration, "agent-task-1", "ready_to_dispatch")
            integration.enqueue(
                "group-a",
                "task",
                "gm.agent-task.dispatch-requested",
                {
                    "group": {"groupKey": "group-a"},
                    "agentTask": {
                        "id": "agent-task-1",
                        "status": "ready_to_dispatch",
                    },
                },
            )
            return httpx.Response(200, json={"duplicate": False})
        if request.method == "POST" and request.url.path == "/api/tasks":
            assert request.headers["Idempotency-Key"] == (
                "gm:agent-task-1:"
                f"{agent_task_revision({'id': 'agent-task-1'})}:{digest}"
            )
            return httpx.Response(
                201,
                json={
                    "ok": True,
                    "task_ids": ["execution-1"],
                    "duplicate": False,
                },
            )
        if (
            request.method == "GET"
            and request.url.path == "/api/tasks/execution-1"
        ):
            execution_polls += 1
            return httpx.Response(
                200,
                json={
                    "status": (
                        "running"
                        if execution_polls == 1
                        else "completed"
                    ),
                    "result": {"summary": "done"},
                },
            )
        if request.url.path == "/api/v1/task-events":
            return httpx.Response(200, json={"duplicate": False})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(
            worker_count=2,
            retry_base_seconds=0,
            execution_poll_seconds=0,
        ),
        http_client=client,
        instance_id="test",
    )
    integration.enqueue(
        "group-a",
        "task",
        "gm.agent-task.planning-requested",
        {
            "group": {"groupKey": "group-a"},
            "agentTask": {
                "id": "agent-task-1",
                "status": "ready_to_plan",
            },
        },
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    item = dispatches.list()[0]
    assert item["status"] == "plan_ready"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "awaiting_dispatch"
    assert await dispatcher.intake_once() == 1
    assert dispatches.list()[0]["status"] == "ready_to_submit"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["execution_id"] == "execution-1"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "running"
    assert await dispatcher.process_once(0)
    assert dispatches.list()[0]["status"] == "completed"
    assert sum(
        1
        for method, path in calls
        if method == "POST" and path == "/api/tasks"
    ) == 1
    await client.aclose()


def test_dispatcher_plans_submits_and_tracks_execution(
    tmp_path: Path,
) -> None:
    asyncio.run(_dispatcher_plans_submits_and_tracks_execution(tmp_path))


async def _dispatcher_defers_planning_while_group_messages_are_active(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "group-idle.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    calls: list[str] = []
    _save_ephemeral(integration, "agent-task-1", "ready_to_plan")
    integration.submit_im_event(group_key="group-a", payload={
        "eventId": "e1", "messageId": "m1", "eventType": "message.created",
    })

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/processing-overview"):
            return httpx.Response(200, json={"pendingTotal": 2})
        raise AssertionError(f"planning must be deferred: {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(
            defer_planning_until_group_idle=True,
            planning_idle_retry_seconds=0,
        ),
        http_client=client,
        instance_id="idle-gate-test",
    )
    dispatches.record_outbox({
        "id": "planning-outbox",
        "groupKey": "group-a",
        "eventType": "gm.agent-task.planning-requested",
        "payload": {
            "group": {"groupKey": "group-a"},
            "agentTask": {"id": "agent-task-1", "status": "ready_to_plan"},
        },
    })

    assert await dispatcher.process_once(0)
    item = dispatches.list()[0]
    assert item["status"] == "received"
    assert item["last_error"] == "dispatch_group_messages_pending"
    assert calls == []  # Reads durable state + jobs, not a cached HTTP view.
    assert dispatcher.metrics["plansDeferredForGroupActivity"] == 1
    await client.aclose()


def test_dispatcher_defers_planning_while_group_messages_are_active(
    tmp_path: Path,
) -> None:
    asyncio.run(
        _dispatcher_defers_planning_while_group_messages_are_active(tmp_path)
    )


async def _execution_submission_retry_reuses_idempotency_key(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "gmagent.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    _save_ephemeral(integration, "agent-task-retry", "ready_to_dispatch")
    graph = {"id": "graph-retry"}
    digest = _sha(graph)
    item = dispatches.record_outbox({
        "id": "planning-outbox",
        "groupKey": "group-a",
        "eventType": "gm.agent-task.planning-requested",
        "payload": {
            "group": {"groupKey": "group-a"},
            "agentTask": {"id": "agent-task-retry"},
        },
    })
    claimed = dispatches.claim(consumer="setup", lease_seconds=30)
    assert claimed
    dispatches.update(
        item["id"],
        consumer="setup",
        status="awaiting_dispatch",
        plan={"graph": graph},
        graph_sha256=digest,
        idempotency_key=f"gm:agent-task-retry:task-0:{digest}",
    )
    dispatches.record_outbox({
        "id": "dispatch-outbox",
        "groupKey": "group-a",
        "eventType": "gm.agent-task.dispatch-requested",
        "payload": {
            "group": {"groupKey": "group-a"},
            "agentTask": {"id": "agent-task-retry"},
        },
    })
    keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/state"):
            return httpx.Response(
                200,
                json={
                    "agentTasks": [{
                        "id": "agent-task-retry",
                        "status": "ready_to_dispatch",
                    }]
                },
            )
        if request.url.path == "/api/tasks":
            keys.append(request.headers["Idempotency-Key"])
            if len(keys) == 1:
                return httpx.Response(503, json={"detail": "temporary"})
            return httpx.Response(
                201,
                json={
                    "task_ids": ["execution-retry"],
                    "duplicate": True,
                },
            )
        if request.url.path == "/api/v1/task-events":
            return httpx.Response(200, json={})
        raise AssertionError(str(request.url))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(
            retry_base_seconds=0,
            max_attempts=3,
        ),
        http_client=client,
        instance_id="retry-test",
    )

    assert await dispatcher.process_once(0)
    assert dispatches.get(item["id"])["status"] == "ready_to_submit"
    assert await dispatcher.process_once(0)
    assert dispatches.get(item["id"])["status"] == "queued"
    assert keys == [
        f"gm:agent-task-retry:task-0:{digest}",
        f"gm:agent-task-retry:task-0:{digest}",
    ]
    await client.aclose()


def test_execution_submission_retry_reuses_idempotency_key(
    tmp_path: Path,
) -> None:
    asyncio.run(_execution_submission_retry_reuses_idempotency_key(tmp_path))


def test_dispatcher_operational_api_reports_health_and_records(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "dispatcher-api.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    app = create_task_dispatcher_app(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(
            worker_count=2,
            poll_interval_seconds=10,
        ),
    )

    with TestClient(app) as client:
        health = client.get("/health")
        listing = client.get("/api/v1/dispatches")

    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert health.json()["expectedLoops"] == 3
    assert listing.status_code == 200
    assert listing.json() == {"items": []}


def test_dispatcher_operational_api_filters_durable_records_by_group(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "dispatcher-group-filter.db"
    integration = IntegrationStore(db_path)
    dispatches = TaskDispatchStore(sqlite_path=db_path)
    for group_key in ("group-a", "group-b"):
        dispatches.record_outbox({
            "id": f"outbox-{group_key}",
            "groupKey": group_key,
            "eventType": "gm.agent-task.planning-requested",
            "payload": {
                "group": {"groupKey": group_key},
                "agentTask": {"id": f"task-{group_key}"},
            },
        })
    app = create_task_dispatcher_app(
        integration_store=integration,
        dispatch_store=dispatches,
        config=TaskDispatcherConfig(
            worker_count=1,
            poll_interval_seconds=10,
        ),
    )

    with TestClient(app) as client:
        listing = client.get(
            "/api/v1/dispatches",
            params={"groupKey": "group-b"},
        )

    assert listing.status_code == 200
    assert [item["group_key"] for item in listing.json()["items"]] == [
        "group-b"
    ]
