"""Operation-protocol acceptance at the real standalone IM/module boundary.

Only the operation LLM response is stubbed. Directory, recommendations, draft
repository, revision fencing, outbox and mock group registration are real local
implementations, so these are not model-quality measurements.
"""
from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, patch

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from test_group_formation_participants_core import core_fixture
from test_participant_continuation_integration import card_id, message, stored


MIXED_START = "拉韩舟建一个复盘群，加入数据分析Agent"


def _operations(monkeypatch, *results):
    calls = []
    pending = list(results)

    async def interpret(payload, **kwargs):
        calls.append((payload, kwargs))
        assert pending, "Unexpected duplicate semantic LLM call"
        result = pending.pop(0)
        if isinstance(result, list):
            result = {"route": "related", "draft": 1, "ops": result}
        return OperationResult.model_validate(result), {
            "usage": {"input_tokens": 400, "output_tokens": 50},
        }

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", interpret)
    return calls


def _op(kind, evidence, **kwargs):
    return {"op": kind, "evidence": evidence, **kwargs}


def _draft(response):
    assert response["handled"] is True
    return response["analysis"]["groupDraft"]


def _three_choice_directory(core, monkeypatch):
    """Three real candidate records with quality/cost tradeoffs, not fake teams."""
    directory = core.participant_formation_service.agent_resolver.service.directory
    snapshot = directory.snapshot().model_copy(deep=True)
    base = next(a for a in snapshot.agents if a.id == "agent-data")
    agents = []
    for index, quality in enumerate((0.5, 0.75, 1.0), 1):
        agent = base.model_copy(deep=True)
        agent.id = f"operation-data-{index}"
        agent.display_name = f"OperationDataAgent{index}"
        agent.capabilities = [c.model_copy(deep=True) for c in base.capabilities if c.id == "data_analysis"]
        agent.capabilities[0].level = quality
        agent.quality.success_rate_30d = quality
        agent.quality.reliability_score = quality
        agent.pricing.estimated_cost_per_run = float(index)
        agents.append(agent)
    snapshot.agents = agents
    snapshot.version = "operation-integration-three-choices"
    monkeypatch.setattr(directory, "snapshot", lambda: snapshot.model_copy(deep=True))


@pytest.mark.parametrize("text", [
    "考虑到我们需要更完整的技术洞察，Agent的数目上限改为4",
    "Agent的数量上限请调整成四个，谢谢",
])
def test_semantic_agent_maximum_updates_draft_before_recommendation(tmp_path, monkeypatch, text):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch, [
        _op("count", text, target="agent", mode="max", value=4),
    ])

    async def run():
        start = message(1, MIXED_START)
        initial = _draft(await core.ingest_group_formation_event(start))
        assert initial["maxAgents"] == 3
        changed = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert changed["maxAgents"] == 4
        assert changed["agentRecommendation"]["brief"]["constraints"]["maxAgents"] == 4
        assert changed["targetAgents"] is None
        assert {p["directoryId"] for p in changed["participants"] if p["kind"] == "human"} == {"owner", "supply"}
        assert changed["routingTrace"]["protocol"] == "participant-operations/1"
        assert changed["routingTrace"]["outputTokens"] == 50
        assert len(calls) == 1
        assert calls[0][1]["max_output_tokens"] <= 1024
        assert calls[0][1]["retry_limit"] == 0

    asyncio.run(run())


def test_semantic_exact_count_is_distinct_from_ceiling_and_reaches_recommender(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "Agent的数目增加到4个"
    calls = _operations(monkeypatch, [
        _op("count", text, target="agent", mode="exact", value=4),
    ])

    async def run():
        await core.ingest_group_formation_event(message(1, MIXED_START))
        changed = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert changed["targetAgents"] == 4
        assert changed["maxAgents"] == 3 and changed["maxAgentsSource"] == "default"
        constraints = changed["agentRecommendation"]["brief"]["constraints"]
        assert constraints["minAgents"] == constraints["maxAgents"] == 4
        proposals = changed["agentRecommendation"]["recommendations"]
        assert proposals and all(len(item["agents"]) == 4 for item in proposals)
        assert changed["status"] == "needs_input" and changed["groupKey"] is None
        assert len(calls) == 1

    asyncio.run(run())


def test_lower_maximum_releases_old_exact_size_instead_of_creating_conflict(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    exact_text, max_text = "Agent的数目增加到4个", "Agent的数量上限降低为2个"
    calls = _operations(monkeypatch,
        [_op("count", exact_text, target="agent", mode="exact", value=4)],
        [_op("count", max_text, target="agent", mode="max", value=2)],
    )

    async def run():
        await core.ingest_group_formation_event(message(1, MIXED_START))
        exact = _draft(await core.ingest_group_formation_event(message(2, exact_text, live_parse=True)))
        assert exact["targetAgents"] == 4
        lowered = _draft(await core.ingest_group_formation_event(message(3, max_text, live_parse=True)))
        assert lowered["maxAgents"] == exact["maxAgents"] and lowered["targetAgents"] == 4
        assert lowered["agentRecommendation"] == exact["agentRecommendation"]
        assert any("冲突" in item for item in lowered["issues"])
        assert lowered["groupKey"] is None
        assert len(calls) == 2

    asyncio.run(run())


def test_semantic_count_only_reuses_purpose_interpretation_for_exact_max_and_lowering(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    texts = ("Agent的数目增加到4个", "Agent的数目上限改为4", "撤回Agent目标，Agent的数量上限降低为2个")
    calls = _operations(monkeypatch,
        [_op("count", texts[0], target="agent", mode="exact", value=4)],
        [_op("count", texts[1], target="agent", mode="max", value=4)],
        [_op("count", "撤回Agent目标", target="agent", mode="clear_target"),
         _op("count", "Agent的数量上限降低为2个", target="agent", mode="max", value=2)],
    )

    def interpretation_signature(recommendation):
        trace = copy.deepcopy(recommendation["brief"]["interpretationTrace"])
        trace.get("stageLatencyMs", {}).pop("recommendation", None)
        return trace

    async def run():
        initial = _draft(await core.ingest_group_formation_event(message(1, MIXED_START)))
        resolver = core.participant_formation_service.agent_resolver
        before = copy.deepcopy(initial["agentRecommendation"])
        with patch.object(resolver.service, "recommend_async", side_effect=AssertionError("count-only must not reinterpret purpose")) as interpret_purpose:
            exact = _draft(await core.ingest_group_formation_event(message(2, texts[0], live_parse=True)))
            maximum = _draft(await core.ingest_group_formation_event(message(3, texts[1], live_parse=True)))
            lower = _draft(await core.ingest_group_formation_event(message(4, texts[2], live_parse=True)))
        assert interpret_purpose.call_count == 0
        assert exact["maxAgents"] == 3 and exact["maxAgentsSource"] == "default"
        assert maximum["maxAgents"] == 4 and maximum["maxAgentsSource"] == "explicit"
        for current in (exact, maximum):
            assert current["targetAgents"] == 4
            rec = current["agentRecommendation"]
            assert rec["brief"]["constraints"]["minAgents"] == rec["brief"]["constraints"]["maxAgents"] == 4
            assert rec["recommendations"] and all(len(p["agents"]) == 4 for p in rec["recommendations"])
        assert lower["maxAgents"] == 2 and lower["targetAgents"] is None
        assert lower["agentRecommendation"]["brief"]["constraints"]["maxAgents"] == 2
        assert lower["agentRecommendation"]["brief"]["constraints"]["minAgents"] <= 2
        for current in (exact, maximum, lower):
            assert current["agentRecommendation"]["generatedAt"] != before["generatedAt"]
            assert interpretation_signature(current["agentRecommendation"]) == interpretation_signature(before)
            assert current["agentRecommendation"]["brief"]["requiredCapabilities"] == before["brief"]["requiredCapabilities"]
        assert initial["agentRecommendation"] == before
        assert len(calls) == 3

    asyncio.run(run())


def test_count_with_purpose_change_still_reinterprets_instead_of_using_old_brief(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "群用途改为软件开发评审，Agent的数目上限改为4"
    calls = _operations(monkeypatch, [
        _op("set", "群用途改为软件开发评审", target="purpose", value="软件开发评审"),
        _op("count", "Agent的数目上限改为4", target="agent", mode="max", value=4),
    ])

    async def run():
        await core.ingest_group_formation_event(message(1, MIXED_START))
        resolver = core.participant_formation_service.agent_resolver
        original = resolver.service.recommend_async
        with patch.object(resolver.service, "recommend_async", wraps=original) as interpret_purpose:
            result = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert interpret_purpose.await_count == 1
        assert "当前群用途已改为：软件开发评审" in interpret_purpose.call_args.args[0].purpose
        assert result["purpose"] == "软件开发评审" and result["maxAgents"] == 4
        assert result["agentRecommendation"] is not None and len(calls) == 1

    asyncio.run(run())


def test_first_agent_count_request_without_cached_brief_still_interprets_purpose(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "Agent的数目增加到4个"
    calls = _operations(monkeypatch, [_op("count", text, target="agent", mode="exact", value=4)])

    async def run():
        initial = _draft(await core.ingest_group_formation_event(message(1, "拉韩舟建一个复盘群")))
        assert initial["agentRecommendation"] is None
        resolver = core.participant_formation_service.agent_resolver
        original = resolver.service.recommend_async
        with patch.object(resolver.service, "recommend_async", wraps=original) as interpret_purpose:
            result = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert interpret_purpose.await_count == 1
        assert result["targetAgents"] == 4 and result["agentRecommendation"] is not None
        assert len(calls) == 1

    asyncio.run(run())


def test_delta_without_selected_count_does_not_treat_ceiling_as_current_count(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "再加两个Agent"
    calls = _operations(monkeypatch, [_op("count", text, target="agent", mode="delta", value=2)])

    async def run():
        initial = await core.ingest_group_formation_event(message(1, MIXED_START))
        before = _draft(initial)
        resolver = core.participant_formation_service.agent_resolver
        with patch.object(resolver, "recommend", side_effect=AssertionError("unknown count base must not recommend")):
            result = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert result["targetAgents"] is None and result["maxAgents"] == before["maxAgents"] == 3
        assert result["agentRecommendation"] == before["agentRecommendation"]
        assert result["selectedAgentIds"] == []
        assert "上限" in result["issues"][0] and "已有数量" in result["issues"][0]
        assert result["groupKey"] is None and len(calls) == 1

    asyncio.run(run())


def test_operation_clarification_keeps_stored_question_revision_without_answer_loss(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch, {"route": "ambiguous", "draft": 1, "ask": "count"})

    async def run():
        start = message(1, "帮忙建一个群")
        initial = await core.ingest_group_formation_event(start)
        before = stored(core, initial, start)
        result = await core.ingest_group_formation_event(
            message(2, "先缓缓，那个数量还需要考虑", reply=card_id(core, initial), live_parse=True))
        draft = _draft(result)
        current = stored(core, result, start)
        # A non-mutating hesitation is a response, not a new draft version.
        assert current.model_dump() == before.model_dump()
        assert current.last_related_at == before.last_related_at
        assert current.references == before.references and current.purpose == before.purpose
        assert draft["pendingQuestions"]
        assert {q["field"] for q in draft["pendingQuestions"]} == {q["field"] for q in initial["analysis"]["groupDraft"]["pendingQuestions"]}
        assert all(q["revision"] == draft["revision"] for q in draft["pendingQuestions"])
        assert all(f":{draft['revision']}:" in q["id"] for q in draft["pendingQuestions"])
        assert "上限" in draft["issues"][0] and "姓名" not in draft["issues"][0]
        assert len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("text,kind", [
    ("为什么推荐这些Agent，有什么理由？", "why"),
    ("请比较一下现在这些方案有什么区别", "compare"),
    ("现在建群的名单和进度怎么样？", "status"),
])
def test_operation_query_is_read_only_and_never_regenerates_recommendations(tmp_path, monkeypatch, text, kind):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch, [_op("query", text, mode=kind)])

    async def run():
        start = message(1, MIXED_START)
        initial = await core.ingest_group_formation_event(start)
        before = stored(core, initial, start).model_dump()
        resolver = core.participant_formation_service.agent_resolver
        with patch.object(resolver, "recommend", side_effect=AssertionError("query must not recommend")):
            response = await core.ingest_group_formation_event(
                message(2, text, reply=card_id(core, initial), live_parse=True))
        result = _draft(response)
        assert result["revision"] == before["revision"]
        assert result["lastRelatedAt"] == before["last_related_at"]
        assert result["routingTrace"]["readOnly"] is True
        assert "未" in result["operationNotice"]
        if kind == "status":
            assert all(p["displayName"] in result["operationNotice"] for p in result["participants"])
        assert stored(core, response, start).model_dump() == before
        assert len(calls) == 1

    asyncio.run(run())


def test_zero_padded_selection_and_creation_compound_is_mock_and_replay_safe(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    _three_choice_directory(core, monkeypatch)
    text = "选方案03，建群吧"
    calls = _operations(monkeypatch, [
        _op("select", "选方案03", value=3),
        _op("control", "建群吧", mode="create"),
    ])

    async def run():
        first = await core.ingest_group_formation_event(message(1, MIXED_START))
        proposals = _draft(first)["agentRecommendation"]["recommendations"]
        assert len(proposals) >= 3
        selection = message(2, text, live_parse=True)
        final = _draft(await core.ingest_group_formation_event(selection))
        assert final["selectedAgentRecommendationId"] == proposals[2]["id"]
        assert final["status"] == "created" and final["executionMode"] == "mock"
        assert final["groupKey"]
        new_runtime = core.get_runtime(final["groupKey"])
        assert new_runtime.metadata["provisioningMode"] == "mock"
        assert {p["actor_type"] for p in new_runtime.group_members} == {"human", "agent"}
        replay = _draft(await core.ingest_group_formation_event(selection))
        again = _draft(await core.ingest_group_formation_event(message(3, "确认建群")))
        assert replay["groupKey"] == again["groupKey"] == final["groupKey"]
        assert replay["revision"] == again["revision"] == final["revision"]
        assert len(calls) == 1

    asyncio.run(run())


def test_selection_with_unknown_people_reports_partial_success_without_latent_creation(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    _three_choice_directory(core, monkeypatch)
    calls = _operations(monkeypatch, [
        _op("select", "选方案03", value=3),
        _op("control", "建群吧", mode="create"),
    ])

    async def run():
        await core.ingest_group_formation_event(message(1, MIXED_START))
        unknown = _draft(await core.ingest_group_formation_event(message(2, "拉上黄挺和查勇")))
        assert {u["reference"] for u in unknown["unresolved"]} == {"黄挺", "查勇"}
        final = _draft(await core.ingest_group_formation_event(message(3, "选方案03，建群吧", live_parse=True)))
        assert final["selectedAgentRecommendationId"] == unknown["agentRecommendation"]["recommendations"][2]["id"]
        assert final["status"] == "needs_input" and final["groupKey"] is None
        assert "已选择方案 03" in final["operationNotice"] and "尚未建群" in final["operationNotice"]
        assert {u["reference"] for u in final["unresolved"]} == {"黄挺", "查勇"}
        assert all(p["invitationStatus"] == "not_sent" for p in final["participants"])
        resolved = _draft(await core.ingest_group_formation_event(message(4, "去掉黄挺、查勇")))
        assert resolved["status"] == "ready" and resolved["groupKey"] is None
        assert len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("text,mode", [("多给我几套Agent推荐方案", "more"), ("这些不够合适，换一批Agent方案", "refresh")])
def test_more_or_refresh_reuses_brief_and_preserves_participant_constraints(tmp_path, monkeypatch, text, mode):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch, [_op("recommend", text, mode=mode)])

    async def run():
        initial = await core.ingest_group_formation_event(message(1, MIXED_START + "，Agent上限改为2，最多2人，总共最多4个成员"))
        before = _draft(initial)
        resolver = core.participant_formation_service.agent_resolver
        with patch.object(resolver.service, "recommend_async", side_effect=AssertionError("cached brief must not invoke recommender LLM")) as recommend_llm:
            result = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert result["agentRecommendation"] is not None
        assert recommend_llm.call_count == 0
        assert (result["maxAgents"], result["maxHumans"], result["maxTotalMembers"]) == (2, 2, 4)
        assert result["references"] == before["references"]
        assert result["targetAgents"] == before["targetAgents"]
        brief = result["agentRecommendation"]["brief"]
        old_brief = before["agentRecommendation"]["brief"]
        assert brief["constraints"] == old_brief["constraints"]
        if mode == "more":
            assert brief["maxRecommendations"] > old_brief["maxRecommendations"]
        else:
            assert brief["recommendationPage"] == old_brief["recommendationPage"] + 1
        assert len(calls) == 1

    asyncio.run(run())


def test_natural_pause_resume_preserves_business_state_and_selected_members(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    pause_text, resume_text = "建群这件事先缓缓", "刚才那个建群我们接着来"
    calls = _operations(monkeypatch,
        [_op("control", pause_text, mode="pause")],
        [_op("control", resume_text, mode="resume")],
    )

    async def run():
        first = await core.ingest_group_formation_event(message(1, MIXED_START))
        selected = await core.ingest_group_formation_event(message(2, "选择第1个Agent方案"))
        before = _draft(selected)
        paused = await core.ingest_group_formation_event(message(3, pause_text, reply=card_id(core, selected), live_parse=True))
        p = _draft(paused)
        resumed = _draft(await core.ingest_group_formation_event(message(4, resume_text, reply=card_id(core, paused), live_parse=True)))
        assert p["dialogueState"] == "paused" and resumed["dialogueState"] == "active"
        for key in ("status", "references", "participants", "selectedAgentIds", "agentRecommendation", "maxAgents", "groupKey"):
            assert p[key] == resumed[key] == before[key]
        assert p["status"] == "ready" and not p["groupKey"]
        assert len(calls) == 2

    asyncio.run(run())


def test_old_card_compound_selection_and_confirmation_never_reaches_llm_or_executes(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch)

    async def run():
        start = message(1, MIXED_START)
        first = await core.ingest_group_formation_event(start)
        old_card = card_id(core, first)
        changed = await core.ingest_group_formation_event(message(2, "Agent上限改为2"))
        before = stored(core, changed, start).model_dump()
        result = _draft(await core.ingest_group_formation_event(message(3, "选方案03，建群吧", reply=old_card, live_parse=True)))
        assert "旧版" in result["issues"][0]
        assert result["groupKey"] is None and result["status"] != "created"
        assert stored(core, changed, start).model_dump() == before
        assert calls == []

    asyncio.run(run())


def test_operation_edits_bypass_generic_intent_and_unrelated_falls_through_once(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "Agent的数目上限改为4"
    calls = _operations(monkeypatch,
        [_op("count", text, target="agent", mode="max", value=4)],
        {"route": "unrelated"},
    )

    async def run():
        start = message(1, MIXED_START)
        initial = await core.ingest_group_formation_event(start)
        runtime = core.get_runtime(initial["group"]["groupKey"])
        with patch.object(runtime.engine, "ingest_message", side_effect=AssertionError("operation must bypass generic intent")):
            changed = await core.ingest_group_formation_event(message(2, text, live_parse=True))
        assert _draft(changed)["maxAgents"] == 4
        before = stored(core, changed, start).model_dump()
        fallback = AsyncMock(return_value={"ordinary": True})
        with patch.object(core, "ingest_im_event", fallback):
            unrelated = await core.ingest_group_formation_event(message(3, "午饭就吃面条吧", live_parse=True), fallback_to_core=True)
        assert unrelated == {"ordinary": True}
        assert fallback.await_count == 1
        assert "collaboration.group_formation" in fallback.call_args.kwargs["excluded_special_scenario_types"]
        assert stored(core, changed, start).model_dump() == before
        assert len(calls) == 2

    asyncio.run(run())


def test_polite_agent_ceiling_question_routes_to_operation_and_updates(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "可以把Agent上限调到4个吗？"
    calls = _operations(monkeypatch, [_op("count", text, target="agent", mode="max", value=4)])

    async def run():
        start = message(1, MIXED_START)
        initial = await core.ingest_group_formation_event(start)
        result = _draft(await core.ingest_group_formation_event(message(2, text, live_parse=True)))
        assert result["id"] == _draft(initial)["id"]
        assert result["maxAgents"] == 4 and result["targetAgents"] is None
        assert result["agentRecommendation"]["brief"]["constraints"]["maxAgents"] == 4
        assert result["parserMode"] == "llm_ops" and len(calls) == 1
        assert stored(core, initial, start).max_agents == 4

    asyncio.run(run())


@pytest.mark.parametrize("paused", [False, True])
def test_view_current_roster_is_read_only_without_ttl_or_dialogue_change(tmp_path, monkeypatch, paused):
    core = core_fixture(tmp_path, monkeypatch)
    calls = _operations(monkeypatch, [_op("query", "查看当前名单", mode="status")])

    async def run():
        start = message(1, MIXED_START)
        initial = await core.ingest_group_formation_event(start)
        if paused:
            await core.ingest_group_formation_event(message(2, "暂停建群"))
        before = stored(core, initial, start).model_dump()
        resolver = core.participant_formation_service.agent_resolver
        with patch.object(resolver, "recommend", side_effect=AssertionError("view must not regenerate recommendations")):
            result = _draft(await core.ingest_group_formation_event(message(3, "查看当前名单", live_parse=True)))
        assert result["routingTrace"]["readOnly"] is True
        assert result["revision"] == before["revision"] and result["lastRelatedAt"] == before["last_related_at"]
        assert result["dialogueState"] == before["dialogue_state"]
        assert all(p["displayName"] in result["operationNotice"] for p in result["participants"])
        assert stored(core, initial, start).model_dump() == before
        assert len(calls) == 0  # Exact read-only command avoids a semantic call.

    asyncio.run(run())


def test_human_candidate_query_never_answers_with_agent_proposals(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    text = "这些真人有哪几个可选的同名人选？"
    calls = _operations(monkeypatch, [_op("query", text, target="human", mode="candidates")])

    async def run():
        start = message(1, MIXED_START)
        first = await core.ingest_group_formation_event(start)
        unknown = await core.ingest_group_formation_event(message(2, "拉上黄挺和查勇"))
        before = stored(core, first, start).model_dump()
        assert _draft(unknown)["agentRecommendation"]["recommendations"]
        resolver = core.participant_formation_service.agent_resolver
        with patch.object(resolver, "recommend", side_effect=AssertionError("human query must not recommend Agents")):
            result = _draft(await core.ingest_group_formation_event(message(3, text, live_parse=True)))
        notice = result["operationNotice"]
        assert all(name in notice for name in ("黄挺", "查勇"))
        assert "当前名录暂无匹配" in notice
        assert "方案 01" not in notice and "DataAgent" not in notice
        assert result["routingTrace"]["readOnly"] is True
        assert stored(core, first, start).model_dump() == before
        assert len(calls) == 1

    asyncio.run(run())


def test_natural_resume_after_pause_is_captured_but_agent_chitchat_is_not(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    resume = "咱们接着弄刚才那个群"
    calls = _operations(monkeypatch, [_op("control", resume, mode="resume")])

    async def run():
        start = message(1, MIXED_START)
        first = await core.ingest_group_formation_event(start)
        paused = await core.ingest_group_formation_event(message(2, "暂停建群"))
        before = stored(core, first, start).model_dump()
        assert before["dialogue_state"] == "paused"
        ordinary = await core.ingest_group_formation_event(message(3, "Agent最近好火，大家都在讨论", live_parse=True))
        assert ordinary["handled"] is False and calls == []
        assert stored(core, first, start).model_dump() == before
        resumed = _draft(await core.ingest_group_formation_event(message(4, resume, live_parse=True)))
        assert resumed["dialogueState"] == "active" and resumed["parserMode"] == "llm_ops"
        assert len(calls) == 1
        for key in ("id", "status", "references", "selectedAgentIds", "agentRecommendation", "maxAgents", "groupKey"):
            assert resumed[key] == _draft(paused)[key]

    asyncio.run(run())
