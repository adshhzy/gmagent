from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.provisioning import GroupProvisioningService, MockGroupProvisioningAdapter
from gmagent.group_formation.schema import (
    GroupFormationFeedbackRequest, GroupFormationSession,
    GroupFormationSessionCreateRequest, GroupFormationSelectionRequest,
)
from gmagent.group_formation.service import GroupFormationService
from gmagent.integration_store import IntegrationStore
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
from gmagent.scenarios.module_runtime import ScenarioDispatchContext


ROOT = Path(__file__).resolve().parents[1]


def _context(text: str, **changes: object) -> ScenarioDispatchContext:
    return replace(ScenarioDispatchContext(
        tenant_id="demo-tenant", platform="demo-platform", origin_group_key="demo-room",
        requester_id="support-mike", requester_name="Support-Mike", requester_type="human",
        requester_permissions=(), message_id="feedback-message", text=text,
    ), **changes)


@pytest.fixture
def module(tmp_path: Path):
    store = IntegrationStore(tmp_path / "resume.sqlite3")
    formation = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store, None)
    provisioning = GroupProvisioningService(formation, store, MockGroupProvisioningAdapter(store=store))
    result = GroupFormationScenarioModule(formation, provisioning)
    try:
        yield result
    finally:
        store.close()


def _create(module: GroupFormationScenarioModule, source: str = "initial-message", **changes: object):
    return module.formation_service.create_session(GroupFormationSessionCreateRequest.model_validate({
        "tenantId": "demo-tenant", "platform": "demo-platform", "originGroupKey": "demo-room",
        "requesterId": "support-mike", "sourceMessageId": source,
        "purpose": "帮我建 Agent 群分析销售指标并生成报告",
        "requiredCapabilityIds": ["data_analysis", "report_generation"],
        "constraintOverrides": {"minAgents": 1, "maxAgents": 4, "maxEstimatedCost": 50, "networkAccess": "forbidden"},
        **changes,
    }))


@pytest.mark.parametrize("text", [
    "人数上限调整为2 位。", "人数上限调整为4 位。", "人数上限调整为3位。",
    "请把人数上限设成三位。", "给必需职责再补充独立质量复核。", "把可选分工改成必需职责。",
])
def test_unthreaded_explicit_fields_rejoin_persisted_session_after_chat(module, text):
    session = _create(module)
    assert module.precheck(_context("今天天气如何？", message_id="weather")) is None
    # A fresh adapter has no last-message memory. The persisted session is the authority.
    reloaded = GroupFormationScenarioModule(module.formation_service, module.provisioning_service)
    claim = reloaded.precheck(_context(text))
    assert claim is not None
    assert claim.action == "session_feedback"
    assert claim.parameters["session"].id == session.id
    assert module.formation_service.get_session(session.id).revision == session.revision


@pytest.mark.parametrize("text", ["返回建群流程", "回到刚才的组队方案。", "继续之前的建群会话", "继续建群"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_explicit_resume_redisplays_without_resetting_selection_or_creating_group(module, text, asynchronous):
    session = _create(module)
    selected = module.formation_service.select_recommendation(session.id, GroupFormationSelectionRequest(
        expected_revision=session.revision, actor_id=session.requester_id,
        recommendation_id=session.current_recommendation.recommendations[0].id, source_message_id="selection",
    ))
    before = selected.model_dump()
    module.formation_service.respond_to_feedback_async = AsyncMock(side_effect=AssertionError("resume is not interpretation"))
    module.provisioning_service.confirm_session = lambda *a, **k: pytest.fail("resume is not confirmation")
    assert module.precheck(_context("今天吃什么？")) is None
    context = _context(text)
    claim = module.precheck(context)
    assert claim is not None and claim.action == "resume_session"
    result = asyncio.run(module.handle_async(context, claim)) if asynchronous else module.handle(context, claim)
    assert result.route == "group_formation"
    assert result.decision.state_effect == "none"
    assert result.compatibility_payload["groupFormation"]["selectedRecommendationId"] == selected.selected_recommendation_id
    assert result.compatibility_payload["groupFormationDialogue"]["kind"] == "explanation"
    assert module.formation_service.get_session(session.id).model_dump() == before
    module.formation_service.respond_to_feedback_async.assert_not_called()


@pytest.mark.parametrize("text", ["继续", "好的", "A", "今天天气如何？", "周末吃火锅吗？", "会议几点开始？"])
def test_ordinary_chat_and_bare_acknowledgements_do_not_claim_session(module, text):
    session = _create(module)
    module.formation_service.respond_to_feedback_async = AsyncMock(side_effect=AssertionError("ordinary chat is not formation"))
    before = session.model_dump()
    context = _context(text)
    assert module.precheck(context) is None
    assert module.try_handle(context) is None
    assert asyncio.run(module.try_handle_async(context)) is None
    assert module.formation_service.get_session(session.id).model_dump() == before
    module.formation_service.respond_to_feedback_async.assert_not_called()


@pytest.mark.parametrize("text", ["返回建群流程", "人数上限调整为2 位。", "给必需职责再补充质量复核。"])
@pytest.mark.parametrize("scope", ["other_user", "other_group", "unknown_reply", "other_users_reply", "multiple_sessions", "nonhuman", "attachment"])
def test_resume_does_not_guess_or_cross_scope(module, text, scope):
    first = _create(module)
    context = _context(text)
    if scope == "other_user":
        context = replace(context, requester_id="someone-else")
    elif scope == "other_group":
        context = replace(context, origin_group_key="another-room")
    elif scope == "unknown_reply":
        context = replace(context, reply_to_message_id="unrelated-weather-message")
    elif scope == "other_users_reply":
        _create(module, "another-users-formation", requesterId="other")
        context = replace(context, reply_to_message_id="another-users-formation")
    elif scope == "multiple_sessions":
        _create(module, "second-formation")
    elif scope == "nonhuman":
        context = replace(context, requester_type="agent")
    else:
        context = replace(context, has_attachments=True)
    claim = module.precheck(context)
    assert claim is None or "session" not in claim.parameters
    assert module.formation_service.get_session(first.id).revision == first.revision


def test_exact_reply_can_resume_correct_session_when_two_are_active(module):
    first = _create(module)
    second = _create(module, "second-formation")
    claim = module.precheck(_context("返回建群流程", reply_to_message_id="initial-message"))
    assert claim is not None and claim.action == "resume_session"
    assert claim.parameters["session"].id == first.id
    assert claim.parameters["session"].id != second.id


@pytest.mark.parametrize("text", ["返回建群流程", "继续建群", "继续之前的建群会话"])
def test_resume_without_session_never_starts_a_new_one(module, text):
    assert module.precheck(_context(text)) is None
    assert module.try_handle(_context(text)) is None
    assert asyncio.run(module.try_handle_async(_context(text))) is None


@pytest.mark.parametrize("state", ["cancelled", "expired"])
def test_resume_does_not_reactivate_inactive_session(module, monkeypatch, state):
    session = _create(module)
    if state == "cancelled":
        module.formation_service.apply_feedback(session.id, GroupFormationFeedbackRequest(
            expected_revision=session.revision, actor_id=session.requester_id,
            source_message_id="cancel", text="取消",
        ))
    else:
        monkeypatch.setattr(GroupFormationSession, "is_expired_at", lambda self, now=None: True)
    assert module.precheck(_context("返回建群流程", reply_to_message_id="initial-message")) is None
    assert module.formation_service.get_session(session.id).status == state


@pytest.mark.parametrize("change", ["another_session", "cancelled", "other_user"])
def test_resume_rechecks_scope_and_activity_between_precheck_and_handle(module, change):
    session = _create(module)
    context = _context("返回建群流程")
    claim = module.precheck(context)
    assert claim is not None
    if change == "another_session":
        _create(module, "second-formation")
    elif change == "cancelled":
        module.formation_service.apply_feedback(session.id, GroupFormationFeedbackRequest(
            expected_revision=session.revision, actor_id=session.requester_id,
            source_message_id="cancel", text="取消",
        ))
    else:
        context = replace(context, requester_id="other-user")
    assert module.handle(context, claim) is None
    assert asyncio.run(module.handle_async(context, claim)) is None


def test_resume_with_an_edit_is_not_swallowed_by_readonly_navigation(module):
    session = _create(module)
    claim = module.precheck(_context("回到建群方案，同时预算调整为30元。"))
    assert claim is not None and claim.action == "session_feedback"
    assert claim.parameters["session"].id == session.id
