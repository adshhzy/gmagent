"""Core + authenticated integration-router contract, without importing server."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import ContextProvider, GMAgentCoreService
from gmagent.integration_schema import IMMessageEvent
from test_group_formation_participants import MEMBERS


def event(index, text):
    return IMMessageEvent.model_validate({
        "eventId": f"people-e-{index}", "tenantId": "people-test", "platform": "gm-chat-simulator",
        "conversation": {"id": "people-source"}, "messageId": f"people-m-{index}",
        "sender": {"id":"owner", "displayName":"梁清", "actorType":"human"},
        "content": {"text":text}, "members": list(MEMBERS),
        "timestamp": f"2026-09-09T14:00:{index:02d}+08:00", "forceMock":True,
    })


def core_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_PARTICIPANT_FORMATION_ENABLED", "true")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "true")
    monkeypatch.setenv("GM_TASK_GRAPH_DIR", str(tmp_path / "graphs"))
    monkeypatch.setenv("GM_TASK_GRAPH_S3_BUCKET", "")
    monkeypatch.setenv("GM_AGENT_DECISION_LOG", "")
    return GMAgentCoreService(db_path=tmp_path / "core.sqlite3", context_provider=ContextProvider())


def test_human_vertical_slice_outbox_and_new_group(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        first = await core.ingest_group_formation_event(event(1, "帮我建一个销售复盘群，分析销售数据并撰写报告"))
        assert first["handled"] is True
        draft = first["analysis"]["groupDraft"]
        assert draft["status"] == "needs_input"
        assert "groupFormation" not in first["analysis"]
        runtime = core.get_runtime(first["group"]["groupKey"])
        with patch.object(runtime.engine, "ingest_message", side_effect=AssertionError("must bypass intent")):
            added = await core.ingest_group_formation_event(event(2, "拉韩舟、何嘉进群"))
            assert added["analysis"]["groupDraft"]["status"] == "ready"
            assert added["analysis"]["groupDraft"]["id"] == draft["id"]
            assert added["analysis"]["groupDraft"]["purpose"] == draft["purpose"]
            assert added["analysis"]["groupDraft"]["revision"] > draft["revision"]
            created = await core.ingest_group_formation_event(event(3, "确认建群"))
        final = created["analysis"]["groupDraft"]
        assert final["status"] == "created" and final["groupKey"]
        result = core.get_runtime(final["groupKey"])
        assert len(result.group_members) == 3
        assert all(p["actor_type"] == "human" for p in result.group_members)
        assert result.metadata["provisioningMode"] == "mock"
        assert result.engine.store.messages == []
        outbox = core.store.list_outbox(group_key=runtime.group_key)
        assert any(item["payload"].get("groupDraft", {}).get("status") == "created" for item in outbox)
        # A subsequent confirmation cannot reset a group roster or make another.
        again = await core.ingest_group_formation_event(event(4, "确认建群"))
        assert again["analysis"]["groupDraft"]["groupKey"] == final["groupKey"]
    asyncio.run(run())


def test_standalone_http_endpoint_works_without_generic_intent(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("GM_AGENT_ORCHESTRATION_TOKEN", "test-token")
    app = FastAPI()
    app.include_router(create_integration_router(core))
    with TestClient(app) as client:
        url = "/api/v1/special-scenarios/group-formation/events?wait=true"
        payload = event(1, "拉韩舟、何嘉建一个销售群").model_dump(by_alias=True)
        assert client.post(url, json=payload).status_code == 401
        result = client.post(url, json=payload, headers={"Authorization":"Bearer test-token"})
        assert result.status_code == 200, result.text
        assert result.json()["analysis"]["groupDraft"]["status"] == "ready"


@pytest.mark.parametrize("text", [
    "帮我建个Agent协作群",
    "帮我建一个Agent群，分析销售数据并撰写报告",
    "帮我建一个机器人协作群",
])
def test_agent_start_uses_unified_draft_and_can_add_humans(tmp_path, monkeypatch, text):
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        result = await core.ingest_group_formation_event(event(1, text))
        draft = result["analysis"]["groupDraft"]
        assert draft["agentPolicy"] == "requested"
        assert draft["agentRecommendation"]["recommendations"]
        assert "groupFormation" not in result["analysis"]
        runtime = core.get_runtime(result["group"]["groupKey"])
        with patch.object(runtime.engine, "ingest_message", side_effect=AssertionError("must bypass intent")):
            added = await core.ingest_group_formation_event(event(2, "拉上韩舟"))
            updated = added["analysis"]["groupDraft"]
            assert updated["id"] == draft["id"]
            assert updated["purpose"] == draft["purpose"]
            assert updated["displayName"] == draft["displayName"]
            assert {p["directoryId"] for p in updated["participants"]} == {"owner", "supply"}
            assert updated["agentRecommendation"] == draft["agentRecommendation"]
            selected = await core.ingest_group_formation_event(event(3, "选择第1个Agent方案"))
            assert selected["analysis"]["groupDraft"]["selectedAgentIds"]
            assert selected["analysis"]["groupDraft"]["id"] == draft["id"]
        outbox = core.store.list_outbox(group_key=runtime.group_key)
        assert len(outbox) >= 3
        cards = [item["payload"]["groupDraft"] for item in outbox if item["payload"].get("groupDraft")]
        assert len(cards) == 3  # Async acceptance messages need not carry a card.
        assert all(card["id"] == draft["id"] for card in cards)
        assert not any(item["payload"].get("groupFormationSession") for item in outbox)
    asyncio.run(run())


@pytest.mark.parametrize("new_text", ["拉韩舟、何嘉建一个销售群", "帮我建个Agent协作群"])
def test_new_draft_takes_ownership_from_old_agent_session(tmp_path, monkeypatch, new_text):
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        # Seed a genuinely pre-upgrade session; new natural-language requests
        # must no longer be used as a back door into the legacy implementation.
        module = core.special_scenario_gateway.registry.get("collaboration.group_formation")
        with patch.object(module, "participant_service", None):
            old = await core.ingest_group_formation_event(event(1, "帮我建一个Agent群，分析销售数据并撰写报告"))
        agent_id = old["analysis"]["groupFormation"]["id"]
        human = await core.ingest_group_formation_event(event(2, new_text))
        draft = human["analysis"]["groupDraft"]
        assert draft["precedingAgentSessionId"] == agent_id
        updated = await core.ingest_group_formation_event(event(3, "拉上韩舟"))
        assert updated["analysis"]["groupDraft"]["id"] == draft["id"]
        assert "supply" in {p["directoryId"] for p in updated["analysis"]["groupDraft"]["participants"]}
    asyncio.run(run())


def test_semantic_only_start_never_creates_legacy_session(tmp_path, monkeypatch):
    from gmagent.group_formation.participants import ParticipantEdit
    core = core_fixture(tmp_path, monkeypatch)
    service = core.participant_formation_service
    text = "帮我攒个智能体小组，一起分析销售数据"
    edit = ParticipantEdit(action="start", purpose="分析销售数据", agent_policy="requested", refresh_agents=True)
    async def run():
        with patch.object(service, "interpret", AsyncMock(return_value=(edit, "llm_ops"))) as parser, \
                patch.object(core.group_formation_service, "create_session_async", side_effect=AssertionError("legacy entry")), \
                patch.object(core.group_formation_service, "prepare_session_async", side_effect=AssertionError("legacy parser")):
            first = await core.ingest_group_formation_event(event(1, text))
        parser.assert_awaited_once()
        draft = first["analysis"]["groupDraft"]
        assert draft["purpose"] == "分析销售数据" and draft["agentRecommendation"]
        assert "groupFormation" not in first["analysis"]
        added = await core.ingest_group_formation_event(event(2, "拉上韩舟"))
        assert added["analysis"]["groupDraft"]["id"] == draft["id"]
        assert "supply" in {p["directoryId"] for p in added["analysis"]["groupDraft"]["participants"]}
    asyncio.run(run())


@pytest.mark.parametrize("decision", ["ignore", "clarify"])
def test_semantic_initial_abstention_does_not_fall_back_to_legacy(tmp_path, monkeypatch, decision):
    from gmagent.group_formation.participants import ParticipantEdit
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        with patch.object(core.participant_formation_service, "interpret",
                          AsyncMock(return_value=(ParticipantEdit(action=decision), "llm_ops"))), \
                patch.object(core.group_formation_service, "prepare_session_async", side_effect=AssertionError("legacy parser")):
            result = await core.ingest_group_formation_event(event(1, "聊聊智能体小组的协作方式"))
        assert "groupFormation" not in result.get("analysis", {}) and "groupDraft" not in result.get("analysis", {})
        assert result["handled"] is (decision == "clarify")
    asyncio.run(run())
