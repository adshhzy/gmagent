from __future__ import annotations

from fastapi.testclient import TestClient

import server


def test_independent_chat_simulator_page_and_assets_are_served() -> None:
    with TestClient(server.app) as client:
        page = client.get("/chat-simulator")
        script = client.get("/chat-simulator.js")
        styles = client.get("/chat-simulator.css")
        main_page = client.get("/")

    assert page.status_code == 200
    assert "群聊模拟器 · GM Agent" in page.text
    assert 'id="conversationList"' in page.text
    assert 'id="messageTimeline"' in page.text
    assert 'id="memberList"' in page.text
    assert 'id="runtimeMetrics"' in page.text
    assert 'id="toggleContextBtn"' in page.text
    assert 'id="runModeSelect"' in page.text
    assert 'id="replyContext"' in page.text
    assert 'id="clearReplyContextBtn"' in page.text
    assert 'src="/chat-simulator.js?v=20260920-card-confirmation"' in page.text
    assert 'href="/chat-simulator.css?v=20260911-member-editor"' in page.text
    assert page.headers["cache-control"] == "no-store, max-age=0"
    assert 'id="agentTaskCenterHeaderLink"' in page.text
    assert 'id="agentTaskCenterRailLink"' in page.text

    assert script.status_code == 200
    assert "/api/presets?source=regular" in script.text
    assert "/api/preset-messages?" in script.text
    assert "/api/scenario-context" in script.text
    assert "/api/messages" in script.text
    assert "/api/v1/groups" in script.text
    assert (
        "/api/v1/outbox?channel=im&status=&limit=500&groupKey="
        in script.text
    )
    assert "encodeURIComponent(groupKey)" in script.text
    assert "gm-chat-simulator" in script.text
    assert "requestedGroupKey" in script.text
    assert "/agent-tasks?groupKey=" in script.text
    assert "scopedUrl" in script.text
    assert "runPresetToEnd" in script.text
    assert "postScriptMessageWithRetry" in script.text
    assert "runPresetAsAsyncQueue" in script.text
    assert '"/api/v1/im/events"' in script.text
    assert "/api/v1/special-scenarios/group-formation/events?fallbackToCore=true" in script.text
    assert "/api/v1/special-scenarios/group-formation/receipts?groupKey=" in script.text
    assert "/stream" in script.text
    assert "restoreServerFormationReceipts" in script.text
    assert "isLikelyFormationMessage" in script.text
    assert "buildManualAsyncEventPayload" in script.text
    assert "registerPendingFormationReceipt" in script.text
    assert "monitorFormationReceipt" in script.text
    assert "restorePendingFormationReceipts" in script.text
    assert "FORMATION_RECEIPT_STORAGE_KEY" in script.text
    assert "建群请求已受理，正在后台整理成员方案" in script.text
    assert "participantDraftCardHtml" in script.text
    assert "完成后会自动更新方案卡片" in script.text
    assert "restoreLoadedPresetFromRuntime" in script.text
    assert "findCommittedScriptMessage" in script.text
    assert "从失败处继续" in script.text
    assert "renderGroupContext" in script.text
    assert "renderGmContext" in script.text
    assert "mergeMessagesForTimeline" in script.text
    assert "messageAutoFollow" in script.text
    assert "captureMessageScrollAnchor" in script.text
    assert "scheduleMessageTimelinePosition" in script.text
    assert "appendOptimisticMessage" in script.text
    assert "reconcileOptimisticMessages" in script.text
    assert "reconcileMessageRows" in script.text
    assert "if (current) current.replaceWith(row)" in script.text
    assert "feed.insertBefore(row, cursor)" in script.text
    normalized_script = script.text.replace("\r\n", "\n")
    assert "await refreshOutbox();\n    renderModelSelect();" in normalized_script
    assert "await adoptMessageResponseSnapshot(response);" in script.text
    assert "appState.snapshot?.group?.groupKey || appState.groupKey" in script.text
    assert "outer runtime group envelope" in script.text
    assert "transient relay/API failure must not retract GM messages" in script.text
    assert 'data-message-key=' in script.text
    assert "scrollTop = elements.messageTimeline.scrollHeight" not in script.text
    assert "planning_error || task.objective" in script.text
    assert "recordedProviderCallCount(call)" in script.text
    assert "provider_call_count || call.attempt_count" not in script.text
    assert "hydrateGroupWorkflowArtifacts" in script.text
    assert "formationSessionCardHtml" in script.text
    assert "provisioningPlanCardHtml" in script.text
    assert 'data-formation-action="select"' in script.text
    assert 'data-formation-action="enter"' in script.text
    assert '"更多方案"' in script.text
    assert '"更多 Agent"' in script.text
    assert '"换一批"' in script.text
    assert '"确认建群"' in script.text
    assert "/api/v1/group-formations/" in script.text
    assert "/api/v1/group-provisioning-plans/" in script.text
    assert "replyToMessageId: (" in script.text

    assert styles.status_code == 200
    assert ".im-app" in styles.text
    assert ".conversation-sidebar" in styles.text
    assert "overflow-y: scroll" in styles.text
    assert "scrollbar-gutter: stable" in styles.text
    assert ".conversation-list::-webkit-scrollbar" in styles.text
    assert ".message-bubble" in styles.text
    assert ".formation-card" in styles.text
    assert ".formation-team-list" in styles.text
    assert ".provisioning-progress" in styles.text
    assert ".composer-reply" in styles.text
    assert ".context-sidebar" in styles.text

    assert main_page.status_code == 200
    assert 'href="/chat-simulator"' in main_page.text
    assert 'href="/agent-tasks"' in main_page.text
