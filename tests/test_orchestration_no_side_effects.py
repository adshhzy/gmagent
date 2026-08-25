from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.orchestration_decomposition_service import OrchestrationDecompositionService
from gmagent.orchestration_evaluation_service import OrchestrationEvaluationService
from gmagent.storage import create_integration_store

# Disable runtime policy restrictions so mock is allowed in tests.
os.environ.setdefault("GM_AGENT_ENVIRONMENT", "development")


def _make_app(tmp_path: Path) -> tuple[FastAPI, TestClient]:
    store = create_integration_store(sqlite_path=str(tmp_path / "state.db"))
    core = GMAgentCoreService(store=store, default_group_members=[])
    app = FastAPI()
    app.include_router(
        create_integration_router(
            core,
            processing_service=None,
            orchestration_evaluation=OrchestrationEvaluationService(force_mock=True),
            orchestration_decomposition=OrchestrationDecompositionService(),
        )
    )
    return app, TestClient(app)


def _intent_payload(text: str, mentions: list[str] | None = None) -> dict:
    mentioned = mentions or []
    return {
        "schemaVersion": "1.0",
        "event": {
            "schemaVersion": "1.0",
            "eventId": "evt-http-1",
            "eventType": "message.created",
            "conversation": {"id": "channel-1", "name": "测试"},
            "messageId": "post-1",
            "sender": {"id": "user-1", "displayName": "alice", "actorType": "human"},
            "content": {"text": text, "mentions": mentions or []},
            "timestamp": "2026-08-04T10:00:00+08:00",
        },
        "recentMessages": [],
        "groupContext": "",
        "members": [
            {
                "id": agent_id,
                "displayName": agent_id,
                "actorType": "agent",
                "metadata": {"enabled": True},
            }
            for agent_id in mentioned
        ],
        "routingHints": {
            "mentionRoute": (
                "single" if len(mentioned) == 1 else "multi" if mentioned else "none"
            ),
            "mentionedAgentIds": mentioned,
            "addressingMode": "agent" if mentioned else "none",
        },
    }


def test_http_intent_social(tmp_path):
    _, client = _make_app(tmp_path)
    resp = client.post("/api/v2/orchestration/intent-decisions", json=_intent_payload("收到，谢谢！"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["action"] == "skip"
    assert body["policy"]["executionAction"] == "skip"


def test_http_v2_intent_decision_route_is_reachable(tmp_path):
    _, client = _make_app(tmp_path)
    resp = client.post(
        "/api/v2/orchestration/intent-decisions",
        json=_intent_payload("收到，谢谢！"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["schemaVersion"] == "2.0"
    assert resp.json()["action"] == "skip"


def test_http_special_scenario_receives_top_level_channel_members(tmp_path, monkeypatch):
    # This assertion is deliberately performed through the public HTTP
    # contract: callers put the current-channel directory at top-level
    # `members`, while special-scenario modules read IMMessageEvent.members.
    seen = []

    async def capture(self, event, *, external_context=None):
        seen.extend(item.id for item in event.members)
        return None

    monkeypatch.setattr(GMAgentCoreService, "dispatch_special_scenario", capture)
    _, client = _make_app(tmp_path)
    payload = _intent_payload("收到，谢谢！")
    payload["members"] = [
        {
            "id": "channel-agent-1",
            "displayName": "Channel Agent",
            "actorType": "agent",
            "metadata": {"enabled": True},
        }
    ]
    resp = client.post("/api/v2/orchestration/intent-decisions", json=payload)
    assert resp.status_code == 200, resp.text
    assert seen == ["channel-agent-1"]


def test_http_intent_task(tmp_path):
    _, client = _make_app(tmp_path)
    resp = client.post(
        "/api/v2/orchestration/intent-decisions",
        json=_intent_payload("@bot1 建个文档", mentions=["bot-1"]),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["action"] == "execute_agent"
    assert resp.json()["policy"]["executionAction"] == "execute"


def test_http_generic_agent_vocative_task(tmp_path):
    _, client = _make_app(tmp_path)
    payload = _intent_payload(
        "agent, 看看大家SCREENV1相关的项目讨论提到哪些要求，"
        "帮忙总结输出到文档电子屏SCREENV1.txt里"
    )
    payload["routingHints"]["noMentionSchedulingEnabled"] = True
    payload["members"] = [
        {
            "id": "bot-1",
            "displayName": "项目助手",
            "actorType": "agent",
            "metadata": {
                "capabilities": [
                    {"id": "general_execution", "name": "通用 Agent 任务执行"}
                ],
                "execution": {
                    "backend": "multica_job",
                    "agent_key": "bot-1",
                },
            },
        }
    ]
    resp = client.post("/api/v2/orchestration/intent-decisions", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["action"] == "execute_agent"
    assert body["policy"]["executionAction"] == "execute"
    assert body["policy"]["reasonCodes"] == ["mock_explicit_execution_request"]


def test_http_no_outbox_written(tmp_path):
    app, client = _make_app(tmp_path)
    client.post(
        "/api/v2/orchestration/intent-decisions",
        json=_intent_payload("@bot1 建个文档", mentions=["bot-1"]),
    )
    # The persistent store attached to the app must have zero outbox rows.
    store = create_integration_store(sqlite_path=str(tmp_path / "state.db"))
    assert len(store.list_outbox()) == 0


def test_http_decomposition(tmp_path):
    _, client = _make_app(tmp_path)
    payload = {
        "schemaVersion": "1.0",
        "task": {
            "title": "分析数据并生成报告",
            "objective": "完成数据分析并生成中文报告",
            "deliverable": "报告文件",
        },
        "members": [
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
        "context": {"group_key": "http-test", "force_mock": True},
    }
    resp = client.post("/api/v1/orchestration/task-decompositions", json=payload)
    assert resp.status_code == 200, resp.text
    assert resp.json()["graph"]["nodes"]


def test_orchestration_endpoints_emit_correlated_input_output_and_stages(tmp_path, monkeypatch):
    log_path = tmp_path / "orchestration.jsonl"
    monkeypatch.setenv("GM_AGENT_DECISION_LOG", str(log_path))
    monkeypatch.setenv("GM_AGENT_LOG_PAYLOAD_MODE", "full")
    _, client = _make_app(tmp_path)

    intent = _intent_payload("ok")
    intent["event"]["traceId"] = "trace-log-test"
    intent_response = client.post("/api/v2/orchestration/intent-decisions", json=intent)
    assert intent_response.status_code == 200

    decomposition = {
        "schemaVersion": "1.0",
        "task": {"title": "Prepare a test report", "objective": "Create a concise report"},
        "members": [{
            "id": "bot-1",
            "displayName": "Test Agent",
            "actorType": "agent",
            "metadata": {
                "capabilities": [{"id": "report", "name": "report"}],
                "execution": {"backend": "multica_job", "agent_key": "bot-1"},
            },
        }],
        "context": {
            "group_key": "channel-1",
            "force_mock": True,
            "trace_id": "trace-log-test",
            "event_id": "evt-http-1",
            "post_id": "post-1",
            "channel_id": "channel-1",
        },
    }
    decomposition_response = client.post(
        "/api/v1/orchestration/task-decompositions",
        json=decomposition,
    )
    assert decomposition_response.status_code == 200

    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    events = {record["event"] for record in records}
    assert {
        "gmagent.intent.request",
        "gmagent.intent.prefilter",
        "gmagent.intent.route",
        "gmagent.intent.execution_decision",
        "gmagent.intent.policy_decision",
        "gmagent.intent.final_decision",
        "gmagent.decomposition.request",
        "gmagent.decomposition.planning_config",
        "gmagent.decomposition.graph",
        "gmagent.decomposition.assignments",
        "gmagent.decomposition.validation",
        "gmagent.decomposition.response",
    } <= events
    assert all(record.get("trace_id") == "trace-log-test" for record in records)
    assert next(record for record in records if record["event"] == "gmagent.intent.request")["input"]
    assert next(record for record in records if record["event"] == "gmagent.decomposition.response")["output"]
