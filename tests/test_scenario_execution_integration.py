from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from gmagent.integration_store import IntegrationStore
from gmagent.maos_task_graph import graph_sha256, validate_maos_task_graph
from gmagent.scenarios.execution import (
    SCENARIO_EXECUTION_EVENT,
    ScenarioExecutionBridge,
    compile_scenario_execution_plan,
)
from gmagent.scenarios.contracts import StartScenarioRunRequest
from gmagent.scenarios.reporting import extract_natural_report
from gmagent.scenarios.service import ScenarioService
from gmagent.scenarios.store import ScenarioStore
from gmagent.task_dispatch_store import TaskDispatchStore
from gmagent.task_dispatcher import TaskDispatcherConfig, TaskExecutionDispatcher
from tests.test_scenario_service import start_request


def _integrated_service(tmp_path: Path) -> tuple[
    ScenarioService,
    ScenarioStore,
    IntegrationStore,
]:
    scenario_store = ScenarioStore(tmp_path / "scenarios.db")
    integration_store = IntegrationStore(tmp_path / "gmagent.db")
    service = ScenarioService(
        store=scenario_store,
        execution_bridge=ScenarioExecutionBridge(integration_store),
    )
    return service, scenario_store, integration_store


def test_sop_plan_projects_to_locked_maos_dag_without_llm(tmp_path: Path) -> None:
    service = ScenarioService(store=ScenarioStore(tmp_path / "scenarios.db"))
    request = start_request()
    request.parameters.report_min_chars = 80
    request.parameters.report_max_chars = 240
    run = service.start(request).run

    execution_plan = compile_scenario_execution_plan(run)
    graph = execution_plan.graph
    validate_maos_task_graph(graph)

    report_nodes = [
        node
        for node in graph["nodes"]
        if node["metadata"]["scenario_role"] == "participant_report"
    ]
    synthesis = next(node for node in graph["nodes"] if node["id"] == "synthesize")
    assert len(report_nodes) == len(run.participants) == 2
    assert all(node["operation"] == "agent_task" for node in graph["nodes"])
    assert set(synthesis["deps"]) == {node["id"] for node in report_nodes}
    assert graph["metadata"]["plan_origin"] == "sop"
    assert graph["metadata"]["planning_strategy"] == "sop_compiled"
    assert graph["metadata"]["topology_policy"] == "locked"
    assert graph["metadata"]["scenario_run_id"] == run.id
    assert execution_plan.graph_sha256 == graph_sha256(graph)
    assert all(node["response_schema"]["type"] == "object" for node in report_nodes)
    assert all(
        node["response_schema"]["required"] == ["status", "content", "evidenceRefs"]
        for node in report_nodes
    )
    assert all(
        "participantId" not in node["response_schema"]["properties"]
        for node in report_nodes
    )
    assert all(
        node["response_schema"]["properties"]["content"]["maxLength"] == 240
        for node in report_nodes
    )
    assert all("80～240" in node["agent"]["prompt"] for node in report_nodes)
    assert all("直接发送到项目群" in node["agent"]["prompt"] for node in report_nodes)
    service.store.close()


def test_natural_report_extraction_accepts_json_or_free_text_and_limits_length() -> None:
    structured = extract_natural_report(
        {
            "latest_comment": (
                "```json\n"
                '{"status":"reported","content":"完成登录修复并补充回归测试，今天推进灰度验证。",'
                '"evidenceRefs":["task://login-1"]}\n'
                "```"
            ),
        },
        min_chars=10,
        max_chars=12,
    )
    assert structured is not None
    assert structured["status"] == "reported"
    assert structured["evidenceRefs"] == ["task://login-1"]
    assert structured["contentTruncated"] is True
    assert len(structured["content"]) == 12

    free_text = extract_natural_report(
        {
            "status": "completed",
            "latest_comment": "今天完成需求核对，下一步补充验收记录。",
        },
        min_chars=10,
        max_chars=100,
    )
    assert free_text is not None
    assert free_text["status"] == "reported"
    assert free_text["content"] == "今天完成需求核对，下一步补充验收记录。"

    legacy = extract_natural_report(
        {
            "structured_output": {
                "participantId": "agent-legacy",
                "reportStatus": "reported",
                "report": {
                    "completed": ["完成旧版结果兼容"],
                    "inProgress": ["验证群消息投影"],
                    "evidenceRefs": ["task://legacy"],
                },
                "error": None,
            },
        },
        min_chars=10,
        max_chars=100,
    )
    assert legacy is not None
    assert "已完成：完成旧版结果兼容" in legacy["content"]
    assert legacy["evidenceRefs"] == ["task://legacy"]


def test_report_character_range_is_validated() -> None:
    payload = start_request().model_dump(mode="json", by_alias=True)
    payload["parameters"]["reportMinChars"] = 400
    payload["parameters"]["reportMaxChars"] = 200
    with pytest.raises(ValidationError, match="reportMinChars cannot exceed"):
        StartScenarioRunRequest.model_validate(payload)


def test_summary_only_projects_final_summary_but_not_individual_reports(
    tmp_path: Path,
) -> None:
    service, scenario_store, integration_store = _integrated_service(tmp_path)
    request = start_request()
    request.parameters.presentation_mode = "summary_only"
    started = service.start(request)
    task_item = integration_store.list_outbox(channel="task", status="pending")[0]
    graph = started.execution_plan.graph
    participant_nodes = graph["metadata"]["participant_node_ids"]
    results = {
        node_id: {
            "structured_output": {
                "status": "reported",
                "content": "完成计划内工作并确认下一步安排。",
                "evidenceRefs": [],
            },
        }
        for node_id in participant_nodes.values()
    }
    results["synthesize"] = {
        "structured_output": {"summaryMarkdown": "【晨会汇总】项目按计划推进。"},
    }
    dispatch_store = TaskDispatchStore(sqlite_path=tmp_path / "dispatch.db")
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration_store,
        dispatch_store=dispatch_store,
        config=TaskDispatcherConfig(),
        instance_id="summary-only-projection-test",
    )
    emitted = dispatcher._project_scenario_outputs(
        {
            "id": "dispatch-summary-only",
            "group_key": started.run.group_key,
            "event_type": SCENARIO_EXECUTION_EVENT,
            "payload": task_item["payload"],
            "plan": {"graph": graph},
        },
        body={"state": {"results": results}},
        execution_id="execution-summary-only",
    )

    assert len(emitted) == 1
    messages = integration_store.list_outbox(channel="im", status="pending")
    assert len(messages) == 1
    assert messages[0]["payload"]["reportStatus"] == "summary"

    graph["input"]["parameters"]["approvalMode"] = "before_publish"
    assert dispatcher._project_scenario_outputs(
        {
            "id": "dispatch-awaiting-approval",
            "group_key": started.run.group_key,
            "event_type": SCENARIO_EXECUTION_EVENT,
            "payload": task_item["payload"],
            "plan": {"graph": graph},
        },
        body={"state": {"results": results}},
        execution_id="execution-awaiting-approval",
    ) == []
    assert len(integration_store.list_outbox(channel="im", status="pending")) == 1

    dispatch_store.close()
    scenario_store.close()
    integration_store.close()


def test_scenario_start_publishes_one_idempotent_precompiled_dispatch(
    tmp_path: Path,
) -> None:
    service, scenario_store, integration_store = _integrated_service(tmp_path)

    first = service.start(start_request())
    replay = service.start(start_request())

    assert first.execution_dispatch_outbox_id
    assert replay.execution_dispatch_outbox_id == first.execution_dispatch_outbox_id
    assert replay.execution_plan is not None
    task_outbox = integration_store.list_outbox(channel="task", status=None)
    assert len(task_outbox) == 1
    assert task_outbox[0]["eventType"] == SCENARIO_EXECUTION_EVENT
    payload = task_outbox[0]["payload"]
    assert payload["scenarioRun"]["id"] == first.run.id
    assert payload["scenarioPlan"]["graphSha256"] == first.execution_plan.graph_sha256
    assert payload["dispatchPolicy"]["planningMode"] == "precompiled_sop"

    scenario_store.close()
    integration_store.close()


def test_enqueue_once_rejects_semantic_key_reuse_with_changed_payload(
    tmp_path: Path,
) -> None:
    store = IntegrationStore(tmp_path / "outbox.db")
    first = store.enqueue_once(
        "group-a",
        "im",
        "event-a",
        {"value": 1},
        dedupe_key="stable-event",
    )
    replay = store.enqueue_once(
        "group-a",
        "im",
        "event-a",
        {"value": 1},
        dedupe_key="stable-event",
    )
    assert replay == first
    assert len(store.list_outbox(channel="im", status=None)) == 1
    with pytest.raises(ValueError, match="different event"):
        store.enqueue_once(
            "group-a",
            "im",
            "event-a",
            {"value": 2},
            dedupe_key="stable-event",
        )
    store.close()


async def _dispatcher_executes_precompiled_scenario_graph(tmp_path: Path) -> None:
    service, scenario_store, integration_store = _integrated_service(tmp_path)
    started = service.start(start_request())
    dispatch_store = TaskDispatchStore(sqlite_path=tmp_path / "gmagent.db")
    calls: list[tuple[str, str]] = []
    submitted: dict[str, Any] = {}
    poll_count = 0
    participant_nodes = started.execution_plan.graph["metadata"]["participant_node_ids"]
    report_results = {
        participant_nodes["agent-coordinator"]: {
            "structured_output": {
                "status": "reported",
                "content": (
                    "昨天完成交付计划核对并确认关键里程碑，目前正在跟进联调环境准备；"
                    "今天会完成风险清单更新，暂时没有新增阻塞。"
                ),
                "evidenceRefs": ["task://delivery-plan"],
            },
        },
        participant_nodes["agent-research"]: {
            "structured_output": {
                "status": "reported",
                "content": (
                    "昨天完成竞品资料归档和用户访谈摘要，目前正在复核市场数据；"
                    "今天计划补齐结论部分，需要产品负责人确认目标用户范围。"
                ),
                "evidenceRefs": ["doc://research-summary"],
            },
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/api/tasks":
            submitted.update(json.loads(request.content))
            return httpx.Response(
                201,
                json={"task_ids": ["execution-standup-1"], "duplicate": False},
            )
        if request.method == "GET" and request.url.path == "/api/tasks/execution-standup-1":
            poll_count += 1
            completed_results = (
                {next(iter(report_results)): next(iter(report_results.values()))}
                if poll_count == 1
                else {
                    **report_results,
                    "synthesize": {
                        "structured_output": {
                            "summaryMarkdown": (
                                "【A 项目晨会汇总】\n"
                                "交付计划和调研工作均正常推进，今日重点是风险清单和调研结论。"
                            ),
                        },
                    },
                }
            )
            return httpx.Response(
                200,
                json={
                    "status": "running" if poll_count == 1 else "completed",
                    "state": {"results": completed_results},
                    "result": {"summary": "晨会汇总完成"},
                },
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    dispatcher = TaskExecutionDispatcher(
        integration_store=integration_store,
        dispatch_store=dispatch_store,
        config=TaskDispatcherConfig(
            auto_submit=True,
            retry_base_seconds=0,
            execution_poll_seconds=0,
        ),
        http_client=client,
        instance_id="scenario-integration-test",
    )

    assert await dispatcher.intake_once() == 1
    assert await dispatcher.process_once(0)
    planned = dispatch_store.list()[0]
    assert planned["status"] == "plan_ready"
    assert planned["plan"]["planner_meta"]["llm_called"] is False
    assert planned["plan"]["planning_strategy"] == "sop_compiled"

    assert await dispatcher.process_once(0)
    assert dispatch_store.list()[0]["status"] == "ready_to_submit"
    assert await dispatcher.process_once(0)
    queued = dispatch_store.list()[0]
    assert queued["status"] == "queued"
    assert queued["execution_id"] == "execution-standup-1"
    assert submitted["source"]["scenarioRunId"] == started.run.id
    submitted_graph = submitted["graphs"][0]
    assert len(submitted_graph["nodes"]) == len(started.run.participants) + 1

    im_messages = integration_store.list_outbox(channel="im", status="pending")
    assert len(im_messages) == len(started.run.participants)
    assert {
        item["payload"]["actor"]["id"] for item in im_messages
    } == {participant.member_id for participant in started.run.participants}
    assert all(item["payload"]["synthetic"] is True for item in im_messages)
    assert all(
        item["payload"]["source"] == "execution_status" for item in im_messages
    )
    assert all("收到，正在汇总" in item["payload"]["content"] for item in im_messages)

    assert await dispatcher.process_once(0)
    assert dispatch_store.list()[0]["status"] == "running"
    running_messages = integration_store.list_outbox(channel="im", status="pending")
    assert len(running_messages) == len(started.run.participants) + 1
    first_report = next(
        item
        for item in running_messages
        if item["payload"].get("source") == "execution_result"
    )
    assert first_report["payload"]["synthetic"] is False
    assert first_report["payload"]["agentGenerated"] is True
    assert first_report["payload"]["reportStatus"] == "reported"
    assert await dispatcher.process_once(0)
    assert dispatch_store.list()[0]["status"] == "completed"
    completed_messages = integration_store.list_outbox(channel="im", status="pending")
    assert len(completed_messages) == len(started.run.participants) * 2 + 1
    reports = [
        item
        for item in completed_messages
        if item["payload"].get("reportStatus") == "reported"
    ]
    summaries = [
        item
        for item in completed_messages
        if item["payload"].get("reportStatus") == "summary"
    ]
    assert len(reports) == len(started.run.participants)
    assert len(summaries) == 1
    assert "晨会汇总" in summaries[0]["payload"]["content"]
    assert not any(path.endswith("/task-decompositions") for _, path in calls)

    await client.aclose()
    dispatch_store.close()
    scenario_store.close()
    integration_store.close()


def test_dispatcher_executes_precompiled_scenario_graph(tmp_path: Path) -> None:
    asyncio.run(_dispatcher_executes_precompiled_scenario_graph(tmp_path))
