from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation import (
    evaluate_group_formation_cases,
    evaluate_group_formation_cases_async,
)
from gmagent.group_formation.intent import detect_group_formation_intent
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.schema import GroupRecommendationRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.integration_schema import IMMessageEvent


ROOT = Path(__file__).resolve().parent.parent


def _service() -> GroupFormationService:
    return GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    )


def test_group_formation_intent_is_explicit_and_negation_aware() -> None:
    intent = detect_group_formation_intent(
        "帮我拉一个 Agent 群，分析退款上涨原因并给改进方案"
    )
    assert intent.matched is True
    assert intent.confidence >= 0.95
    assert "退款上涨" in intent.purpose

    recommend_only = detect_group_formation_intent(
        "不要建群，只推荐几个 Agent 来分析退款问题"
    )
    assert recommend_only.matched is True
    assert "recommendation_only_requested" in recommend_only.reason_codes

    assert detect_group_formation_intent("如果以后需要就拉个群").matched is False
    assert detect_group_formation_intent("群里的 DataAgent 查一下退款").matched is False


def test_group_formation_intent_handles_adversarial_request_boundaries() -> None:
    positive = {
        "如果可以，帮我拉个 Agent 群分析退款": "分析退款",
        "给我配一组智能体做竞品研究": "竞品研究",
        "拉个群分析退款原因并写报告": "退款原因",
        "不要建群，只推荐几个 Agent 分析退款": "分析退款",
    }
    for text, purpose_fragment in positive.items():
        intent = detect_group_formation_intent(text)
        assert intent.matched is True, text
        assert purpose_fragment in intent.purpose, text

    negative = [
        "怎么创建一个 Agent 群？",
        "他说“帮我建个 Agent 群分析退款”",
        "我不想建 Agent 群，只要一份报告",
        "帮我建一个团队，把张三李四拉进来讨论排期",
        "以后要分析竞品时再拉个 Agent 群",
        "你觉得建一个 Agent 群有必要吗？",
        "我不是让你建 Agent 群，只是在解释需求",
        "客户说“请建一个 Agent 群”",
        "帮我建个 Agent 群，把张三也拉进来分析退款",
    ]
    for text in negative:
        assert detect_group_formation_intent(text).matched is False, text


def test_group_formation_evaluation_quality_gates_and_direct_script() -> None:
    cases = json.loads(
        (ROOT / "group_formation_eval" / "cases.json").read_text(
            encoding="utf-8"
        )
    )["cases"]
    result = evaluate_group_formation_cases(_service(), cases)
    assert result["caseCount"] >= 24
    assert result["passed"] is True
    assert all(result["qualityGates"].values())

    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "evaluate_group_formation.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_group_formation_llm_evaluation_exercises_semantic_path() -> None:
    cases = json.loads(
        (ROOT / "group_formation_eval" / "cases.json").read_text(
            encoding="utf-8"
        )
    )["cases"]
    service = GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory" / "agents.json"),
        language_interpreter=GroupFormationLLMInterpreter(
            enabled=True,
            model="deepseek:deepseek-v4-flash",
        ),
    )

    result = asyncio.run(evaluate_group_formation_cases_async(
        service,
        cases,
        force_mock=True,
    ))

    assert result["schemaVersion"] == "1.2"
    assert result["evaluationMode"] == "structured_llm"
    assert result["metrics"]["structuredLLMCoverage"] == 1
    assert result["metrics"]["llmFallbackRate"] == 0
    assert result["metrics"]["dominatedRecommendations"] == 0
    assert result["passed"] is True


def test_recommendation_covers_required_capabilities_and_is_read_only() -> None:
    response = _service().recommend(GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="帮我拉一个群分析退款上涨原因并给出改进方案",
        requesterId="alice",
    ))

    assert response.status == "recommended"
    assert response.read_only is True
    assert response.create_group_supported is False
    assert response.recommendations
    assert response.recommendations[0].required_coverage == 1
    assert {
        "data_analysis",
        "business_diagnosis",
        "report_generation",
    }.issubset({item.id for item in response.brief.required_capabilities})
    assert any(
        agent.agent_id == "agent-data"
        for team in response.recommendations
        for agent in team.agents
    )


def test_default_recommendations_remove_dominated_and_padding_teams() -> None:
    service = _service()
    cases = [
        (
            "帮我拉一个 Agent 群，分析退款上涨原因并给出改进方案",
            None,
        ),
        (
            "拉个 Agent 群分析客服投诉和售后工单，给出优化建议",
            {"agent-support"},
        ),
        (
            "建一个 Agent 团队，设计活动海报并撰写宣传文案",
            {"agent-design", "agent-writer"},
        ),
    ]

    for purpose, exact_team in cases:
        response = service.recommend(GroupRecommendationRequest(
            tenantId="tenant-a",
            platform="test-im",
            purpose=purpose,
            requesterId="alice",
        ))
        assert response.recommendations
        if exact_team is not None:
            assert all(
                {agent.agent_id for agent in team.agents} == exact_team
                for team in response.recommendations
            )
        for candidate in response.recommendations:
            for other in response.recommendations:
                if candidate.id == other.id:
                    continue
                coverage_contains = (
                    set(other.covered_required_capabilities)
                    >= set(candidate.covered_required_capabilities)
                    and set(other.covered_optional_capabilities)
                    >= set(candidate.covered_optional_capabilities)
                )
                dominates = (
                    coverage_contains
                    and other.score >= candidate.score
                    and other.estimated_cost <= candidate.estimated_cost
                    and len(other.agents) <= len(candidate.agents)
                )
                assert not dominates


def test_hard_filters_apply_network_budget_and_permission_constraints() -> None:
    offline = _service().recommend(GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="不要联网，调研竞品并写报告",
        requesterId="alice",
    ))
    assert offline.filter_summary.rejection_reasons["network_access_forbidden"] >= 1
    assert all(
        agent.agent_id != "agent-research"
        for team in offline.recommendations
        for agent in team.agents
    )

    restricted = _service().recommend(GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="评审高度敏感的安全和权限数据",
        requesterId="alice",
        requiredCapabilityIds=["security_review"],
    ))
    assert restricted.status == "no_eligible_agents"
    assert restricted.filter_summary.rejection_reasons[
        "requester_permission_missing"
    ] == 1

    allowed = _service().recommend(GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="评审高度敏感的安全和权限数据",
        requesterId="alice",
        requesterPermissions=["agent.security.use"],
        requiredCapabilityIds=["security_review"],
    ))
    assert allowed.status == "recommended"
    assert allowed.recommendations[0].agents[0].agent_id == "agent-security"

    budget = _service().recommend(GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="最多两个 Agent，预算 4 元，分析退款原因",
        requesterId="alice",
    ))
    assert all(team.estimated_cost <= 4 for team in budget.recommendations)
    assert all(len(team.agents) <= 2 for team in budget.recommendations)


def test_json_directory_reloads_new_snapshot(tmp_path: Path) -> None:
    source = json.loads(
        (ROOT / "agent_directory" / "agents.json").read_text(encoding="utf-8")
    )
    path = tmp_path / "agents.json"
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    directory = JsonAgentDirectory(path)
    assert directory.snapshot().version == "2026-08-phase1-v1"

    source["version"] = "updated-v2"
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    assert directory.snapshot().version == "updated-v2"


def test_read_only_api_and_directory_api(tmp_path: Path) -> None:
    core = GMAgentCoreService(
        db_path=tmp_path / "gmagent.db",
        group_formation_service=_service(),
    )
    app = FastAPI()
    app.include_router(create_integration_router(core))
    group_count_before = len(core.list_groups())
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/group-formations/recommendations",
            json={
                "tenantId": "tenant-a",
                "platform": "test-im",
                "purpose": "推荐一组 Agent 调研竞品并撰写报告",
                "requesterId": "alice",
            },
        )
        assert response.status_code == 200
        assert response.json()["readOnly"] is True
        assert response.json()["createGroupSupported"] is False
        assert len(core.list_groups()) == group_count_before

        directory = client.get(
            "/api/v1/agent-directory",
            params={
                "tenantId": "tenant-a",
                "platform": "test-im",
                "requesterId": "alice",
            },
        )
        assert directory.status_code == 200
        assert all(
            item["id"] != "agent-security"
            for item in directory.json()["agents"]
        )


def test_im_trigger_returns_recommendation_without_goal_task_or_agent_task(
    tmp_path: Path,
) -> None:
    core = GMAgentCoreService(
        db_path=tmp_path / "gmagent.db",
        group_formation_service=_service(),
    )
    event = IMMessageEvent.model_validate({
        "eventId": "evt-group-formation",
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "control-room", "name": "控制群"},
        "messageId": "message-group-formation",
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": "帮我拉个 Agent 群分析退款上涨原因并给建议"},
        "timestamp": "2026-08-12T12:00:00+08:00",
    })

    response = asyncio.run(core.ingest_im_event(event))
    group_key = response["group"]["groupKey"]
    assert response["analysis"]["routing"]["route"] == "group_formation"
    assert response["analysis"]["groupFormation"]["readOnly"] is True
    state = core.state(group_key)
    assert state["tasks"] == []
    assert state["goalTracks"] == []
    assert state["agentTasks"] == []
    replies = core.store.list_outbox(group_key=group_key, channel="im")
    assert len(replies) == 1
    assert replies[0]["payload"]["mode"] == "suggest_agent"
    assert "不会自动创建群" in replies[0]["payload"]["content"]

    duplicate = asyncio.run(core.ingest_im_event(event))
    assert duplicate["duplicate"] is True
    assert len(core.store.list_outbox(group_key=group_key, channel="im")) == 1


def test_group_formation_message_disables_general_intent_micro_batch() -> None:
    formation_event = IMMessageEvent.model_validate({
        "eventId": "evt-formation-batch",
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "control-room"},
        "messageId": "message-formation-batch",
        "sender": {"id": "alice", "displayName": "Alice"},
        "content": {"text": "帮我拉个 Agent 群分析退款问题"},
    })
    normal_event = IMMessageEvent.model_validate({
        "eventId": "evt-normal-batch",
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "control-room"},
        "messageId": "message-normal-batch",
        "sender": {"id": "bob", "displayName": "Bob"},
        "content": {"text": "补充：只看最近一个月"},
    })

    assert AsyncIMProcessingService._batch_ineligibility_reason([
        formation_event,
        normal_event,
    ]) == "group_formation_requires_strict_serial"
