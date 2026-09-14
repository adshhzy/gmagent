"""Regression for the September demo: atomic counts and truthful state feedback."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import create_default_group_formation_service
from gmagent.integration_store import IntegrationStore


@pytest.fixture
def context(tmp_path):
    store = IntegrationStore(tmp_path / "demo.sqlite3")
    service = create_default_group_formation_service(store)
    service.language_interpreter = None
    request = GroupFormationSessionCreateRequest(
        purpose="分析销售数据并撰写复盘报告，最多2位Agent。", requester_id="alice",
        constraint_overrides={"minAgents": 1, "maxAgents": 2},
    )
    recommendation = service.recommend(request)
    recommendation.brief.clarification_questions = ["最多2位后是否还需要复核？"]
    session = service.create_prepared_session(request, recommendation)
    try:
        yield service, session
    finally:
        store.close()


def respond(service, session, text, source="feedback"):
    return asyncio.run(service.respond_to_feedback_async(session.id, {
        "expectedRevision": session.revision, "actorId": "alice", "text": text,
        "sourceMessageId": source,
    }))


@pytest.mark.parametrize("text,maximum", [
    ("人数上限调整为 3 位。", 3), ("人数上限调整为4 位。", 4),
    ("人数上限改为3", 3), ("人数上限调整为 3 位 Agent。", 3),
    ("人数上限设为四，其他条件保持不变。", 4),
])
def test_literal_member_limit_does_not_depend_on_model_availability(context, text, maximum):
    service, session = context
    interpreter = SimpleNamespace(interpret_feedback=AsyncMock(side_effect=RuntimeError("provider unavailable")))
    service.language_interpreter = interpreter
    result = respond(service, session, text)
    assert result.kind == "updated"
    assert result.session.id == session.id
    assert result.session.brief.constraints.min_agents == 1
    assert result.session.brief.constraints.max_agents == maximum
    assert result.session.brief.required_capabilities == session.brief.required_capabilities
    assert result.session.brief.recommendation_page == session.brief.recommendation_page
    assert all(len(team.agents) <= maximum for team in result.session.current_recommendation.recommendations)
    assert result.interpretation_trace.llm_called is False
    interpreter.interpret_feedback.assert_not_awaited()
    assert f"最多成员数：2 → {maximum}" in result.content
    assert f"当前生效人数限制：1–{maximum}" in result.content
    assert result.session.brief.clarification_questions == []
    # Original input remains auditable; only the actual structured constraints change.
    assert result.session.raw_purpose == session.raw_purpose


@pytest.mark.parametrize("text", [
    "人数上限调整为3位，顺便重新规划交付职责", "假设人数上限调整为3位会怎样？",
    "人数上限设为3，但先不要执行", "他说人数上限调整为3位", "人数下限调整为4位。",
    "人数上限改为1，人数下限改为2", "人数上限调整为9位。",
])
def test_incomplete_unauthorized_or_conflicting_changes_do_not_mutate(context, text):
    service, session = context
    result = respond(service, session, text)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


def test_model_down_does_not_erase_safe_number_or_skip_unknown_remainder(context):
    service, session = context
    interpreter = SimpleNamespace(interpret_feedback=AsyncMock(side_effect=RuntimeError("private-provider-detail")))
    service.language_interpreter = interpreter
    result = respond(service, session, "人数上限调整为3位，顺便重新规划交付职责")
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert "private-provider-detail" not in result.content
    interpreter.interpret_feedback.assert_awaited_once()


def test_duplicate_numeric_message_does_not_apply_or_regenerate_twice(context):
    service, session = context
    first = respond(service, session, "人数上限调整为3位", source="same")
    second = respond(service, session, "人数上限调整为3位", source="same")
    assert first.session.model_dump() == second.session.model_dump()
    assert first.session.revision == session.revision + 1


def test_lower_bound_change_preserves_upper_bound(context):
    service, session = context
    result = respond(service, session, "人数下限调整为2位")
    assert result.kind == "updated"
    assert result.session.brief.constraints.min_agents == 2
    assert result.session.brief.constraints.max_agents == 2


def test_upper_bound_below_existing_lower_bound_clarifies(context):
    service, session = context
    raised = respond(service, session, "人数下限调整为2位", source="min").session
    result = respond(service, raised, "人数上限调整为1位", source="max")
    assert result.kind == "clarification"
    assert result.session.model_dump() == raised.model_dump()


def test_readonly_explanation_does_not_clear_questions_or_change_revision(context):
    service, session = context
    result = respond(service, session, "为什么推荐这些Agent？")
    assert result.kind == "explanation"
    assert result.session.model_dump() == session.model_dump()


def test_legacy_async_module_entry_uses_its_actual_refine_method_for_weak_intent(context):
    from gmagent.group_formation.provisioning import create_default_group_provisioning_service
    from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
    from gmagent.scenarios.module_runtime import ScenarioClaim, ScenarioDispatchContext
    service, _session = context
    module = GroupFormationScenarioModule(service, create_default_group_provisioning_service(service, service.store))
    dispatch = ScenarioDispatchContext(tenant_id="test", platform="generic", origin_group_key="other-group",
        requester_id="alice", requester_name="Alice", requester_type="human", requester_permissions=(),
        message_id="weak", text="帮我建一个销售复盘群")
    weak = ScenarioClaim(scenario_type="collaboration.group_formation", status="candidate", action="start",
        rule_score=.5, confidence=.5, strength="semantic_candidate", requires_llm=True, reason_codes=())
    module.precheck = lambda _context: weak
    module.refine = AsyncMock(return_value=None)
    result = asyncio.run(module.try_handle_async(dispatch, force_mock=True))
    assert result is None
    module.refine.assert_awaited_once_with(dispatch, weak, force_mock=True)


@pytest.mark.parametrize("purpose,minimum,maximum", [
    ("帮我建一个销售复盘群，最多2位Agent。", 1, 2),
    ("帮我建一个销售复盘群，最多3位Agent。", 1, 3),
    ("帮我建一个销售复盘群，至少2位，最多4位Agent。", 2, 4),
    ("帮我建一个销售复盘群，恰好2位Agent。", 2, 2),
])
def test_initial_upper_bound_does_not_authorize_an_invented_lower_bound(context, purpose, minimum, maximum):
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
    service, _ = context
    analysis = LLMGroupFormationAnalysis(decision="start_group_formation", confidence=.99,
        required_capability_ids=["data_analysis", "report_generation"],
        constraints={"minAgents": 2, "maxAgents": maximum})
    service.language_interpreter = SimpleNamespace(minimum_confidence=.72,
        interpret_request=AsyncMock(return_value=(analysis, {"provider": "mock", "llm_called": False})))
    if minimum != 2:
        with pytest.raises(ValueError, match="llm_lower_bound_not_authorized"):
            asyncio.run(service.create_session_async({"purpose": purpose, "requesterId": "alice"}))
        return
    result = asyncio.run(service.create_session_async({"purpose": purpose, "requesterId": "alice"}))
    assert result.brief.constraints.min_agents == minimum
    assert result.brief.constraints.max_agents == maximum
