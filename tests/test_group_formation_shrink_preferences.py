"""A new headcount limit replaces old growth preferences, not hard floors."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import create_default_group_formation_service
from gmagent.integration_store import IntegrationStore


@pytest.fixture
def service(tmp_path):
    store = IntegrationStore(tmp_path / "shrink.sqlite3")
    result = create_default_group_formation_service(store)
    result.language_interpreter = SimpleNamespace(interpret_feedback=AsyncMock(
        side_effect=AssertionError("Literal headcounts must not need the model")))
    yield result
    store.close()


def previous_session(service, source="加入更多的 Agent", minimum=4):
    request = GroupFormationSessionCreateRequest(purpose="分析销售数据并撰写复盘报告", requester_id="alice",
        required_capability_ids=["data_analysis", "content_writing", "report_generation", "quality_review"],
        constraint_overrides={"minAgents": minimum, "maxAgents": 4, "maxEstimatedCost": 100,
                              "networkAccess": "forbidden"})
    recommendation = service.recommend(request)
    if source is None:
        recommendation.brief.constraint_sources.pop("constraints.minAgents", None)
    else:
        recommendation.brief.constraint_sources["constraints.minAgents"] = source
    return service.create_prepared_session(request, recommendation)


def respond(service, session, text, source="shrink"):
    return asyncio.run(service.respond_to_feedback_async(session.id, {
        "actorId": "alice", "expectedRevision": session.revision, "text": text, "sourceMessageId": source,
    }))


@pytest.mark.parametrize("source", ["加入更多的 Agent", "再加1个Agent", "给我一个4个成员的方案", "改成恰好4位 Agent",
                                    "structured LLM feedback interpretation", None])
@pytest.mark.parametrize("text,maximum", [("最多两个", 2), ("现在把Agent上限改为2个", 2), ("人数上限调整为3位。", 3)])
def test_new_upper_bound_replaces_historical_size_preference(service, source, text, maximum):
    old = previous_session(service, source)
    result = respond(service, old, text)
    assert result.kind == "updated"
    new = result.session
    assert new.id == old.id and new.revision == old.revision + 1
    assert (new.brief.constraints.min_agents, new.brief.constraints.max_agents) == (1, maximum)
    assert new.brief.required_capabilities == old.brief.required_capabilities
    assert new.brief.constraints.max_estimated_cost == 100
    assert new.brief.constraints.network_access == "forbidden"
    assert all(len(team.agents) <= maximum for team in new.current_recommendation.recommendations)
    assert "已按新的上限解除" in result.content
    service.language_interpreter.interpret_feedback.assert_not_awaited()
    events = service.get_session(new.id, include_history=True).events
    event = next(item for item in events if item.get("source_message_id") == "shrink")
    assert event["payload"]["memberBoundReconciliation"]["previousMinimum"] == 4
    assert event["payload"]["memberBoundReconciliation"]["effectiveMinimum"] == 1
    replay = respond(service, new, text)
    assert replay.session.model_dump() == new.model_dump()


@pytest.mark.parametrize("source", ["人数下限调整为4位", "至少4位Agent", "explicit_api_override"])
def test_independent_explicit_minimum_has_actionable_conflict(service, source):
    old = previous_session(service, source)
    result = respond(service, old, "人数上限调整为2位")
    assert result.kind == "clarification"
    assert result.session.model_dump() == old.model_dump()
    assert "至少 4 位与最多 2 位不能同时满足" in result.content
    assert "改成恰好2位 Agent" in result.content
    assert "当前仍为 4–4 位" in result.content


def test_feasible_upper_edit_does_not_discard_existing_lower_bound(service):
    old = previous_session(service, "加入更多的 Agent", minimum=2)
    result = respond(service, old, "人数上限调整为3位")
    assert result.kind == "updated"
    assert (result.session.brief.constraints.min_agents, result.session.brief.constraints.max_agents) == (2, 3)
    assert "已按新的上限解除" not in result.content


@pytest.mark.parametrize("text", ["人数下限设为4位，人数上限设为2位", "假设人数上限调整为2位会怎样？",
    "人数上限调整为2位，但先不要执行", "人数下限保持不变，人数上限调整为2位",
    "下限不要动，Agent上限改为2个", "下限维持原样，Agent上限改为2个", "下限照旧，Agent上限改为2个"])
def test_same_turn_conflicts_and_readonly_do_not_release_old_preference(service, text):
    old = previous_session(service)
    result = respond(service, old, text)
    assert result.kind == "clarification"
    assert result.session.model_dump() == old.model_dump()


def test_synchronous_feedback_uses_the_same_reconciliation(service):
    old = previous_session(service)
    new = service.apply_feedback(old.id, {"actorId": "alice", "expectedRevision": old.revision,
        "text": "人数上限调整为2位", "sourceMessageId": "sync"})
    assert (new.brief.constraints.min_agents, new.brief.constraints.max_agents) == (1, 2)
    assert new.brief.required_capabilities == old.brief.required_capabilities


def test_partial_result_distinguishes_successful_shrink_from_coverage_gap(service):
    old = previous_session(service)
    result = respond(service, old, "最多两个")
    assert result.kind == "updated"
    assert "当前人数限制已生效" in result.content
    assert "原分工要求已保留" in result.content
    assert "不能直接确认建群" in result.content


@pytest.mark.parametrize("source", ["explicit_api_override", "至少2位Agent"])
def test_growth_does_not_erase_an_earlier_independent_floor(service, source):
    original = previous_session(service, source, minimum=2)
    grown = service.apply_feedback(original.id, {"actorId": "alice", "expectedRevision": original.revision,
        "text": "再加1个Agent", "sourceMessageId": "grow"})
    assert grown.brief.constraints.min_agents == 4
    rejected = respond(service, grown, "Agent上限改为1个")
    assert rejected.kind == "clarification"
    assert rejected.session.model_dump() == grown.model_dump()
    restored = respond(service, grown, "Agent上限改为3个", source="feasible-shrink")
    assert restored.kind == "updated"
    assert (restored.session.brief.constraints.min_agents, restored.session.brief.constraints.max_agents) == (2, 3)
    assert restored.session.brief.constraint_sources["constraints.minAgents"] == source


def test_explicit_exact_size_replaces_earlier_floor_then_can_be_shrunk(service):
    original = previous_session(service, "至少2位Agent", minimum=2)
    exact = respond(service, original, "给我一个4个成员的方案", source="exact").session
    result = respond(service, exact, "Agent上限改为1个")
    assert result.kind == "updated"
    assert (result.session.brief.constraints.min_agents, result.session.brief.constraints.max_agents) == (1, 1)


def test_missing_history_does_not_silently_release_a_potential_floor(service, monkeypatch):
    original = previous_session(service)
    monkeypatch.setattr(service.store, "list_formation_recommendations", lambda *args, **kwargs: [])
    result = respond(service, original, "Agent上限改为2个")
    assert result.kind == "clarification"
    assert result.session.model_dump() == original.model_dump()


def test_growth_conflict_suggests_the_requested_larger_size_not_the_old_limit(service):
    old = previous_session(service, "给我一个4个成员的方案")
    result = respond(service, old, "加入更多的 Agent")
    assert result.kind == "clarification"
    assert "改成恰好5位 Agent" in result.content
    assert result.session.model_dump() == old.model_dump()
