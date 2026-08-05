from __future__ import annotations

from fastapi.testclient import TestClient

import server


def test_agent_task_center_page_and_assets_are_served() -> None:
    with TestClient(server.app) as client:
        page = client.get("/agent-tasks")
        script = client.get("/agent-tasks.js")
        styles = client.get("/agent-tasks.css")
        main_page = client.get("/")

    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store, max-age=0"
    assert "Agent 任务中心 · GM Agent" in page.text
    assert 'id="groupList"' in page.text
    assert 'id="summaryCards"' in page.text
    assert 'id="taskList"' in page.text
    assert 'id="taskDetail"' in page.text
    assert 'src="/agent-tasks.js?v=20260804-2"' in page.text

    assert script.status_code == 200
    assert 'fetchJson("/api/v1/groups")' in script.text
    assert "/api/task-dispatches?groupKey=" in script.text
    assert "effective_execution_commands" in script.text
    assert "suppressed_commands" in script.text
    assert "Dispatcher 已入库" in script.text
    assert "buildActivities" in script.text

    assert styles.status_code == 200
    assert ".task-center-shell" in styles.text
    assert ".task-list" in styles.text
    assert ".task-detail" in styles.text
    assert 'href="/agent-tasks"' in main_page.text
