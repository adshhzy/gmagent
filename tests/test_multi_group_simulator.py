from __future__ import annotations

from fastapi.testclient import TestClient

import server


def test_multi_group_simulator_page_and_assets_are_served() -> None:
    with TestClient(server.app) as client:
        page = client.get("/multi-group")
        script = client.get("/multi-group.js")
        styles = client.get("/multi-group.css")

    assert page.status_code == 200
    assert "多群并发模拟器" in page.text
    assert 'id="groupGrid"' in page.text
    assert 'id="metricRealLlm"' in page.text
    assert 'id="llmOverview"' in page.text
    assert 'id="historyNotice"' in page.text
    assert 'src="/multi-group.js"' in page.text
    assert script.status_code == 200
    assert "pollUntilTerminal" in script.text
    assert "providerAttemptCount" in script.text
    assert "restoreLatestRun" in script.text
    assert "成功 · 结构化工具调用" in script.text
    assert "查看完整结构化结果 JSON" in script.text
    assert "当前意图状态" in script.text
    assert styles.status_code == 200
    assert ".group-grid" in styles.text
    assert ".llm-call-table" in styles.text
    assert ".history-notice" in styles.text


def test_service_info_exposes_local_worker_observability() -> None:
    with TestClient(server.app) as client:
        info = client.get("/api/v1/service/info")
        health = client.get("/healthz")

    assert info.status_code == 200
    assert info.json()["localWorkerCount"] >= 0
    assert isinstance(info.json()["debounceMs"], int)
    assert health.status_code == 200
    assert "localWorkerCount" in health.json()["asyncProcessing"]


def test_main_simulator_renders_im_outbox_as_agent_messages() -> None:
    with TestClient(server.app) as client:
        page = client.get("/")
        script = client.get("/app.js")
        styles = client.get("/styles.css")

    assert page.status_code == 200
    assert 'id="imFeedSummary"' in page.text
    assert script.status_code == 200
    assert "/api/v1/outbox?channel=im&status=&limit=500" in script.text
    assert "imOutboxMessage" in script.text
    assert "待 IM 投递" in script.text
    assert "IM 消息 ID" in script.text
    assert "representedInteractionIds" in script.text
    assert "compareImMessages" in script.text
    assert styles.status_code == 200
    assert ".im-feed-summary" in styles.text
    assert ".message.gm-private" in styles.text
    assert ".message.gm-escalation" in styles.text
