from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.orchestration_decomposition_service import OrchestrationDecompositionService
from gmagent.orchestration_evaluation_service import OrchestrationEvaluationService
from gmagent.storage import create_integration_store

os.environ.setdefault("GM_AGENT_ENVIRONMENT", "development")


def _make_app(
    tmp_path: Path,
    *,
    token: str = "",
    environment: str = "development",
) -> TestClient:
    os.environ["GM_AGENT_ORCHESTRATION_TOKEN"] = token
    os.environ["GM_AGENT_ENVIRONMENT"] = environment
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
    return TestClient(app)


def _payload() -> dict:
    return {
        "schemaVersion": "1.0",
        "event": {
            "schemaVersion": "1.0",
            "eventId": "auth-test-1",
            "eventType": "message.created",
            "conversation": {"id": "channel-1", "name": "测试"},
            "messageId": "post-1",
            "sender": {"id": "user-1", "displayName": "alice", "actorType": "human"},
            "content": {"text": "@gm 帮忙分析数据", "mentions": ["gm"]},
            "timestamp": "2026-08-04T10:00:00+08:00",
        },
        "recentMessages": [],
        "groupContext": "",
        "members": [],
        "routingHints": {
            "mentionRoute": "multi",
            "mentionedAgentIds": ["gm"],
            "groupIntentRecognitionPolicy": 0,
        },
    }


def test_non_orchestration_endpoint_no_token_ok(tmp_path):
    # Only orchestration endpoints require the token; service/info is open.
    client = _make_app(tmp_path, token="secret")
    resp = client.get("/api/v1/service/info")
    assert resp.status_code == 200


def test_no_token_rejected(tmp_path):
    client = _make_app(tmp_path, token="secret")
    resp = client.post("/api/v2/orchestration/intent-decisions", json=_payload())
    assert resp.status_code == 401


def test_wrong_token_rejected(tmp_path):
    client = _make_app(tmp_path, token="secret")
    resp = client.post(
        "/api/v2/orchestration/intent-decisions",
        json=_payload(),
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert resp.status_code == 401


def test_correct_token_allowed(tmp_path):
    client = _make_app(tmp_path, token="secret")
    resp = client.post(
        "/api/v2/orchestration/intent-decisions",
        json=_payload(),
        headers={"Authorization": "Bearer secret"},
    )
    assert resp.status_code == 200


def test_no_token_configured_legacy_open(tmp_path):
    # Development remains convenient for local integration tests.
    client = _make_app(tmp_path, token="")
    resp = client.post("/api/v2/orchestration/intent-decisions", json=_payload())
    assert resp.status_code == 200


def test_no_token_configured_production_fails_closed(tmp_path):
    try:
        client = _make_app(tmp_path, token="", environment="production")
        resp = client.post("/api/v2/orchestration/intent-decisions", json=_payload())
        assert resp.status_code == 503
    finally:
        os.environ["GM_AGENT_ENVIRONMENT"] = "development"
