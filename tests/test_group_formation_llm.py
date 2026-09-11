from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from gmagent.core_service import GMAgentCoreService
from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import (
    GROUP_FORMATION_LLM_INSTRUCTIONS,
    GroupFormationLLMInterpreter,
    LLMAgentAssessment,
    LLMFormationConstraints,
    LLMGroupFormationAnalysis,
    LLMTeamCompositionHint,
    _analysis_payload,
    _request_character_count,
    group_formation_analysis_output_schema,
    parse_group_formation_analysis,
    feedback_patch_from_llm,
    merge_feedback_patches,
)
from gmagent.group_formation.feedback import parse_feedback_patch
from gmagent.group_formation.schema import (
    GroupFormationSelectionRequest,
    GroupRecommendationRequest,
)
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent


class FakeFormationInterpreter:
    minimum_confidence = 0.7

    def __init__(
        self,
        request_analysis: LLMGroupFormationAnalysis,
        feedback_analysis: LLMGroupFormationAnalysis | None = None,
    ) -> None:
        self.request_analysis = request_analysis
        self.feedback_analysis = feedback_analysis or LLMGroupFormationAnalysis(
            decision="not_group_formation",
            confidence=0.95,
        )

    async def interpret_request(self, **_: Any):
        return self.request_analysis, {
            "provider": "test-llm",
            "model": "semantic-test-model",
            "llm_called": True,
        }

    async def interpret_feedback(self, **_: Any):
        return self.feedback_analysis, {
            "provider": "test-llm",
            "model": "semantic-test-model",
            "llm_called": True,
        }


class TrackingFormationInterpreter(FakeFormationInterpreter):
    def __init__(
        self,
        request_analysis: LLMGroupFormationAnalysis,
        feedback_analysis: LLMGroupFormationAnalysis | None = None,
    ) -> None:
        super().__init__(request_analysis, feedback_analysis)
        self.request_calls = 0
        self.feedback_calls = 0
        self.request_snapshots = []
        self.feedback_snapshots = []

    async def interpret_request(self, **kwargs: Any):
        self.request_calls += 1
        self.request_snapshots.append(kwargs["snapshot"])
        return await super().interpret_request(**kwargs)

    async def interpret_feedback(self, **kwargs: Any):
        self.feedback_calls += 1
        self.feedback_snapshots.append(kwargs["snapshot"])
        return await super().interpret_feedback(**kwargs)


class FailingFormationInterpreter(FakeFormationInterpreter):
    async def interpret_request(self, **_: Any):
        raise TimeoutError("semantic interpreter timed out")

    async def interpret_feedback(self, **_: Any):
        raise TimeoutError("semantic interpreter timed out")


def _analysis(
    *,
    goal: str,
    required: list[str],
    assessments: list[LLMAgentAssessment],
    team: list[str],
) -> LLMGroupFormationAnalysis:
    return LLMGroupFormationAnalysis(
        decision="start_group_formation",
        confidence=0.94,
        goal=goal,
        deliverables=["结构化分析结论"],
        required_capability_ids=required,
        optional_capability_ids=["quality_review"],
        max_recommendations=5,
        agent_assessments=assessments,
        team_composition_hints=[LLMTeamCompositionHint(
            agentIds=team,
            rationale="覆盖专业分析、复核与最终交付",
        )],
        rationale=["根据隐含专业领域和交付物识别能力需求"],
    )


def _core(
    tmp_path: Path,
    interpreter: FakeFormationInterpreter,
) -> GMAgentCoreService:
    service = GroupFormationService(
        JsonAgentDirectory(ROOT / "agent_directory" / "agents.json"),
        language_interpreter=interpreter,  # type: ignore[arg-type]
    )
    return GMAgentCoreService(
        db_path=tmp_path / "llm-formation.db",
        group_formation_service=service,
    )


def _event(
    event_id: str,
    message_id: str,
    text: str,
    *,
    permissions: list[str] | None = None,
) -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": "llm-formation-room"},
        "messageId": message_id,
        "sender": {
            "id": "alice",
            "displayName": "Alice",
            "metadata": {"permissions": permissions or []},
        },
        "content": {"text": text},
        "timestamp": "2026-08-19T12:00:00+08:00",
        "forceMock": True,
    })


def test_group_formation_llm_schema_is_provider_strict() -> None:
    schema = group_formation_analysis_output_schema()

    def assert_strict(node: Any) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                assert node.get("additionalProperties") is False
                assert node.get("required") == list(properties)
            for value in node.values():
                assert_strict(value)
        elif isinstance(node, list):
            for value in node:
                assert_strict(value)

    assert_strict(schema)


def test_default_interpreter_uses_structured_skill_in_explicit_mock_mode() -> None:
    directory = JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    service = GroupFormationService(
        directory,
        language_interpreter=GroupFormationLLMInterpreter(
            enabled=True,
            model="deepseek:deepseek-v4-flash",
        ),
    )

    response = asyncio.run(service.recommend_async(
        GroupRecommendationRequest(
            purpose="帮我拉个 Agent 群分析退款原因并写报告",
        ),
        force_mock=True,
    ))

    assert response.brief.extraction_mode == "structured_llm"
    assert response.brief.interpretation_trace.provider == "mock"
    assert response.brief.interpretation_trace.latency_ms is not None
    assert response.brief.interpretation_trace.request_character_count


def test_llm_payload_uses_compact_feedback_context() -> None:
    directory = JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    service = GroupFormationService(directory)
    current = service.recommend(
        GroupRecommendationRequest(purpose="分析退款异常并写报告")
    )

    payload = _analysis_payload(
        mode="active_session_feedback",
        text="这个阵容有点单薄，希望加入独立复核",
        baseline=current.brief,
        snapshot=directory.snapshot(),
        current=current,
        explicit_api_request=False,
    )

    assert "brief" not in payload["current_recommendation"]
    assert payload["current_recommendation"]["recommendations"][0]["agentIds"]
    assert all("security" not in item for item in payload["agents"])
    assert all("quality" not in item for item in payload["agents"])
    assert _request_character_count(payload) < 16_000
    assert len(GROUP_FORMATION_LLM_INSTRUCTIONS) < 3_000


def test_llm_payload_prunes_large_directory_but_keeps_required_agent() -> None:
    directory = JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    base_snapshot = directory.snapshot()
    template = base_snapshot.agents[0]
    agents = [
        template.model_copy(update={
            "id": f"synthetic-agent-{index:02d}",
            "display_name": f"Synthetic Agent {index:02d}",
        })
        for index in range(30)
    ]
    snapshot = base_snapshot.model_copy(update={
        "version": "large-test-directory",
        "agents": agents,
    })
    current = GroupFormationService(directory).recommend(
        GroupRecommendationRequest(purpose="分析退款原因并写报告")
    )
    brief = current.brief.model_copy(deep=True)
    brief.required_agent_ids = ["synthetic-agent-29"]

    with patch.dict(
        "os.environ",
        {"GM_GROUP_FORMATION_LLM_CATALOG_LIMIT": "6"},
    ):
        payload = _analysis_payload(
            mode="initial_request",
            text="分析退款原因并写报告",
            baseline=brief,
            snapshot=snapshot,
            current=None,
            explicit_api_request=False,
        )

    assert payload["catalog_selection"] == {
        "total_agents": 30,
        "candidate_agents": 6,
        "retrieval_mode": "deterministic_top_k",
    }
    assert "synthetic-agent-29" in {
        item["id"] for item in payload["agents"]
    }


def test_llm_catalog_is_policy_filtered_before_request_and_feedback(
    tmp_path: Path,
) -> None:
    source = json.loads(
        (ROOT / "agent_directory" / "agents.json").read_text(encoding="utf-8")
    )
    by_id = {item["id"]: item for item in source["agents"]}
    by_id["agent-data"]["visibility"] = "private"
    by_id["agent-data"]["allowedRequesterIds"] = ["bob"]
    by_id["agent-business-insight"]["tenantScopes"] = ["tenant-b"]
    by_id["agent-reviewer"]["platforms"] = ["other-im"]
    by_id["agent-project"]["status"] = "disabled"
    directory_path = tmp_path / "policy-directory.json"
    directory_path.write_text(
        json.dumps(source, ensure_ascii=False),
        encoding="utf-8",
    )
    analysis = _analysis(
        goal="编写项目报告",
        required=["report_generation"],
        assessments=[],
        team=[],
    )
    interpreter = TrackingFormationInterpreter(
        analysis,
        LLMGroupFormationAnalysis(
            decision="active_session_feedback",
            confidence=0.95,
            rationale=["调整报告团队"],
        ),
    )
    service = GroupFormationService(
        JsonAgentDirectory(directory_path),
        language_interpreter=interpreter,  # type: ignore[arg-type]
    )
    request = GroupRecommendationRequest(
        tenantId="tenant-a",
        platform="test-im",
        purpose="帮我组建 Agent 群编写项目报告",
        requesterId="alice",
    )

    response = asyncio.run(service.recommend_async(request))
    request_ids = {item.id for item in interpreter.request_snapshots[-1].agents}

    assert {
        "agent-data",
        "agent-business-insight",
        "agent-reviewer",
        "agent-project",
        "agent-security",
    }.isdisjoint(request_ids)
    assert "agent-writer" in request_ids
    assert all(
        match.agent_id in request_ids
        for team in response.recommendations
        for match in team.agents
    )

    session_service = GroupFormationService(
        JsonAgentDirectory(directory_path),
        store=IntegrationStore(tmp_path / "policy-feedback.db"),
        language_interpreter=interpreter,  # type: ignore[arg-type]
    )
    session = asyncio.run(session_service.create_session_async({
        **request.model_dump(by_alias=True),
        "originGroupKey": "policy-group",
        "sourceMessageId": "policy-create",
    }))
    assert session is not None
    asyncio.run(session_service.interpret_session_action_async(
        session,
        "这个组合能不能再更适合写作一些",
    ))
    feedback_ids = {
        item.id for item in interpreter.feedback_snapshots[-1].agents
    }
    assert request_ids == feedback_ids


def test_llm_can_understand_colloquial_confirmation_of_selected_team(
    tmp_path: Path,
) -> None:
    request_analysis = _analysis(
        goal="分析退款原因并写报告",
        required=["data_analysis", "report_generation"],
        assessments=[],
        team=[],
    )
    interpreter = TrackingFormationInterpreter(
        request_analysis,
        LLMGroupFormationAnalysis(
            decision="confirm_group_formation",
            confidence=0.96,
            rationale=["用户明确认可当前阵容并要求落实"],
        ),
    )
    core = _core(tmp_path, interpreter)
    created = asyncio.run(core.ingest_group_formation_event(_event(
        "event-colloquial-create",
        "message-colloquial-create",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    session = core.group_formation_service.get_session(
        created["analysis"]["groupFormation"]["id"]
    )
    team = session.current_recommendation.recommendations[0]
    core.group_formation_service.select_recommendation(
        session.id,
        GroupFormationSelectionRequest(
            expectedRevision=session.revision,
            recommendationId=team.id,
            actorId="alice",
            sourceMessageId="message-colloquial-select",
        ),
    )

    confirmed = asyncio.run(core.ingest_group_formation_event(_event(
        "event-colloquial-confirm",
        "message-colloquial-confirm",
        "这套阵容我认可，请落实",
    )))

    assert interpreter.feedback_calls == 1
    assert confirmed["analysis"]["groupProvisioning"]["status"] == "active"


def test_group_formation_llm_parser_repairs_provider_transport_aliases() -> None:
    raw = (
        '{"decision":"start_group_formation","confidence":0.91,'
        '"selectedRecommendationLabel":"null",'
        '"agentAssessments":[{"agentId":"agent-security",'
        '"relevant":true,"roles":["security_reviewer"],'
        '"confidence":0.96,"reason":"负责"讲清楚"安全边界"}],'
        '"teamCompositionHints":[{"agents":["agent-security"],'
        '"compositionType":"compact","reason":"最小安全团队"}]}'
    )

    parsed = parse_group_formation_analysis(raw)

    assert parsed.decision == "start_group_formation"
    assert parsed.selected_recommendation_label is None
    assert parsed.agent_assessments[0].relevance_score == 0.96
    assert parsed.agent_assessments[0].recommended_role == "security_reviewer"
    assert "讲清楚" in parsed.agent_assessments[0].reason
    assert parsed.team_composition_hints[0].agent_ids == ["agent-security"]
    assert parsed.team_composition_hints[0].label == "compact"


def test_llm_feedback_patch_cannot_relax_existing_security_constraints() -> None:
    directory = JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    current = GroupFormationService(directory).recommend(
        GroupRecommendationRequest(
            purpose="不要联网，使用机密数据分析退款异常",
            constraintOverrides={
                "networkAccess": "forbidden",
                "dataClassification": "confidential",
                "maxEstimatedCost": 10,
            },
        )
    )
    unsafe = LLMGroupFormationAnalysis(
        decision="active_session_feedback",
        confidence=0.99,
        constraints=LLMFormationConstraints(
            networkAccess="required",
            dataClassification="public",
            maxEstimatedCost=100,
        ),
        requiredAgentIds=["invented-agent"],
    )

    patch = feedback_patch_from_llm(
        unsafe,
        current=current,
        recommendation_revision=1,
        snapshot=directory.snapshot(),
    )

    assert all(
        item.operation not in {
            "set_network_access",
            "set_data_classification",
            "require_agent",
        }
        for item in patch.operations
    )
    cost = next(
        item for item in patch.operations if item.operation == "set_max_cost"
    )
    assert cost.value["amount"] == 10


def test_deterministic_constraint_feedback_blocks_llm_selection_conflict() -> None:
    directory = JsonAgentDirectory(ROOT / "agent_directory" / "agents.json")
    current = GroupFormationService(directory).recommend(
        GroupRecommendationRequest(purpose="分析退款异常并写报告")
    )
    deterministic = parse_feedback_patch(
        "最多两个",
        current=current,
        recommendation_revision=1,
    )
    mistaken_llm = feedback_patch_from_llm(
        LLMGroupFormationAnalysis(
            decision="active_session_feedback",
            confidence=0.95,
            selectedRecommendationNumber=2,
        ),
        current=current,
        recommendation_revision=1,
        snapshot=directory.snapshot(),
    )

    merged = merge_feedback_patches(
        deterministic,
        mistaken_llm,
        original_text="最多两个",
    )

    assert any(
        item.operation == "set_max_agents"
        for item in merged.operations
    )
    assert all(
        item.operation != "select_recommendation"
        for item in merged.operations
    )


def test_llm_understands_rule_miss_and_semantically_recommends_agents(
    tmp_path: Path,
) -> None:
    interpreter = FakeFormationInterpreter(_analysis(
        goal="检查零信任边界并形成可执行的安全审查结论",
        required=["security_review", "report_generation"],
        assessments=[
            LLMAgentAssessment(
                agentId="agent-security",
                relevanceScore=0.99,
                recommendedRole="安全审查负责人",
                reason="擅长权限、合规与零信任边界审查",
            ),
            LLMAgentAssessment(
                agentId="agent-writer",
                relevanceScore=0.82,
                recommendedRole="报告整合",
                reason="将审查发现整理为可读报告",
            ),
        ],
        team=["agent-security", "agent-writer"],
    ))
    core = _core(tmp_path, interpreter)
    result = asyncio.run(core.ingest_im_event(_event(
        "event-llm-start",
        "message-llm-start",
        "让智能体搭档检查零信任边界，并把发现讲清楚",
        permissions=["agent.security.use"],
    )))

    analysis = result["analysis"]
    session = analysis["groupFormation"]
    assert analysis["routing"]["route"] == "group_formation"
    assert analysis["routing"]["reasonCodes"] == [
        "llm_group_formation_request"
    ]
    assert session["brief"]["extractionMode"] == "structured_llm"
    assert session["brief"]["interpretationTrace"]["model"] == (
        "semantic-test-model"
    )
    assert "security_review" in {
        item["id"] for item in session["brief"]["requiredCapabilities"]
    }
    recommendations = session["currentRecommendation"]["recommendations"]
    assert any(
        agent["agentId"] == "agent-security"
        for team in recommendations
        for agent in team["agents"]
    )
    assert any(
        "语义评估" in agent["reason"]
        for team in recommendations
        for agent in team["agents"]
        if agent["agentId"] == "agent-security"
    )


def test_llm_resolves_free_form_feedback_and_keeps_same_session(
    tmp_path: Path,
) -> None:
    request_analysis = _analysis(
        goal="分析退款异常并输出报告",
        required=["data_analysis", "business_diagnosis", "report_generation"],
        assessments=[],
        team=["agent-data", "agent-writer"],
    )
    feedback_analysis = LLMGroupFormationAnalysis(
        decision="active_session_feedback",
        confidence=0.91,
        goal="从更多互补专业视角分析退款异常并输出报告",
        constraints=LLMFormationConstraints(minAgents=4, maxAgents=4),
        maxRecommendations=5,
        preferredRoles=["数据分析", "业务诊断", "独立复核", "报告整合"],
        rationale=["用户认为当前阵容单薄，要求增加互补角色"],
    )
    interpreter = TrackingFormationInterpreter(
        request_analysis,
        feedback_analysis,
    )
    core = _core(tmp_path, interpreter)
    created = asyncio.run(core.ingest_im_event(_event(
        "event-create",
        "message-create",
        "帮我拉个 Agent 群分析退款异常并写报告",
    )))
    session_id = created["analysis"]["groupFormation"]["id"]

    updated = asyncio.run(core.ingest_im_event(_event(
        "event-feedback",
        "message-feedback",
        "这个阵容感觉有点单薄，我想要更互补的专业视角",
    )))
    session = updated["analysis"]["groupFormation"]
    assert session["id"] == session_id
    assert session["revision"] == 2
    assert session["brief"]["constraints"]["minAgents"] == 4
    assert session["brief"]["constraints"]["maxAgents"] == 4
    assert session["brief"]["maxRecommendations"] == 5
    assert interpreter.feedback_calls == 1
    assert all(
        len(team["agents"]) == 4
        for team in session["currentRecommendation"]["recommendations"]
    )


def test_explicit_feedback_and_selection_skip_llm(
    tmp_path: Path,
) -> None:
    interpreter = TrackingFormationInterpreter(_analysis(
        goal="分析退款异常并输出报告",
        required=["data_analysis", "report_generation"],
        assessments=[],
        team=["agent-data", "agent-writer"],
    ))
    core = _core(tmp_path, interpreter)
    created = asyncio.run(core.ingest_im_event(_event(
        "event-fast-create",
        "message-fast-create",
        "帮我拉个 Agent 群分析退款异常并写报告",
    )))
    assert created["analysis"]["groupFormation"]["revision"] == 1

    more = asyncio.run(core.ingest_im_event(_event(
        "event-fast-more",
        "message-fast-more",
        "加入更多的 Agent",
    )))
    assert more["analysis"]["groupFormation"]["revision"] == 2
    assert interpreter.feedback_calls == 0

    numeric = asyncio.run(core.ingest_im_event(_event(
        "event-fast-numeric",
        "message-fast-numeric",
        "我要三个以上的Agent的方案",
    )))
    session = numeric["analysis"]["groupFormation"]
    assert session["revision"] == 3
    assert session["brief"]["constraints"]["minAgents"] == 3
    assert session["brief"]["interpretationTrace"]["mode"] == "deterministic"
    assert interpreter.feedback_calls == 0

    selected = asyncio.run(core.ingest_im_event(_event(
        "event-fast-select",
        "message-fast-select",
        "选第一个方案",
    )))
    assert selected["analysis"]["groupFormation"]["status"] == "selected"
    assert interpreter.feedback_calls == 0


def test_llm_guidance_cannot_bypass_network_hard_filter(
    tmp_path: Path,
) -> None:
    unsafe_analysis = _analysis(
        goal="离线完成竞品调研并写报告",
        required=["research", "report_generation"],
        assessments=[LLMAgentAssessment(
            agentId="agent-research",
            relevanceScore=1,
            reason="最强的联网研究能力",
        )],
        team=["agent-research", "agent-writer"],
    )
    # Even a conflicting model interpretation cannot relax the explicit rule.
    unsafe_analysis.constraints.network_access = "required"
    interpreter = FakeFormationInterpreter(unsafe_analysis)
    core = _core(tmp_path, interpreter)
    result = asyncio.run(core.ingest_im_event(_event(
        "event-offline",
        "message-offline",
        "帮我拉个 Agent 群，不要联网，调研竞品并写报告",
    )))
    session = result["analysis"]["groupFormation"]
    assert session["brief"]["constraints"]["networkAccess"] == "forbidden"
    assert all(
        agent["agentId"] != "agent-research"
        for team in session["currentRecommendation"]["recommendations"]
        for agent in team["agents"]
    )
    assert session["currentRecommendation"]["filterSummary"][
        "rejectionReasons"
    ]["network_access_forbidden"] >= 1


def test_llm_failure_falls_back_to_deterministic_group_formation(
    tmp_path: Path,
) -> None:
    baseline = _analysis(
        goal="分析退款原因并写报告",
        required=["data_analysis"],
        assessments=[],
        team=["agent-data"],
    )
    core = _core(tmp_path, FailingFormationInterpreter(baseline))
    result = asyncio.run(core.ingest_im_event(_event(
        "event-fallback",
        "message-fallback",
        "帮我拉个 Agent 群分析退款原因并写报告",
    )))
    session = result["analysis"]["groupFormation"]
    assert result["analysis"]["routing"]["route"] == "group_formation"
    assert session["brief"]["extractionMode"] == "deterministic"
    trace = session["brief"]["interpretationTrace"]
    assert trace["mode"] == "deterministic_fallback"
    assert "timed out" in trace["fallbackReason"]
    assert session["currentRecommendation"]["recommendations"]
