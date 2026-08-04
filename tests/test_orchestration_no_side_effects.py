from __future__ import annotations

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
        "members": [],
        "routingHints": {
            "mentionRoute": "multi" if mentions else "none",
            "mentionedAgentIds": mentions or [],
        },
    }


def test_http_intent_social(tmp_path):
    _, client = _make_app(tmp_path)
    resp = client.post("/api/v1/orchestration/intent-evaluations", json=_intent_payload("收到，谢谢！"))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["needsAgentExecution"] is False


def test_http_intent_task(tmp_path):
    _, client = _make_app(tmp_path)
    resp = client.post(
        "/api/v1/orchestration/intent-evaluations",
        json=_intent_payload("@bot1 建个文档", mentions=["bot-1"]),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["needsAgentExecution"] is True


def test_http_no_outbox_written(tmp_path):
    app, client = _make_app(tmp_path)
    client.post(
        "/api/v1/orchestration/intent-evaluations",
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
