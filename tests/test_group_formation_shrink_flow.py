"""Controlled regression of the second simulator run's expand/shrink sequence.

Use a temporary Core/store, never import server.py, and forbid external model,
IM, and provisioning access. Model results are fixtures, not acceptance scores.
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
from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parents[1]
PURPOSE = "帮我建一个销售复盘群，基于我提供的销售数据做分析，并撰写复盘报告，最多 2 位 Agent。"
ADD_REVIEW = "还需要有人检查报告质量，请加入质量复核这个分工，原来的数据分析和写作都保留。"
REQUIRED = {"data_analysis", "content_writing", "report_generation"}
REVIEW_REQUIRED = REQUIRED | {"quality_review"}


class ControlledShrinkInterpreter:
    minimum_confidence = .72

    def __init__(self) -> None:
        self.initial_calls: list[str] = []
        self.feedback_calls: list[str] = []

    @staticmethod
    def _result(analysis: LLMGroupFormationAnalysis):
        return analysis, {
            "provider": "mock", "model": "controlled-shrink-fixture",
            "usedMock": True, "llm_called": False,
        }

    async def interpret_request(self, *, text: str, **kwargs: Any):
        self.initial_calls.append(text)
        return self._result(LLMGroupFormationAnalysis(
            decision="start_group_formation", confidence=.99, goal=text,
            required_capability_ids=sorted(REQUIRED),
        ))

    async def interpret_feedback(self, *, text: str, **kwargs: Any):
        self.feedback_calls.append(text)
        if text == ADD_REVIEW:
            return self._result(LLMGroupFormationAnalysis(
                decision="active_session_feedback", confidence=.99,
                changed_fields=["requiredCapabilities"],
                required_capability_ids=sorted(REVIEW_REQUIRED),
            ))
        if text == "给我一个4个成员的方案":
            return self._result(LLMGroupFormationAnalysis(
                decision="active_session_feedback", confidence=.99,
                changed_fields=["constraints.minAgents", "constraints.maxAgents"],
                constraints={"minAgents": 4, "maxAgents": 4},
            ))
        if text == "加入更多的 Agent":
            # A genuinely incompatible request may clarify, but cannot erase
            # the already-effective maximum or poison the next shrink turn.
            return self._result(LLMGroupFormationAnalysis(
                decision="active_session_feedback", confidence=.99,
                changed_fields=["constraints.minAgents"], constraints={"minAgents": 5},
            ))
        raise AssertionError(f"Unnecessary model call for explicit edit/navigation: {text}")


def _event(index: int, text: str) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": f"shrink-event-{index}", "tenantId": "formation-shrink-test",
        "platform": "gm-chat-simulator", "conversation": {"id": "sales-review-shrink"},
        "messageId": f"shrink-message-{index}",
        "sender": {"id": "support-mike", "displayName": "Support-Mike", "actorType": "human"},
        "content": {"text": text},
        "members": [{"id": "support-mike", "displayName": "Support-Mike", "actorType": "human"}],
        "timestamp": f"2026-09-09T11:00:{index:02d}+08:00", "forceMock": True,
    })


def _deny_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("Shrink flow tests must not contact a model, IM, or network service")


def _local_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("GM_AGENT_MOCK_LLM", "1")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_TASK_GRAPH_DIR", str(tmp_path / "task-graphs"))
    monkeypatch.setenv("GM_TASK_GRAPH_S3_BUCKET", "")
    monkeypatch.setenv("GM_AGENT_DECISION_LOG", "")


def _assert_formation(response: dict[str, Any], session_id: str, minimum: int,
                      maximum: int, capabilities: set[str]) -> dict[str, Any]:
    assert response["handled"] is True
    formation = response["analysis"]["groupFormation"]
    assert formation["id"] == session_id
    assert {item["id"] for item in formation["brief"]["requiredCapabilities"]} == capabilities
    assert formation["brief"]["constraints"]["minAgents"] == minimum
    assert formation["brief"]["constraints"]["maxAgents"] == maximum
    recommendations = formation["currentRecommendation"]["recommendations"]
    assert recommendations
    assert all(minimum <= len(team["agents"]) <= maximum for team in recommendations)
    for team in recommendations:
        covered = set(team["coveredRequiredCapabilities"])
        missing = set(team["missingRequiredCapabilities"])
        assert covered | missing == capabilities
        assert not covered & missing
        if missing:
            assert team["requiredCoverage"] < 1
    return formation


def test_core_exact_team_then_shrink_and_chat_interruption_keep_latest_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_policy(monkeypatch, tmp_path)
    store = IntegrationStore(tmp_path / "shrink-flow.sqlite3")
    interpreter = ControlledShrinkInterpreter()
    formation = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store, interpreter)
    core = GMAgentCoreService(store=store, group_formation_service=formation,
        context_provider=ContextProvider(), background_group_provisioning=False)

    async def run() -> None:
        # Let asyncio create its local Windows wakeup socket before denying IO.
        monkeypatch.setattr(socket.socket, "connect", _deny_network)
        first = await core.ingest_group_formation_event(_event(1, PURPOSE))
        session_id = first["analysis"]["groupFormation"]["id"]
        _assert_formation(first, session_id, 1, 2, REQUIRED)
        _assert_formation(await core.ingest_group_formation_event(
            _event(2, "人数上限调整为 3 位。")), session_id, 1, 3, REQUIRED)
        _assert_formation(await core.ingest_group_formation_event(
            _event(3, ADD_REVIEW)), session_id, 1, 3, REVIEW_REQUIRED)
        _assert_formation(await core.ingest_group_formation_event(
            _event(4, "人数上限调整为4 位。")), session_id, 1, 4, REVIEW_REQUIRED)
        exact = _assert_formation(await core.ingest_group_formation_event(
            _event(5, "给我一个4个成员的方案")), session_id, 4, 4, REVIEW_REQUIRED)

        before_conflict = formation.get_session(session_id).model_dump()
        growth = await core.ingest_group_formation_event(_event(6, "加入更多的 Agent"))
        _assert_formation(growth, session_id, 4, 4, REVIEW_REQUIRED)
        assert growth["analysis"]["groupFormationDialogue"]["kind"] == "clarification"
        assert formation.get_session(session_id).model_dump() == before_conflict

        shrunk_response = await core.ingest_group_formation_event(_event(7, "最多两个"))
        shrunk = _assert_formation(shrunk_response, session_id, 1, 2, REVIEW_REQUIRED)
        assert shrunk_response["analysis"]["groupFormationDialogue"]["kind"] == "updated"
        assert shrunk["revision"] > exact["revision"]
        assert shrunk["rawPurpose"] == PURPOSE
        # Four mandatory capabilities cannot all be covered by a two-agent
        # team in this catalog. Display truthful gaps, never drop the duties.
        assert all(team["missingRequiredCapabilities"]
                   for team in shrunk["currentRecommendation"]["recommendations"])
        repeated = _assert_formation(await core.ingest_group_formation_event(
            _event(8, "现在把Agent上限改为2个")), session_id, 1, 2, REVIEW_REQUIRED)
        assert repeated["brief"]["constraints"] == shrunk["brief"]["constraints"]
        before_weather = formation.get_session(session_id).model_dump()
        runtime = core.get_runtime(first["group"]["groupKey"])
        with patch.object(runtime.engine, "ingest_message", wraps=runtime.engine.ingest_message) as generic:
            weather = await core.ingest_group_formation_event(
                _event(9, "今天天气如何？"), fallback_to_core=True)
            assert generic.await_count == 1
        assert "groupFormation" not in weather.get("analysis", {})
        assert weather["analysis"]["routing"]["route"] != "group_formation"
        assert formation.get_session(session_id).model_dump() == before_weather
        final_response = await core.ingest_group_formation_event(_event(10, "人数上限调整为3位。"))
        final = _assert_formation(final_response, session_id, 1, 3, REVIEW_REQUIRED)
        assert final_response["analysis"]["groupFormationDialogue"]["kind"] == "updated"
        assert final["revision"] > repeated["revision"]
        before_resume = formation.get_session(session_id).model_dump()
        _assert_formation(await core.ingest_group_formation_event(
            _event(11, "返回建群流程")), session_id, 1, 3, REVIEW_REQUIRED)
        assert formation.get_session(session_id).model_dump() == before_resume
        assert core.group_provisioning_service.get_plan_for_session(session_id) is None
        assert interpreter.initial_calls == [PURPOSE]
        assert set(interpreter.feedback_calls) <= {ADD_REVIEW, "给我一个4个成员的方案", "加入更多的 Agent"}

    try:
        asyncio.run(run())
    finally:
        store.close()


def test_shrink_releases_old_exact_size_but_keeps_required_member_budget_and_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_policy(monkeypatch, tmp_path)
    store = IntegrationStore(tmp_path / "shrink-protected-constraints.sqlite3")
    service = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store,
                                    ControlledShrinkInterpreter())
    request = GroupFormationSessionCreateRequest(
        purpose="分析销售数据并撰写复盘报告，最多四位 Agent，不要联网，预算50元。",
        requester_id="support-mike", required_capability_ids=sorted(REQUIRED),
        constraint_overrides={"minAgents": 1, "maxAgents": 4, "maxEstimatedCost": 50,
                              "networkAccess": "forbidden"},
    )
    prepared = service.recommend(request)
    # This is an explicit host-supplied member obligation, not an inferred
    # recommendation. Shrinking a prior size preference must never remove it.
    prepared.brief.required_agent_ids = ["agent-data"]
    session = service.create_prepared_session(request, prepared)

    async def run() -> None:
        monkeypatch.setattr(socket.socket, "connect", _deny_network)
        exact = await service.respond_to_feedback_async(session.id, {
            "expectedRevision": session.revision, "actorId": "support-mike",
            "text": "给我一个4个成员的方案", "sourceMessageId": "exact-four",
        })
        assert exact.kind == "updated"
        assert exact.session.brief.constraints.min_agents == 4
        assert exact.session.brief.constraints.max_agents == 4
        result = await service.respond_to_feedback_async(session.id, {
            "expectedRevision": exact.session.revision, "actorId": "support-mike",
            "text": "最多两个", "sourceMessageId": "shrink-two",
        })
        assert result.kind == "updated"
        constraints = result.session.brief.constraints
        assert (constraints.min_agents, constraints.max_agents) == (1, 2)
        assert constraints.max_estimated_cost == 50
        assert constraints.network_access == "forbidden"
        assert result.session.brief.required_agent_ids == ["agent-data"]
        assert {item.id for item in result.session.brief.required_capabilities} == REQUIRED
        assert result.session.current_recommendation.recommendations
        for team in result.session.current_recommendation.recommendations:
            assert "agent-data" in {agent.agent_id for agent in team.agents}
            assert len(team.agents) <= 2
            assert team.estimated_cost <= 50

    try:
        asyncio.run(run())
    finally:
        store.close()
