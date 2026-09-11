"""Replay the simulator's interrupted formation flow in a temporary host.

This imports the Core, never server.py. All model results are controlled test
inputs, ordinary intent fallback is forced mock, and provisioning is local Mock.
"""
from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from gmagent.core_service import ContextProvider, GMAgentCoreService
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "帮我建一个 Agent 群，分析销售数据并撰写复盘报告，不要联网，最多四位，预算50元。"
REQUIRED = {"data_analysis", "content_writing", "report_generation"}


class ControlledFormationInterpreter:
    minimum_confidence = .72

    def __init__(self) -> None:
        self.initial_calls: list[str] = []
        self.feedback_calls: list[str] = []

    async def interpret_request(self, *, text: str, **kwargs: Any):
        self.initial_calls.append(text)
        return LLMGroupFormationAnalysis(
            decision="start_group_formation", confidence=.98, goal=PURPOSE,
            required_capability_ids=sorted(REQUIRED), optional_capability_ids=[],
        ), {"provider": "mock", "model": "controlled-fixture", "usedMock": True, "llm_called": False}

    async def interpret_feedback(self, *, text: str, **kwargs: Any):
        self.feedback_calls.append(text)
        raise AssertionError("Exact numeric edits, explanations and navigation must not require a model")


def _core(path: Path, interpreter: ControlledFormationInterpreter) -> GMAgentCoreService:
    store = IntegrationStore(path)
    formation = GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store, interpreter,
    )
    return GMAgentCoreService(
        store=store, group_formation_service=formation, context_provider=ContextProvider(),
        background_group_provisioning=False,
    )


def _event(index: int, text: str, *, reply_to: str | None = None) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": f"demo-event-{index}", "tenantId": "formation-demo-test",
        "platform": "gm-chat-simulator", "conversation": {"id": "sales-review-demo"},
        "messageId": f"demo-message-{index}",
        "sender": {"id": "support-mike", "displayName": "Support-Mike", "actorType": "human"},
        "content": {"text": text, "replyToMessageId": reply_to},
        "members": [{"id": "support-mike", "displayName": "Support-Mike", "actorType": "human"}],
        "timestamp": f"2026-09-09T10:00:{index:02d}+08:00", "forceMock": True,
    })


def _formation(response: dict[str, Any], session_id: str, max_agents: int) -> dict[str, Any]:
    assert response["handled"] is True
    result = response["analysis"]["groupFormation"]
    assert result["id"] == session_id
    assert REQUIRED <= {item["id"] for item in result["brief"]["requiredCapabilities"]}
    assert result["brief"]["constraints"]["minAgents"] == 1
    assert result["brief"]["constraints"]["maxAgents"] == max_agents
    assert result["brief"]["constraints"]["maxEstimatedCost"] == 50
    assert result["brief"]["constraints"]["networkAccess"] == "forbidden"
    teams = result["currentRecommendation"]["recommendations"]
    assert teams
    assert all(1 <= len(team["agents"]) <= max_agents for team in teams)
    assert all(team["requiredCoverage"] == 1 for team in teams)
    return result


def _deny_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("Demo flow tests must not access a model, IM or other network service")


def _local_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "1")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_TASK_GRAPH_DIR", str(tmp_path / "task-graphs"))
    monkeypatch.setenv("GM_TASK_GRAPH_S3_BUCKET", "")
    monkeypatch.setenv("GM_AGENT_DECISION_LOG", "")


def test_demo_weather_interruption_preserves_formation_and_requires_explicit_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_policy(monkeypatch, tmp_path)
    interpreter = ControlledFormationInterpreter()
    core = _core(tmp_path / "demo-flow.sqlite3", interpreter)

    async def run() -> None:
        # Install after asyncio initializes its Windows wakeup socket.
        monkeypatch.setattr(socket.socket, "connect", _deny_network)
        initial_response = await core.ingest_group_formation_event(_event(1, PURPOSE))
        session_id = initial_response["analysis"]["groupFormation"]["id"]
        initial = _formation(initial_response, session_id, 4)
        assert len(interpreter.initial_calls) == 1
        changed = _formation(await core.ingest_group_formation_event(
            _event(2, "人数上限调整为 3 位。", reply_to="demo-message-1"),
        ), session_id, 3)
        assert changed["revision"] > initial["revision"]
        before_weather = core.group_formation_service.get_session(session_id).model_dump()

        runtime = core.get_runtime(initial_response["group"]["groupKey"])
        with patch.object(runtime.engine, "ingest_message", wraps=runtime.engine.ingest_message) as generic:
            weather = await core.ingest_group_formation_event(
                _event(3, "今天天气如何？"), fallback_to_core=True,
            )
            assert generic.await_count == 1
        assert "groupFormation" not in weather.get("analysis", {})
        assert weather["analysis"]["routing"]["route"] != "group_formation"
        assert core.group_formation_service.get_session(session_id).model_dump() == before_weather

        for index, value, text in (
            (4, 2, "人数上限调整为2 位。"), (5, 4, "人数上限调整为4 位。"),
        ):
            changed = _formation(await core.ingest_group_formation_event(_event(index, text)), session_id, value)
            assert core.group_provisioning_service.get_plan_for_session(session_id) is None
        before_readonly = core.group_formation_service.get_session(session_id).model_dump()
        resumed = _formation(await core.ingest_group_formation_event(_event(6, "返回建群流程")), session_id, 4)
        assert resumed["revision"] == changed["revision"]
        assert resumed["recommendationRevision"] == changed["recommendationRevision"]
        explanation = await core.ingest_group_formation_event(_event(7, "为什么推荐这些 Agent？"))
        _formation(explanation, session_id, 4)
        assert explanation["analysis"]["groupFormationDialogue"]["kind"] == "explanation"
        assert core.group_formation_service.get_session(session_id).model_dump() == before_readonly
        assert core.group_provisioning_service.get_plan_for_session(session_id) is None

        selected_response = await core.ingest_group_formation_event(
            _event(8, "选第一个方案", reply_to="demo-message-1"),
        )
        selected = _formation(selected_response, session_id, 4)
        assert selected["status"] == "selected"
        assert selected["selectedRecommendationId"] == selected["currentRecommendation"]["recommendations"][0]["id"]
        assert core.group_provisioning_service.get_plan_for_session(session_id) is None
        for index, text in ((9, "继续"), (10, "好的"), (11, "A")):
            ack = await core.ingest_group_formation_event(_event(index, text))
            assert ack["handled"] is False
            assert core.group_provisioning_service.get_plan_for_session(session_id) is None
        after_ack = core.group_formation_service.get_session(session_id)
        assert after_ack.revision == selected["revision"]
        assert after_ack.selected_recommendation_id == selected["selectedRecommendationId"]

        confirm = await core.ingest_group_formation_event(
            _event(12, "确认建群", reply_to="demo-message-1"),
        )
        plan = confirm["analysis"]["groupProvisioning"]
        assert plan["sessionId"] == session_id
        assert plan["status"] == "active"
        assert plan["adapterMode"] == "mock"
        assert plan["highRisk"] is False
        assert plan["externalGroupId"].startswith("mockgrp_")
        assert plan["selectedAgentIds"] == selected["selectedAgentIds"]
        created = core.get_runtime(plan["groupKey"])
        assert created.platform == "gm-chat-simulator"
        assert created.metadata["provisioningMode"] == "mock"
        assert created.metadata["formationSessionId"] == session_id
        assert interpreter.feedback_calls == []

    try:
        asyncio.run(run())
    finally:
        core.store.close()


def test_demo_rejoin_survives_core_restart_using_only_the_isolated_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_policy(monkeypatch, tmp_path)
    path = tmp_path / "restart-flow.sqlite3"
    first_interpreter = ControlledFormationInterpreter()
    first = _core(path, first_interpreter)

    async def before_restart():
        monkeypatch.setattr(socket.socket, "connect", _deny_network)
        initial = await first.ingest_group_formation_event(_event(1, PURPOSE))
        session_id = initial["analysis"]["groupFormation"]["id"]
        changed = _formation(await first.ingest_group_formation_event(
            _event(2, "人数上限调整为 3 位。"),
        ), session_id, 3)
        assert (await first.ingest_group_formation_event(_event(3, "今天天气如何？")))["handled"] is False
        return session_id, changed["revision"]

    original_connect = socket.socket.connect
    try:
        session_id, revision = asyncio.run(before_restart())
    finally:
        first.store.close()
        monkeypatch.setattr(socket.socket, "connect", original_connect)

    resumed_interpreter = ControlledFormationInterpreter()
    restarted = _core(path, resumed_interpreter)

    async def after_restart():
        monkeypatch.setattr(socket.socket, "connect", _deny_network)
        resumed = _formation(await restarted.ingest_group_formation_event(
            _event(4, "返回建群流程"),
        ), session_id, 3)
        assert resumed["revision"] == revision
        updated = _formation(await restarted.ingest_group_formation_event(
            _event(5, "人数上限调整为2 位。"),
        ), session_id, 2)
        assert updated["revision"] > revision
        assert restarted.group_provisioning_service.get_plan_for_session(session_id) is None
        assert resumed_interpreter.initial_calls == []
        assert resumed_interpreter.feedback_calls == []

    try:
        asyncio.run(after_restart())
    finally:
        restarted.store.close()
