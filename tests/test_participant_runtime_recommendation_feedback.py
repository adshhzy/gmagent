"""Recommendation failure is not a failed count edit or permission to repeat it."""
import asyncio
import pytest

from gmagent.group_formation.participant_agents import ParticipantRecommendationError
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup, send
from test_group_formation_participants_core import core_fixture
from test_participant_continuation_integration import message
from test_participant_operation_integration import _draft, _op, _operations


def test_successful_count_survives_recommendation_timeout_and_retry(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    _operations(monkeypatch, [_op("count", "增加两个Agent", target="agent", mode="delta", value=2)])
    resolver = core.participant_formation_service.agent_resolver
    original = resolver.recommend
    calls = []

    async def recommend(context, purpose, maximum, **kwargs):
        calls.append(kwargs.get("target_count"))
        if len(calls) == 1:
            raise ParticipantRecommendationError("interpretation", "semantic_timeout", retryable=True,
                                               exception_type="TimeoutError", latency_ms=1000)
        return await original(context, purpose, maximum, **kwargs)

    monkeypatch.setattr(resolver, "recommend", recommend)

    async def run():
        initial = _draft(await core.ingest_group_formation_event(message(1, "建一个群讨论销售复盘，拉上韩舟")))
        failed = _draft(await core.ingest_group_formation_event(message(2, "增加两个Agent", live_parse=True)))
        assert failed["targetAgents"] == 2 and failed["agentPolicy"] == "requested"
        assert failed["agentRecommendation"] is None
        assert failed["participants"] == initial["participants"]
        assert failed["routingTrace"]["recommendationFailure"]["code"] == "semantic_timeout"
        assert "2" in failed["agentRecommendationError"] and "超时" in failed["agentRecommendationError"]
        assert "检查总成员名额" not in failed["agentRecommendationError"]
        retry_event = message(3, "重新推荐Agent")
        retried = _draft(await core.ingest_group_formation_event(retry_event))
        assert retried["targetAgents"] == 2 and retried["agentRecommendation"]
        assert retried["agentRecommendationError"] is None
        assert retried["participants"] == initial["participants"]
        assert calls == [2, 2]
        replayed = _draft(await core.ingest_group_formation_event(retry_event))
        assert replayed == retried and calls == [2, 2]

    asyncio.run(run())


@pytest.mark.parametrize("failure", [ValueError("secret in failure must never appear"), RuntimeError("private-url")])
def test_unknown_adapter_exception_is_sanitized_and_persisted(setup, failure):
    service, context, _ = setup
    before, _ = send(service, context)

    class Resolver:
        async def recommend(self, *args, **kwargs):
            raise failure

    service.agent_resolver = Resolver()
    edit = ParticipantEdit(action="edit", agent_policy="requested", refresh_agents=True, target_agents=2)
    recommendation = asyncio.run(service.prepare_agent_recommendation(context, before, edit))
    assert recommendation is None
    detail = edit._recommendation_failure
    assert detail["stage"] == "preparation"
    assert str(failure) not in str(detail)
    assert "message" not in detail


def test_only_real_insufficient_member_slots_report_quantity_problem(setup):
    service, context, _ = setup
    before, _ = send(service, context)
    service.agent_resolver = object()  # Capacity is checked before any provider call.
    edit = ParticipantEdit(action="edit", agent_policy="requested", refresh_agents=True,
                           target_agents=2, max_total_members=3)
    assert asyncio.run(service.prepare_agent_recommendation(context, before, edit)) is None
    detail = edit._recommendation_failure
    assert detail["code"] == "quantity_conflict" and detail["retryable"] is False
