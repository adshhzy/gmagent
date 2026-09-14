from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import adapt_protocol_analysis
from gmagent.group_formation.protocol import FeedbackAnalysisV2
from gmagent.group_formation.service import GroupFormationService, FormationFeedbackAmbiguousError
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent
META = {"provider": "test", "llm_called": False, "protocol_version": "v2"}


def scalar(field, value, evidence):
    return {"kind": "scalar", "field": field, "op": "set", "value": value, "evidence": evidence}


def listing(field, op, values, evidence):
    return {"kind": "list", "field": field, "op": op, "values": values, "evidence": evidence}


def analysis(*changes, **kwargs):
    return adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.99, changes=list(changes), **kwargs))


class Interpreter:
    minimum_confidence = .72

    def __init__(self, result=None):
        self.result = result
        self.calls = 0

    async def interpret_feedback(self, **kwargs):
        self.calls += 1
        assert self.result is not None, "invalid selection must not call an LLM"
        return self.result, META


def make_service(tmp_path, interpreter=None):
    svc = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
        IntegrationStore(tmp_path / "stage6.db"), interpreter)
    session = svc.create_session({"purpose": "分析退款原因并编写报告", "requesterId": "alice",
        "constraintOverrides": {"maxAgents": 3, "maxEstimatedCost": 100}})
    return svc, session


def request(session, text):
    return {"expectedRevision": session.revision, "actorId": "alice", "text": text}


@pytest.mark.parametrize("text", ["选第九个", "选0", "选第0个方案", "选-1", "选第负一个",
    "选第十个方案", "选上一版的第一个方案", "选第一个方案，预算改成20元"])
def test_invalid_or_compound_selection_stops_before_llm_on_all_entry_points(tmp_path, text):
    interpreter = Interpreter()
    svc, session = make_service(tmp_path, interpreter)
    before = session.model_dump()
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == before
    with pytest.raises(FormationFeedbackAmbiguousError):
        svc.apply_feedback(session.id, request(session, text))
    with pytest.raises(FormationFeedbackAmbiguousError):
        asyncio.run(svc.apply_feedback_async(session.id, request(session, text)))
    action = asyncio.run(svc.interpret_session_action_async(session, text))
    assert action.decision == "clarify_group_formation"
    assert interpreter.calls == 0
    assert svc._load_session(session.id).model_dump() == before


def test_expired_selection_is_readonly_and_does_not_call_llm(tmp_path):
    interpreter = Interpreter()
    svc, session = make_service(tmp_path, interpreter)
    with svc.store._connection() as connection:
        connection.execute("UPDATE group_formation_session SET expires_at=? WHERE id=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), session.id))
    session = svc._load_session(session.id)
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, "选第一个方案")))
    assert result.kind == "clarification"
    assert svc._load_session(session.id).model_dump() == session.model_dump()
    assert interpreter.calls == 0


@pytest.mark.parametrize("text,changes", [
    ("所有数据只能本地处理，不允许任何外部请求", [scalar("constraints.networkAccess", "forbidden", "所有数据只能本地处理")]),
    ("数据按机密级别处理", [scalar("constraints.dataClassification", "confidential", "数据按机密级别处理")]),
    ("所有工具只能只读，不能修改记录", [scalar("constraints.maxToolEffect", "read_only", "所有工具只能只读")]),
])
def test_semantic_policy_tightening_reaches_llm_and_updates(tmp_path, text, changes):
    interpreter = Interpreter(analysis(*changes))
    svc, session = make_service(tmp_path, interpreter)
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert result.kind == "updated"
    assert interpreter.calls == 1
    for change in changes:
        assert result.session.brief.constraints.model_dump(by_alias=True)[change["field"].split(".")[1]] == change["value"]
    assert result.session.brief.constraints.max_estimated_cost == 100
    assert result.session.brief.constraints.max_agents == 3


def test_typed_delivery_replacement_and_capability_removal_are_not_v1_reinterpreted(tmp_path):
    text = "不要旧报告，改成交付执行说明，同时取消数据分析能力"
    interpreter = Interpreter()
    svc, session = make_service(tmp_path, interpreter)
    previous_deliverables = session.brief.deliverables
    assert previous_deliverables
    proposed = analysis(listing("deliverables", "remove", previous_deliverables, "不要旧报告"),
        listing("deliverables", "add", ["执行说明"], "改成交付执行说明"),
        listing("requiredCapabilityIds", "remove", ["data_analysis"], "取消数据分析能力"))
    interpreter.result = proposed
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert result.kind == "updated"
    assert interpreter.calls == 1
    assert "执行说明" in result.session.brief.deliverables
    assert not set(previous_deliverables) & set(result.session.brief.deliverables)
    assert "data_analysis" not in {item.id for item in result.session.brief.required_capabilities}
    assert "data_analysis" not in result.session.brief.excluded_capabilities
    assert result.session.brief.constraints.max_estimated_cost == 100


def test_relative_budget_is_validated_before_local_arithmetic_and_ignores_other_clause_numbers(tmp_path):
    svc, session = make_service(tmp_path)
    session = svc.apply_feedback(session.id, request(session, "预算30元"))
    text = "把预算调整为最初的一半，人数最多三人"
    proposed = analysis({"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale",
                         "factor": .5, "basis": "initial", "evidence": "预算调整为最初的一半"},
                        scalar("constraints.maxAgents", 3, "人数最多三人"))
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text), _analysis_result=(proposed, META)))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 50
    assert result.session.brief.constraints.max_agents == 3


def test_negated_budget_with_positive_other_clause_is_not_applied_by_sync_rules(tmp_path):
    svc, session = make_service(tmp_path)
    text = "不要把预算改成5000元，同时保留DataAgent"
    with pytest.raises(FormationFeedbackAmbiguousError):
        svc.apply_feedback(session.id, request(session, text))
    assert svc._load_session(session.id).model_dump() == session.model_dump()


def test_v2_unpin_does_not_become_agent_exclusion_and_prior_member_can_return(tmp_path):
    svc, session = make_service(tmp_path)
    session = svc.apply_feedback(session.id, request(session, "保留DataAgent"))
    text = "取消固定DataAgent"
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text),
        _analysis_result=(analysis(listing("requiredAgentIds", "remove", ["agent-data"], text)), META)))
    assert result.kind == "updated"
    assert "agent-data" not in result.session.brief.required_agent_ids
    assert "agent-data" not in result.session.brief.excluded_agent_ids
    session = svc.apply_feedback(result.session.id, request(result.session, "移除DataAgent"))
    text = "保留上一版的DataAgent"
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text),
        _analysis_result=(analysis(listing("excludedAgentIds", "remove", ["agent-data"], text),
                                  listing("requiredAgentIds", "add", ["agent-data"], text)), META)))
    assert result.kind == "updated"
    assert "agent-data" in result.session.brief.required_agent_ids
    assert "agent-data" not in result.session.brief.excluded_agent_ids


@pytest.mark.parametrize("change", [
    scalar("constraints.networkAccess", "allowed", "不要联网"),
    listing("requiredAgentIds", "add", ["private-nonexistent"], "保留DataAgent"),
    listing("requiredCapabilityIds", "remove", ["content_writing"], "取消数据分析能力"),
])
def test_invalid_injected_change_rejects_whole_turn_with_valid_budget(tmp_path, change):
    svc, session = make_service(tmp_path)
    text = "预算调整为40元，" + change["evidence"]
    proposed = analysis(scalar("constraints.maxEstimatedCost", 40, "预算调整为40元"), change)
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text), _analysis_result=(proposed, META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert svc._load_session(session.id).model_dump() == session.model_dump()


@pytest.mark.parametrize("action", ["update", "confirm", "explain"])
def test_complex_hypothetical_may_explain_but_host_enforces_readonly(tmp_path, action):
    text = "假设预算提高到5000元，请解释一下会有什么影响，现在先别执行，等我确认"
    if action == "update":
        proposed = analysis(scalar("constraints.maxEstimatedCost", 5000, "预算提高到5000元"))
    else:
        proposed = adapt_protocol_analysis(FeedbackAnalysisV2(action=action, confidence=.99,
            response="预算会影响候选成员组合。"))
    interpreter = Interpreter(proposed)
    svc, session = make_service(tmp_path, interpreter)
    session = svc.select_recommendation(session.id, {"expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id})
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    assert result.kind == ("explanation" if action == "explain" else "clarification")
    assert result.session.model_dump() == session.model_dump()
    assert svc._load_session(session.id).model_dump() == session.model_dump()


def test_empty_v2_delta_cannot_smuggle_legacy_business_fields(tmp_path):
    svc, session = make_service(tmp_path)
    proposed = adapt_protocol_analysis(FeedbackAnalysisV2(action="explain", confidence=.99))
    proposed.decision = "active_session_feedback"
    proposed.constraints.max_estimated_cost = 5000
    proposed.changed_fields = ["constraints.maxEstimatedCost"]
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, "我先比较一下预算"),
        _analysis_result=(proposed, META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert svc._load_session(session.id).model_dump() == session.model_dump()


def test_deferring_creation_still_allows_explicit_recommendation_budget_change(tmp_path):
    text = "这套先作为参考，别立即建群；另外可用经费只能留十八元了，请把这个变化算进去重新给我方案。"
    interpreter = Interpreter(analysis(scalar("constraints.maxEstimatedCost", 18, "可用经费只能留十八元了")))
    svc, session = make_service(tmp_path, interpreter)
    session = svc.select_recommendation(session.id, {"expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id})
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 18
    assert result.session.selected_recommendation_id is None


@pytest.mark.parametrize("capability", ["translation", "content_writing", "data_analysis"])
@pytest.mark.parametrize("whole_turn_evidence", [False, True])
def test_semantic_postfix_capability_cancellation_binds_only_the_cancelled_current_object(
    tmp_path, capability, whole_turn_evidence,
):
    text = "受众变了，最后只给中文客户看，原来说要做的双语转换这一步现在取消，写稿这件事照做。"
    evidence = text if whole_turn_evidence else "原来说要做的双语转换这一步现在取消"
    interpreter = Interpreter(analysis(listing("requiredCapabilityIds", "remove", [capability], evidence)))
    svc, _ = make_service(tmp_path, interpreter)
    session = svc.create_session({"purpose": "帮忙组成一个写产品邮件并做中英翻译的团队。", "requesterId": "alice",
        "requiredCapabilityIds": ["content_writing", "translation"],
        "constraintOverrides": {"maxAgents": 3, "maxEstimatedCost": 100}})
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    if capability == "translation":
        assert result.kind == "updated"
        remaining = {item.id for item in result.session.brief.required_capabilities}
        assert "translation" not in remaining
        assert "content_writing" in remaining
        assert "translation" not in result.session.brief.excluded_capabilities
        assert result.session.brief.constraints == session.brief.constraints
    else:
        assert result.kind == "clarification"
        assert result.session.model_dump() == session.model_dump()
        assert svc._load_session(session.id).model_dump() == session.model_dump()


@pytest.mark.parametrize("current_limit, expected_limit, expected_page", [(3, 5, 0), (5, 5, 1)])
def test_next_batch_for_expanding_choices_first_expands_visible_limit(tmp_path, current_limit, expected_limit, expected_page):
    text = "感觉还有不少搭法我没看到，能把选择面再展开些吗？原来的要求都留着，只是希望能多比较几种组合。"
    interpreter = Interpreter(adapt_protocol_analysis(FeedbackAnalysisV2(action="next_batch", confidence=.95)))
    svc, _ = make_service(tmp_path, interpreter)
    session = svc.create_session({"purpose": "分析退款数据并写报告", "requesterId": "alice", "maxRecommendations": current_limit,
        "constraintOverrides": {"maxAgents": 4, "maxEstimatedCost": 50}})
    before = session.brief.model_dump()
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    if expected_limit != current_limit:
        assert result.kind == "clarification"
        assert result.session.model_dump() == session.model_dump()
        return
    assert result.kind == "updated"
    assert result.session.brief.max_recommendations == expected_limit
    assert result.session.brief.recommendation_page == expected_page
    for field in ("constraints", "required_agent_ids", "required_capabilities", "goal", "deliverables"):
        assert result.session.brief.model_dump()[field] == before[field]


def test_explicit_replace_page_does_not_change_display_limit(tmp_path):
    svc, session = make_service(tmp_path)
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, "还想看别的搭配"),
        _analysis_result=(adapt_protocol_analysis(FeedbackAnalysisV2(action="next_batch", confidence=.95)), META)))
    assert result.kind == "updated"
    assert result.session.brief.max_recommendations == session.brief.max_recommendations
    assert result.session.brief.recommendation_page == session.brief.recommendation_page + 1


def test_initial_history_has_policy_safe_role_capability_index_and_consistent_selection(tmp_path):
    svc, _ = make_service(tmp_path)
    session = svc.create_session({"purpose": "组个团队分析回访数据，写一封客户解释邮件。", "requesterId": "alice",
        "requiredCapabilityIds": ["data_analysis", "content_writing"],
        "constraintOverrides": {"maxAgents": 3, "maxEstimatedCost": 100}})
    for budget in (90, 80, 70, 60):
        session = svc.apply_feedback(session.id, request(session, f"预算{budget}元"))
    session = svc.select_recommendation(session.id, {"expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id})
    context = svc.dialogue_context(session)
    assert [version["revision"] for version in context["versions"]] == [1, 3, 4, 5]
    assert context["initialRevision"] == 1
    assert context["previousRevision"] == 4
    assert context["selectedRecommendationNumber"] == 1
    assert context["selectedRecommendation"] == {"revision": 5, "id": session.selected_recommendation_id, "number": 1}
    writer = next(item for item in context["agentIndex"] if item["id"] == "agent-writer")
    assert writer["roles"]
    assert 1 in writer["versions"]
    assert "translation" in {item["id"] for item in writer["capabilities"]}
    assert context["versions"][0]["isInitial"]
    snapshot = svc.directory.snapshot()
    svc.directory._snapshot = snapshot.model_copy(update={"agents": [agent.model_copy(update={"required_permissions": ["private.read"]})
        if agent.id == "agent-writer" else agent for agent in snapshot.agents]})
    hidden_context = svc.dialogue_context(session)
    assert "agent-writer" not in {item["id"] for item in hidden_context["agentIndex"]}
    assert all("agent-writer" not in team["agentIds"] for version in hidden_context["versions"] for team in version["teams"])


def test_first_version_role_can_be_resolved_from_context_without_hardcoded_agent_guess(tmp_path):
    text = "第一版那个把发现组织成文字、也能处理中英文的人请固定住，这轮不要再替换他了。"

    class HistoryInterpreter(Interpreter):
        async def interpret_feedback(self, **kwargs):
            self.calls += 1
            context = kwargs["dialogue_context"]
            matches = [item for item in context["agentIndex"] if context["initialRevision"] in item["versions"]
                       and {"content_writing", "translation"} <= {cap["id"] for cap in item["capabilities"]}]
            assert len(matches) == 1
            return analysis(listing("requiredAgentIds", "add", [matches[0]["id"]], text.split("，")[0])), META

    interpreter = HistoryInterpreter()
    svc, _ = make_service(tmp_path, interpreter)
    session = svc.create_session({"purpose": "组个团队分析回访数据，写一封客户解释邮件。", "requesterId": "alice",
        "requiredCapabilityIds": ["data_analysis", "content_writing"],
        "constraintOverrides": {"maxAgents": 3, "maxEstimatedCost": 100}})
    session = svc.apply_feedback(session.id, request(session, "最多两个"))
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    assert result.kind == "updated"
    assert result.session.brief.required_agent_ids == ["agent-writer"]
    assert result.session.brief.constraints == session.brief.constraints


def test_first_version_capability_description_cannot_pin_wrong_historical_member(tmp_path):
    text = "第一版那个也能处理中英文的人请固定住"
    svc, _ = make_service(tmp_path)
    session = svc.create_session({"purpose": "分析回访数据并写客户邮件", "requesterId": "alice",
        "requiredCapabilityIds": ["data_analysis", "content_writing"]})
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text),
        _analysis_result=(analysis(listing("requiredAgentIds", "add", ["agent-data"], text)), META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


@pytest.mark.parametrize("text,changes,confidence", [
    ("我希望这个小组尽量精干，席位就留两个，能兼任的工作让同一位兼着做，费用上限先照旧。",
     [scalar("constraints.minAgents", 2, "席位就留两个"), scalar("constraints.maxAgents", 2, "席位就留两个")], .6),
    ("先把团队规模压到两位。", [scalar("constraints.maxAgents", 2, "先把团队规模压到两位")], .7),
    ("小组人数缩减到三人，预算保持不变", [scalar("constraints.maxAgents", 3, "小组人数缩减到三人")], .55),
])
def test_explicit_numeric_proof_can_override_low_model_confidence_without_changing_it(tmp_path, text, changes, confidence):
    proposed = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=confidence, changes=changes))
    interpreter = Interpreter(proposed)
    svc, _ = make_service(tmp_path, interpreter)
    session = svc.create_session({"purpose": "分析退款原因并编写报告", "requesterId": "alice",
        "constraintOverrides": {"maxAgents": 4, "maxEstimatedCost": 100}})
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    assert result.kind == "updated"
    for change in changes:
        assert result.session.brief.constraints.model_dump(by_alias=True)[change["field"].split(".")[1]] == change["value"]
    assert proposed.confidence == confidence
    assert result.session.brief.constraints.max_estimated_cost == 100


@pytest.mark.parametrize("text,changes", [
    ("先把团队规模压到两位", [scalar("constraints.maxAgents", 3, "团队规模压到两位")]),
    ("不要把团队规模压到两位", [scalar("constraints.maxAgents", 2, "团队规模压到两位")]),
    ("先把团队规模压到两位，目标改为做海报", [scalar("constraints.maxAgents", 2, "团队规模压到两位")]),
    ("先把团队规模压到两位，同时保留DataAgent", [scalar("constraints.maxAgents", 2, "团队规模压到两位"),
        listing("requiredAgentIds", "add", ["agent-data"], "保留DataAgent")]),
])
def test_low_confidence_override_does_not_admit_wrong_or_unproven_mixed_changes(tmp_path, text, changes):
    svc, session = make_service(tmp_path)
    proposed = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.6, changes=changes))
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text), _analysis_result=(proposed, META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert svc._load_session(session.id).model_dump() == session.model_dump()


def test_removing_same_visible_capability_from_required_and_absent_optional_is_idempotent(tmp_path):
    text = "原来要求的双语转换这一步现在取消，写稿继续"
    proposed = analysis(listing("requiredCapabilityIds", "remove", ["translation"], "双语转换这一步现在取消"),
                        listing("optionalCapabilityIds", "remove", ["translation"], "双语转换这一步现在取消"))
    svc, _ = make_service(tmp_path)
    session = svc.create_session({"purpose": "写产品邮件并做中英翻译", "requesterId": "alice",
        "requiredCapabilityIds": ["content_writing", "translation"]})
    assert "translation" not in {item.id for item in session.brief.optional_capabilities}
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text), _analysis_result=(proposed, META)))
    assert result.kind == "updated"
    assert "translation" not in {item.id for item in result.session.brief.required_capabilities}
    assert "content_writing" in {item.id for item in result.session.brief.required_capabilities}


@pytest.mark.parametrize("wording", ["每种最多还是两位", "每套方案最多就两人", "每个方案至多仅两名成员", "席位最多只留两位"])
def test_alternative_count_cannot_hide_explicit_per_team_headcount(tmp_path, wording):
    text = "不是让每套方案塞更多人，我要看不同搭法：展示四种组合就好，" + wording
    svc, session = make_service(tmp_path)
    proposed = analysis(scalar("maxRecommendations", 4, "展示四种组合就好"))
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request(session, text), _analysis_result=(proposed, META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
