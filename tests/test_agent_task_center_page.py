from __future__ import annotations

from fastapi.testclient import TestClient

import server


def test_agent_task_center_page_and_assets_are_served() -> None:
    with TestClient(server.app) as client:
        page = client.get("/agent-tasks")
        script = client.get("/agent-tasks.js")
        graph_script = client.get("/state-map-panel.js")
        g6_bundle = client.get("/vendor/g6.bundle.js")
        styles = client.get("/agent-tasks.css")
        main_page = client.get("/")

    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store, max-age=0"
    assert "群聊意图空间 · GM Agent" in page.text
    assert 'id="groupList"' in page.text
    assert 'id="summaryCards"' in page.text
    assert 'id="taskList"' in page.text
    assert 'id="taskDetail"' in page.text
    assert 'id="stateMapCanvas"' in page.text
    assert 'id="stateMapAvatars"' in page.text
    assert 'id="stateMapPulseSummary"' in page.text
    assert 'id="graphScopeTabs"' in page.text
    assert 'id="graphLayoutSelect"' in page.text
    assert 'value="orbit">环状轨道' in page.text
    assert "内环 · 聚合意图" in page.text
    assert "外环 · 原始对话证据" in page.text
    assert 'src="/vendor/g6.bundle.js?v=5.1.1"' in page.text
    assert 'src="/agent-tasks.js?v=20260822-10"' in page.text

    assert script.status_code == 200
    assert 'fetchJson("/api/v1/groups")' in script.text
    assert "/api/task-dispatches?groupKey=" in script.text
    assert "effective_execution_commands" in script.text
    assert "suppressed_commands" in script.text
    assert "Dispatcher 已入库" in script.text
    assert "buildActivities" in script.text
    assert (
        'import { createStateMapPanel } from "./state-map-panel.js?v=20260822-10"'
        in script.text
    )

    assert graph_script.status_code == 200
    assert "/state-graph?" in graph_script.text
    assert "includeEvidence" in graph_script.text
    assert "mindmap" in graph_script.text
    assert 'type: "concentric"' in graph_script.text
    assert "setLayoutMode" in graph_script.text
    assert "orbitTier" in graph_script.text
    assert "orbitLayoutEdges" in graph_script.text
    assert 'node.kind !== "lane"' in graph_script.text
    assert "renderPresence" in graph_script.text
    assert "timelineSection" in graph_script.text
    assert g6_bundle.status_code == 200
    assert len(g6_bundle.content) > 1_000_000

    assert styles.status_code == 200
    assert ".task-center-shell" in styles.text
    assert ".task-list" in styles.text
    assert ".task-detail" in styles.text
    assert ".state-map-canvas" in styles.text
    assert ".state-map-presence" in styles.text
    assert ".intent-timeline" in styles.text
    assert ".graph-layout-picker" in styles.text
    assert '.state-map-stage[data-layout="orbit"]' in styles.text
    assert '.orbit-layer-label.evidence' in styles.text
    assert 'href="/agent-tasks"' in main_page.text
