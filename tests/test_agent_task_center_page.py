from __future__ import annotations

import re

from fastapi.testclient import TestClient

import server


def test_agent_task_center_page_and_assets_are_served() -> None:
    with TestClient(server.app) as client:
        page = client.get("/agent-tasks")
        script = client.get("/agent-tasks.js")
        graph_script = client.get("/state-map-panel.js")
        layout_script = client.get("/workstream-layout.js")
        brief_script = client.get("/workstream-brief.js")
        reading_script = client.get("/group-reading.js?v=20260914-1")
        perspective_script = client.get("/reading-perspective.js?v=20260914-2")
        changes_script = client.get("/business-changes.js")
        splitter_script = client.get("/map-split-pane.js?v=20260911-4")
        history_script = client.get("/business-history-loader.js?v=20260911-4")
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
    assert 'id="workstreamFocusSelect"' in page.text
    assert 'id="groupReading"' in page.text
    assert 'id="evidenceLevel"' in page.text
    assert reading_script.status_code == 200
    assert "layerEvidence" in reading_script.text
    assert perspective_script.status_code == 200
    assert "impactSectionHtml" in perspective_script.text
    assert 'id="readingMember"' in page.text
    assert 'id="personalView"' in page.text
    assert 'id="stateMapSyncStatus"' in page.text
    assert 'id="toggleMapDetailBtn"' in page.text
    auto_refresh = re.search(r'<input\b[^>]*\bid="autoRefresh"[^>]*>', page.text)
    assert auto_refresh is not None
    assert not re.search(r"\bchecked\b", auto_refresh.group())
    assert 'id="refreshBtn"' in page.text
    splitter = re.search(r'<[^>]+\bid="stateMapSplitter"[^>]*>', page.text)
    assert splitter is not None
    assert 'role="separator"' in splitter.group()
    assert 'tabindex="0"' in splitter.group()
    assert 'aria-controls="stateMapStage stateMapDetail"' in splitter.group()
    assert 'value="orbit">环状轨道' in page.text
    assert "内环 · 聚合意图" in page.text
    assert "外环 · 原始对话证据" in page.text
    assert 'src="/vendor/g6.bundle.js?v=5.1.1-cards-3"' in page.text
    assert 'src="/agent-tasks.js?v=20260911-4"' in page.text

    assert script.status_code == 200
    assert 'fetchJson("/api/v1/groups")' in script.text
    assert "/api/task-dispatches?groupKey=" in script.text
    assert "effective_execution_commands" in script.text
    assert "suppressed_commands" in script.text
    assert "Dispatcher 已入库" in script.text
    assert "buildActivities" in script.text
    assert (
        'import { createStateMapPanel } from "./state-map-panel.js?v=20260911-4"'
        in script.text
    )

    assert graph_script.status_code == 200
    assert "/state-graph?" in graph_script.text
    assert "includeEvidence" in graph_script.text
    assert "mindmap" in graph_script.text
    assert 'representation: "workstreams"' in graph_script.text
    assert "buildWorkstreamOrbit" in graph_script.text
    assert "evidenceSection" in graph_script.text
    assert "stateAxesSection" in graph_script.text
    assert "runtimeProblem(payload.runtime, expectedSourceId)" in graph_script.text
    assert "markStale" in graph_script.text
    assert "setLayoutMode" in graph_script.text
    assert "orbitLayoutEdges" in graph_script.text
    assert 'node.kind !== "lane"' in graph_script.text
    assert "renderPresence" in graph_script.text
    assert "timelineSection" in graph_script.text
    assert './map-split-pane.js?v=20260911-4' in graph_script.text
    assert history_script.status_code == 200
    assert 'historyMode: "deferred"' in graph_script.text
    assert layout_script.status_code == 200
    assert brief_script.status_code == 200
    assert changes_script.status_code == 200
    assert "createBusinessReadTracker" in changes_script.text
    assert splitter_script.status_code == 200
    assert "buildWorkstreamBrief" in brief_script.text
    assert "workstreamFocusIds" in layout_script.text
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
