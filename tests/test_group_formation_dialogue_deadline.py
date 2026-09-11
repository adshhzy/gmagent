from __future__ import annotations

import asyncio
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter, LLMGroupFormationAnalysis, parse_group_formation_analysis
from gmagent.group_formation.schema import GroupFormationFeedbackRequest, GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent


def service(tmp_path: Path, interpreter=None):
    return GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                 IntegrationStore(tmp_path / "dialogue.db"), interpreter)


def create(svc):
    return svc.create_session(GroupFormationSessionCreateRequest(
        purpose="组建Agent团队分析退款原因并写报告", requester_id="alice",
        constraint_overrides={"maxAgents": 2, "maxEstimatedCost": 100},
    ))


def respond(svc, session, text, message_id=None):
    return asyncio.run(svc.respond_to_feedback_async(session.id, GroupFormationFeedbackRequest(
        expected_revision=session.revision, actor_id="alice", text=text, source_message_id=message_id,
    ), force_mock=True))


def test_explanation_and_clarification_are_durable_without_revision_changes(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    explained = respond(svc, original, "为什么只有两个Agent？", "why-1")
    assert explained.kind == "explanation"
    assert explained.session.model_dump() == original.model_dump()
    assert explained.interpretation_trace.llm_called is False
    clarified = respond(svc, original, "把那个换掉", "clarify-1")
    assert clarified.kind == "clarification"
    assert svc.get_session(original.id).revision == original.revision
    assert svc.dialogue_context(original)["pendingQuestions"] == [clarified.content]
    replayed = respond(svc, original, "把那个换掉", "clarify-1")
    assert replayed.model_dump() == clarified.model_dump()


def test_budget_change_and_mixed_question_preserve_agent_limit(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    updated = respond(svc, original, "为什么推荐这个？另外预算改成20元")
    assert updated.kind == "updated"
    assert updated.session.brief.constraints.max_estimated_cost == 20
    assert updated.session.brief.constraints.max_agents == 2
    halved = respond(svc, updated.session, "预算减半，其他不变")
    assert halved.session.brief.constraints.max_estimated_cost == 10
    assert halved.session.brief.constraints.max_agents == 2


def test_historical_agent_retention_preserves_current_constraints(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    assert any(agent.agent_id == "agent-data" for team in original.current_recommendation.recommendations for agent in team.agents)
    removed = respond(svc, original, "去掉DataAgent，预算最多30元")
    assert "agent-data" in removed.session.brief.excluded_agent_ids
    restored = respond(svc, removed.session, "保留上一版的 DataAgent，其他不变")
    assert restored.kind == "updated"
    assert "agent-data" in restored.session.brief.required_agent_ids
    assert "agent-data" not in restored.session.brief.excluded_agent_ids
    assert restored.session.brief.constraints.max_estimated_cost == 30
    assert restored.session.brief.constraints.max_agents == 2


class AnalysisInterpreter:
    minimum_confidence = .7

    def __init__(self, analysis):
        self.analysis = analysis
        self.context = None
        self.calls = 0

    async def interpret_feedback(self, **kwargs):
        self.calls += 1
        self.context = kwargs["dialogue_context"]
        return self.analysis, {"provider": "mock", "usedMock": True, "llm_called": False}


def test_semantic_followup_preserves_explicit_constraints_and_has_context(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.95,
        required_capability_ids=["quality_review"], changed_fields=["requiredCapabilities"],
        constraints={"maxAgents": 8, "maxEstimatedCost": 10},
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    updated = respond(svc, original, "我想有人独立复核交付结果，其余不变")
    assert updated.kind == "updated"
    assert updated.session.brief.constraints.max_agents == 2
    assert updated.session.brief.constraints.max_estimated_cost == 100
    assert "quality_review" in {item.id for item in updated.session.brief.required_capabilities}
    assert interpreter.context["constraintSources"]["maxAgents"]["source"] == "explicit_api_override"
    assert len(interpreter.context["versions"]) <= 3
    assert updated.interpretation_trace.execution_mode == "mock"


def test_confirmation_cannot_silently_switch_selection(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="confirm_group_formation", confidence=.99, selected_recommendation_number=5,
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    selected = respond(svc, original, "选第一个方案").session
    result = respond(svc, selected, "就另一个吧，可以建了")
    assert result.kind == "clarification"
    assert result.session.model_dump() == selected.model_dump()


def test_module_total_budget_cancels_retries_and_reports_elapsed(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS", "0.08")
    monkeypatch.setenv("GM_GROUP_FORMATION_STRUCTURED_RETRIES", "3")
    interpreter = GroupFormationLLMInterpreter(enabled=True, model="deepseek:test")
    calls = []

    async def slow(**kwargs):
        calls.append(kwargs)
        await asyncio.sleep(.02)
        raise TimeoutError("provider timed out")

    async def fake_call(payload, **kwargs):
        return await slow(**kwargs)

    started = time.monotonic()
    with patch("gmagent.group_formation.llm_interpreter.run_structured_skill", fake_call):
        with pytest.raises(TimeoutError) as caught:
            asyncio.run(interpreter._run({}, force_mock=False))
    elapsed = time.monotonic() - started
    meta = caught.value.planner_meta
    assert elapsed < .4
    assert len(calls) == 1
    assert meta["budget_exhausted"] is True
    assert meta["total_latency_ms"] >= 60
    assert meta["attempt_count"] == 1
    assert meta["execution_mode"] == "fallback"


def test_failover_attempts_usage_and_latency_are_accumulated(monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("GM_GROUP_FORMATION_STRUCTURED_RETRIES", "0")
    monkeypatch.setenv("GM_GROUP_FORMATION_MODEL_FAILOVER_ENABLED", "true")
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_FALLBACK_MODELS", "deepseek:backup")
    interpreter = GroupFormationLLMInterpreter(enabled=True, model="deepseek:primary")

    async def fake_call(payload, **kwargs):
        await asyncio.sleep(.01)
        if kwargs["model"] == "deepseek:primary":
            error = TimeoutError("provider timed out")
            error.planner_meta = {"usage": {"input_tokens": 10, "output_tokens": 0, "total_tokens": 10}}
            raise error
        return LLMGroupFormationAnalysis(decision="not_group_formation", confidence=1), {
            "model": kwargs["model"], "usedMock": False,
            "usage": {"input_tokens": 20, "output_tokens": 5, "total_tokens": 25},
        }

    with patch("gmagent.group_formation.llm_interpreter.run_structured_skill", fake_call):
        _, meta = asyncio.run(interpreter._run({}, force_mock=False))
    assert meta["attempt_count"] == 2
    assert meta["usage"]["total_tokens"] == 35
    assert len(meta["model_attempts"]) == 2
    assert meta["latency_ms"] >= sum(item["duration_ms"] for item in meta["model_attempts"])
    assert meta["execution_mode"] == "live"


def test_partial_budget_rule_does_not_swallow_semantic_review_requirement(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_capability_ids=["quality_review"], changed_fields=["requiredCapabilities"],
        constraints={"maxEstimatedCost": 10},
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    updated = respond(svc, original, "预算减半但保留审查")
    assert interpreter.calls == 1
    assert updated.kind == "updated"
    assert updated.session.brief.constraints.max_estimated_cost == 50
    assert updated.session.brief.constraints.max_agents == 2
    assert "quality_review" in {item.id for item in updated.session.brief.required_capabilities}


def test_uncovered_semantics_keep_current_state_when_llm_is_unavailable(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    result = respond(svc, original, "预算减半但保留审查")
    assert result.kind == "clarification"
    assert result.session.model_dump() == original.model_dump()


def test_preserve_other_constraints_does_not_discard_semantic_writing_role(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_capability_ids=["content_writing"], deliverables=["给业务同事直接使用的说明"],
        changed_fields=["requiredCapabilities", "deliverables"],
        constraints={"maxAgents": 8, "maxEstimatedCost": 5},
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, "其他不变，增加一个把复杂结论改写成业务同事看得懂的说明的写作角色")
    assert interpreter.calls == 1
    assert result.kind == "updated"
    assert "content_writing" in {item.id for item in result.session.brief.required_capabilities}
    assert result.session.brief.constraints == original.brief.constraints
    assert result.session.brief.deliverables == ["给业务同事直接使用的说明"]


def test_bare_agent_name_resolves_only_an_unanswered_specific_adjustment(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    clarified = respond(svc, original, "把那个换掉")
    assert clarified.kind == "clarification"
    resolved = respond(svc, original, "DataAgent")
    assert resolved.kind == "updated"
    assert "agent-data" in resolved.session.brief.excluded_agent_ids
    fresh = svc.create_session(GroupFormationSessionCreateRequest(
        purpose="分析退款并写报告", requester_id="alice",
    ))
    generic = respond(svc, fresh, "那个是什么？")
    assert generic.kind == "clarification"
    not_an_action = respond(svc, fresh, "DataAgent")
    assert not_an_action.kind == "clarification"
    assert not_an_action.session.model_dump() == fresh.model_dump()


def test_plan_number_in_explanation_does_not_select_a_plan(tmp_path):
    svc = service(tmp_path)
    original = create(svc)
    result = respond(svc, original, "为什么推荐方案2？另外预算改成20元")
    assert result.kind == "updated"
    assert result.session.selected_recommendation_id is None
    assert result.session.brief.constraints.max_estimated_cost == 20


def test_optional_clarification_does_not_block_a_clear_deliverable_change(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        deliverables=["给业务同事直接使用的说明"], changed_fields=["deliverables"],
        clarification_questions=["是否有偏好的排版模板？"],
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, "把成品改成业务同事能直接使用的说明，其他要求照旧")
    assert result.kind == "updated"
    assert result.session.brief.deliverables == ["给业务同事直接使用的说明"]
    assert result.session.brief.constraints == original.brief.constraints


def test_partial_rule_mentions_do_not_relax_effective_data_constraints(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_capability_ids=["quality_review"], changed_fields=["requiredCapabilities"],
    ))
    svc = service(tmp_path, interpreter)
    original = svc.create_session(GroupFormationSessionCreateRequest(
        purpose="分析退款并写报告", requester_id="alice",
        constraint_overrides={"maxAgents": 2, "maxEstimatedCost": 100,
                              "dataClassification": "confidential"},
    ))
    result = respond(svc, original, "预算减半但还会处理内部资料，原有保密要求保持不变，并安排独立把关")
    assert result.kind == "updated"
    assert result.session.brief.constraints.data_classification == "confidential"
    assert result.session.brief.constraints.max_estimated_cost == 50


@pytest.mark.parametrize("text", [
    "为什么只有两个Agent，能加一个独立复核的人吗？",
    "为什么没写作成员，把那个能处理中英文的也加上",
])
def test_question_prefix_cannot_swallow_a_compound_role_adjustment(tmp_path, text):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_capability_ids=["quality_review", "content_writing"],
        required_agent_ids=["agent-writer"],
        changed_fields=["requiredCapabilities", "requiredAgentIds"],
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, text)
    assert interpreter.calls == 1
    assert result.kind == "updated"
    assert "agent-writer" in result.session.brief.required_agent_ids
    assert "quality_review" in {item.id for item in result.session.brief.required_capabilities}


def test_incidental_model_selection_cannot_discard_deliverable_update(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        deliverables=["供业务同事照着执行的说明"], changed_fields=["deliverables"],
        selected_recommendation_number=1,
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, "把成品改成交给业务同事直接使用的说明")
    assert result.kind == "updated"
    assert result.session.selected_recommendation_id is None
    assert result.session.brief.deliverables == ["供业务同事照着执行的说明"]


def test_structured_historical_member_change_survives_incomplete_change_annotation(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_agent_ids=["agent-data"], deliverables=["给业务同事的说明"],
        changed_fields=["deliverables"],
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, "保留负责数据的那位，把输出改成业务同事看的说明，其他条件不变")
    assert result.kind == "updated"
    assert "agent-data" in result.session.brief.required_agent_ids
    assert result.session.brief.constraints == original.brief.constraints


def test_prepared_semantic_action_preserves_metrics_without_a_second_llm_call(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="confirm_group_formation", confidence=.98,
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    selected = respond(svc, original, "选第一个方案").session
    prepared = asyncio.run(svc.interpret_session_action_async(selected, "就按这套来建吧", return_meta=True))
    result = asyncio.run(svc.respond_to_feedback_async(selected.id, {
        "expectedRevision": selected.revision, "actorId": "alice", "text": "就按这套来建吧",
    }, _analysis_result=prepared))
    assert interpreter.calls == 1
    assert result.kind == "confirmation"
    assert result.interpretation_trace.execution_mode == "mock"
    assert result.interpretation_trace.llm_called is False


def test_budget_evidence_admits_cost_without_annotation_but_not_invented_members(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        constraints={"maxEstimatedCost": 15, "maxAgents": 8},
        excluded_agent_ids=["agent-data"], required_agent_ids=["agent-writer"],
        changed_fields=["excludedAgentIds", "requiredAgentIds"],
    ))
    svc = service(tmp_path, interpreter)
    original = respond(svc, create(svc), "保留DataAgent").session
    result = respond(svc, original, "先说说分工，另外我手头只能拿出十五块钱，其他条件不变")
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 15
    assert result.session.brief.constraints.max_agents == 2
    assert result.session.brief.required_agent_ids == ["agent-data"]
    assert result.session.brief.excluded_agent_ids == []


def test_original_budget_reference_uses_initial_snapshot_not_current_or_model_value(tmp_path):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        constraints={"maxEstimatedCost": 30}, changed_fields=["constraints.maxEstimatedCost"],
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    revised = respond(svc, original, "预算30元").session
    result = respond(svc, revised, "经费只剩最初的一半了，按照这个新额度重新搭配，人数照旧")
    assert interpreter.calls == 1
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 50
    assert result.session.brief.constraints.max_agents == 2


def test_advisory_model_churn_is_readonly_and_retains_selection(tmp_path):
    svc = service(tmp_path)
    selected = respond(svc, create(svc), "选第一个方案").session
    svc.language_interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        goal=selected.brief.goal, deliverables=selected.brief.deliverables,
        required_capability_ids=[item.id for item in selected.brief.required_capabilities],
        optional_capability_ids=[item.id for item in selected.brief.optional_capabilities],
        changed_fields=["agentAssessments", "rationale"],
        selected_recommendation_number=1, selected_recommendation_label="compact",
        agent_assessments=[{"agentId": "agent-data", "relevanceScore": .1, "reason": "a different score"}],
        rationale=["a different rationale"],
    ))
    result = respond(svc, selected, "我先看看这个阵容，暂时别真正拉到一起，等我再想想")
    assert result.kind in {"clarification", "explanation"}
    assert result.session.model_dump() == selected.model_dump()
    assert svc.get_session(selected.id).model_dump() == selected.model_dump()


@pytest.mark.parametrize("text", ["选第九个方案", "把那个换掉"])
def test_exact_unresolved_reference_is_not_delegated_to_model(tmp_path, text):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98,
        required_agent_ids=["agent-writer"], selected_recommendation_number=1,
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, text)
    assert result.kind == "clarification"
    assert result.session.model_dump() == original.model_dump()
    assert interpreter.calls == 0


def test_unknown_advisory_hint_label_does_not_discard_valid_constraints():
    analysis = parse_group_formation_analysis('''{
      "decision":"active_session_feedback", "confidence":0.95,
      "constraints":{"maxAgents":2}, "changedFields":["constraints.maxAgents"],
      "teamCompositionHints":[
        {"agentIds":["agent-data"],"label":"small-team","rationale":"advisory"},
        {"agentIds":["agent-data","agent-reviewer"],"label":"balanced","rationale":"valid"}
      ]
    }''')
    assert analysis.constraints.max_agents == 2
    assert len(analysis.team_composition_hints) == 1
    assert analysis.team_composition_hints[0].label == "balanced"
    with pytest.raises(ValueError):
        parse_group_formation_analysis('{"decision":"active_session_feedback","confidence":0.95,"constraints":{"maxAgents":99}}')


@pytest.mark.parametrize("model_suggestion", [
    {"group_name_suggestion": "模型自动建议的新名字"},
    {"goal": "模型自动重述的协作目标"},
    {"deliverables": ["模型自动添加的摘要"]},
])
def test_unrequested_model_text_rewrites_cannot_clear_selection(tmp_path, model_suggestion):
    svc = service(tmp_path)
    selected = respond(svc, create(svc), "选第一个方案").session
    svc.language_interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98, **model_suggestion,
    ))
    result = respond(svc, selected, "我先看看这个阵容，暂时别真正拉到一起，等我再想想")
    assert result.kind in {"clarification", "explanation"}
    assert result.session.model_dump() == selected.model_dump()
    assert svc.get_session(selected.id).model_dump() == selected.model_dump()


@pytest.mark.parametrize("text, field, value", [
    ("群名改成退款协作组，其他条件不变", "group_name_suggestion", "退款协作组"),
    ("把输出改成供业务同事执行的说明，其他不变", "deliverables", ["供业务同事执行的说明"]),
    ("目标改成识别退款欺诈，其他条件不变", "goal", "识别退款欺诈"),
])
def test_explicit_text_change_evidence_survives_missing_model_annotation(tmp_path, text, field, value):
    interpreter = AnalysisInterpreter(LLMGroupFormationAnalysis(
        decision="active_session_feedback", confidence=.98, **{field: value},
    ))
    svc = service(tmp_path, interpreter)
    original = create(svc)
    result = respond(svc, original, text)
    assert result.kind == "updated"
    assert getattr(result.session.brief, field) == value
    assert result.session.brief.constraints == original.brief.constraints
