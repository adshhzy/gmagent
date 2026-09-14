from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.llm_interpreter import (
    GroupFormationLLMInterpreter, LLMGroupFormationAnalysis, adapt_protocol_analysis,
    group_formation_analysis_output_schema, enrich_brief_with_llm, mark_llm_fallback,
)
from gmagent.group_formation.protocol import (
    FeedbackAnalysisV2, InitialAnalysisV2, ScalarChange, ListChange, RelativeCostChange, RelativeCostOffsetChange,
    configured_protocol, parse_protocol, protocol_schema,
    evaluate_change_authorization, non_authorizing_change_text, ProtocolRejection,
    validate_cross_field_changes,
)
from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import GroupFormationService, FormationFeedbackAmbiguousError
from gmagent.integration_store import IntegrationStore
from gmagent.openai_compatible_chat import StructuredOutputError

ROOT = Path(__file__).resolve().parent.parent


def scalar(field, value, evidence):
    return {"kind": "scalar", "field": field, "op": "set", "value": value, "evidence": evidence}


def listing(field, op, values, evidence):
    return {"kind": "list", "field": field, "op": op, "values": values, "evidence": evidence}


def feedback(text, changes=(), action="update", **values):
    wire = {"action": action, "confidence": .98, "changes": list(changes),
            "selectionNumber": None, "response": None, **values}
    return adapt_protocol_analysis(parse_protocol(json.dumps(wire, ensure_ascii=False),
                                                 mode="active_session_feedback", source_text=text))


def service(tmp_path):
    svc = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                 IntegrationStore(tmp_path / "protocol.db"), GroupFormationLLMInterpreter(enabled=True))
    session = svc.create_session(GroupFormationSessionCreateRequest(
        purpose="组建Agent团队分析退款原因并写报告", requester_id="alice",
        constraint_overrides={"maxAgents": 3, "maxEstimatedCost": 100},
    ))
    return svc, session


def respond(svc, session, text, analysis):
    return asyncio.run(svc.respond_to_feedback_async(session.id, {
        "expectedRevision": session.revision, "actorId": "alice", "text": text,
    }, _analysis_result=(analysis, {"provider": "mock", "usedMock": True, "llm_called": False,
                                  "protocol_version": "v2"})))


def test_mode_schemas_are_distinct_and_feedback_cannot_start_or_repeat_assessments():
    schema = protocol_schema("active_session_feedback")
    assert "start" not in schema["properties"]["action"]["enum"]
    assert set(schema["properties"]) == {"action", "confidence", "changes", "selectionNumber", "response"}
    assert "agents" in protocol_schema("initial_request")["properties"]
    assert len(json.dumps(schema)) < len(json.dumps(group_formation_analysis_output_schema()))
    def strict(node):
        if isinstance(node, dict):
            if "anyOf" in node:
                assert all("type" in branch for branch in node["anyOf"])
            assert "const" not in node
            if "properties" in node:
                assert set(node["required"]) == set(node["properties"])
                assert node["additionalProperties"] is False
            for value in node.values():
                strict(value)
        elif isinstance(node, list):
            for value in node:
                strict(value)
    strict(schema)
    with pytest.raises(ValueError):
        feedback("再给些选择", action="start")


@pytest.mark.parametrize("change", [
    scalar("constraints.maxAgents", "2", "两位"),
    scalar("constraints.maxAgents", 2.5, "两位"),
    scalar("constraints.maxAgents", 9, "两位"),
    scalar("constraints.maxAgents", True, "两位"),
    scalar("constraints.maxEstimatedCost", -1, "两位"),
    scalar("constraints.networkAccess", "internet", "两位"),
    scalar("goal", None, "两位"),
    listing("requiredAgentIds", "remove", [], "两位"),
])
def test_delta_types_and_ranges_are_validated(change):
    with pytest.raises(ValueError):
        feedback("两位", [change])


def test_delta_evidence_conflicts_and_confirmation_edits_fail_closed():
    with pytest.raises(ValueError):
        feedback("预算20元", [scalar("constraints.maxEstimatedCost", 20, "编造的用户证据")])
    with pytest.raises(ValueError):
        feedback("预算20元", [scalar("constraints.maxEstimatedCost", 20, "预算20元")], action="confirm")
    with pytest.raises(ValueError):
        feedback("保留DataAgent", [listing("requiredAgentIds", "add", ["agent-data"], "保留DataAgent"),
                                  listing("requiredAgentIds", "remove", ["agent-data"], "保留DataAgent")])
    with pytest.raises(ValueError):
        feedback("至少三人最多两人", [scalar("constraints.minAgents", 3, "至少三人"), scalar("constraints.maxAgents", 2, "最多两人")])


def test_sparse_feedback_updates_only_admitted_changes_and_keeps_api_json(tmp_path):
    svc, session = service(tmp_path)
    text = "我只能拿出十五块钱，增加一位专门复核的成员，其他不变"
    analysis = feedback(text, [scalar("constraints.maxEstimatedCost", 15, "只能拿出十五块钱"),
                              listing("requiredCapabilityIds", "add", ["quality_review"], "增加一位专门复核的成员")])
    result = respond(svc, session, text, analysis)
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 15
    assert result.session.brief.constraints.max_agents == 3
    assert "quality_review" in {item.id for item in result.session.brief.required_capabilities}
    assert set(result.session.model_dump()) == set(session.model_dump())
    assert "_protocol" not in result.model_dump_json()


def test_list_remove_unpins_without_excluding_and_deliverable_add_remove_is_exact(tmp_path):
    svc, session = service(tmp_path)
    first = respond(svc, session, "保留DataAgent并加一份执行说明", feedback("保留DataAgent并加一份执行说明", [
        listing("requiredAgentIds", "add", ["agent-data"], "保留DataAgent"),
        listing("deliverables", "add", ["执行说明"], "加一份执行说明"),
    ])).session
    assert "agent-data" in first.brief.required_agent_ids
    text = "不再固定DataAgent，去掉执行说明"
    result = respond(svc, first, text, feedback(text, [
        listing("requiredAgentIds", "remove", ["agent-data"], "不再固定DataAgent"),
        listing("deliverables", "remove", ["执行说明"], "去掉执行说明"),
    ]))
    assert result.kind == "updated"
    assert "agent-data" not in result.session.brief.required_agent_ids
    assert "agent-data" not in result.session.brief.excluded_agent_ids
    assert result.session.brief.deliverables == session.brief.deliverables


def test_keep_and_empty_delta_are_readonly_but_next_batch_is_a_change(tmp_path):
    svc, session = service(tmp_path)
    selected = svc.select_recommendation(session.id, {"expectedRevision": session.revision,
        "actorId": "alice", "recommendationId": session.current_recommendation.recommendations[0].id})
    text = "先保持预算，我再看看"
    result = respond(svc, selected, text, feedback(text, [
        {"kind": "scalar", "field": "constraints.maxEstimatedCost", "op": "keep", "value": None, "evidence": "保持预算"},
    ]))
    assert result.kind == "clarification"
    assert result.session.model_dump() == selected.model_dump()
    next_result = respond(svc, selected, "还想看别的搭配", feedback("还想看别的搭配", action="next_batch"))
    assert next_result.kind == "updated"
    assert next_result.session.brief.recommendation_page == selected.brief.recommendation_page + 1


def test_initial_contract_retains_compact_semantic_agent_assessment():
    wire = InitialAnalysisV2(action="start", confidence=.95, goal="分析异常并交付报告",
        required_capability_ids=["data_analysis", "report_generation"],
        agents=[{"agentId": "agent-data", "score": .97, "role": "数据分析", "reason": "擅长异常定位"}])
    analysis = adapt_protocol_analysis(wire)
    assert analysis.decision == "start_group_formation"
    assert analysis.agent_assessments[0].relevance_score == .97
    assert analysis.required_capability_ids == ["data_analysis", "report_generation"]


def test_invalid_optional_advisory_is_counted_without_relaxing_business_validation():
    data = {"action": "start", "confidence": .95, "requiredCapabilityIds": ["data_analysis"],
            "agents": [{"agentId": "agent-data", "score": "excellent", "role": "分析", "reason": "建议"}]}
    analysis = adapt_protocol_analysis(parse_protocol(json.dumps(data), mode="initial_request", source_text="建群"))
    assert analysis.required_capability_ids == ["data_analysis"]
    assert analysis.agent_assessments == []
    assert analysis._protocol_advisory_discarded_count == 1
    data["changes"] = [scalar("constraints.maxAgents", 99, "建群")]
    with pytest.raises(ValueError):
        parse_protocol(json.dumps(data), mode="initial_request", source_text="建群")


def test_v1_rollback_is_explicit_and_unknown_flag_is_rejected(monkeypatch):
    monkeypatch.delenv("GM_GROUP_FORMATION_LLM_PROTOCOL", raising=False)
    assert configured_protocol() == "v1"
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", "v2")
    assert configured_protocol() == "v2"
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", "typo")
    with pytest.raises(ValueError):
        configured_protocol()


def test_v2_first_output_failure_remains_visible_after_retry_success(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", "v2")
    monkeypatch.setenv("GM_GROUP_FORMATION_STRUCTURED_RETRIES", "9")
    calls = []
    async def provider(payload, **kwargs):
        calls.append(kwargs)
        assert "_cache_metrics" not in payload
        assert "start" not in kwargs["output_schema"]["properties"]["action"]["enum"]
        if len(calls) == 1:
            try:
                kwargs["parse_output"]('{"action":')
            except json.JSONDecodeError as exc:
                raise StructuredOutputError("invalid synthetic JSON", category="structured_output_parse",
                                            response_meta={}, output_text='{"action":', error_position=exc.pos) from exc
        result = kwargs["parse_output"](json.dumps({"action": "update", "confidence": .95,
            "changes": [scalar("maxRecommendations", 5, "多比较几种组合")], "selectionNumber": None, "response": None}, ensure_ascii=False))
        return result, {"provider": "test", "usedMock": False, "usage": {"output_tokens": 100},
                        "finish_reason": "tool_calls", "error_context_excerpt": "SHOULD_NOT_LEAK"}
    monkeypatch.setattr("gmagent.group_formation.llm_interpreter.run_structured_skill", provider)
    svc, session = service(tmp_path)
    interpreter = GroupFormationLLMInterpreter(enabled=True)
    analysis, meta = asyncio.run(interpreter.interpret_feedback(text="多比较几种组合", current=session.current_recommendation,
                                                               snapshot=svc.directory.snapshot()))
    assert len(calls) == 2
    assert analysis.max_recommendations == 5
    assert meta["protocol_version"] == "v2"
    assert meta["first_pass_schema_valid"] is False
    assert meta["diagnostic_coverage"] == 1
    assert meta["model_attempts"][1]["schema_valid"] is True
    assert "SHOULD_NOT_LEAK" not in json.dumps(meta["model_attempts"])


@pytest.mark.parametrize("change", [
    scalar("constraints.maxEstimatedCost", 5000, "想一想"),
    scalar("goal", "未经授权的新目标", "想一想"),
    listing("requiredAgentIds", "remove", ["agent-data"], "想一想"),
    listing("requiredCapabilityIds", "remove", ["data_analysis"], "想一想"),
])
def test_waiting_text_cannot_authorize_delta_even_if_model_marks_changed_fields(tmp_path, change):
    svc, session = service(tmp_path)
    pinned = respond(svc, session, "保留DataAgent", feedback("保留DataAgent", [
        listing("requiredAgentIds", "add", ["agent-data"], "保留DataAgent")])).session
    selected = svc.select_recommendation(pinned.id, {"expectedRevision": pinned.revision,
        "actorId": "alice", "recommendationId": pinned.current_recommendation.recommendations[0].id})
    text = "先让我想一想"
    with pytest.raises(ValueError):
        feedback(text, [change])
    # Service rechecks the gate even if an internal caller bypasses wire parsing.
    analysis = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.99, changes=[change]))
    result = respond(svc, selected, text, analysis)
    assert result.kind == "clarification"
    assert result.session.model_dump() == selected.model_dump()
    assert svc.get_session(selected.id).model_dump() == selected.model_dump()


def test_semantic_budget_increase_is_allowed_with_real_monetary_evidence(tmp_path):
    svc, session = service(tmp_path)
    text = "我现在能拿出一百二十元作为经费，人数别变"
    result = respond(svc, session, text, feedback(text, [
        scalar("constraints.maxEstimatedCost", 120, "拿出一百二十元作为经费")]))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 120
    assert result.session.brief.constraints.max_agents == 3


def test_v2_does_not_relax_forbidden_network_or_initial_explicit_budget(tmp_path):
    svc, session = service(tmp_path)
    locked = svc.apply_feedback(session.id, {"expectedRevision": session.revision, "actorId": "alice", "text": "不要联网"})
    result = respond(svc, locked, "现在可以联网了", feedback("现在可以联网了", [
        scalar("constraints.networkAccess", "allowed", "现在可以联网了")]))
    assert result.kind == "clarification"
    assert result.session.model_dump() == locked.model_dump()
    initial = adapt_protocol_analysis(InitialAnalysisV2(action="start", confidence=.99,
        changes=[scalar("constraints.maxEstimatedCost", 5000, "预算5000")]))
    before = session.brief.model_dump()
    with pytest.raises(ValueError, match="llm_cost_relaxation_not_authorized"):
        enrich_brief_with_llm(session.brief, initial, {}, svc.directory.snapshot())
    assert session.brief.model_dump() == before


@pytest.mark.parametrize("text", ["不要创建", "别建", "先等等", "我再看看", "假设我确认建群", "今天天气不错", "确认建群，但预算改为20元"])
def test_confirmation_needs_positive_noncontradictory_authority(tmp_path, text):
    svc, session = service(tmp_path)
    selected = svc.select_recommendation(session.id, {"expectedRevision": session.revision,
        "actorId": "alice", "recommendationId": session.current_recommendation.recommendations[0].id})
    result = respond(svc, selected, text, feedback(text, action="confirm"))
    assert result.kind == "clarification"
    assert result.session.model_dump() == selected.model_dump()


def test_fallback_reason_never_echoes_exception_input(tmp_path):
    svc, session = service(tmp_path)
    text = "synthetic-secret-do-not-persist"
    trace = mark_llm_fallback(session.brief, ValueError(text)).interpretation_trace
    assert text not in trace.model_dump_json()
    assert trace.fallback_reason == "ValueError"


@pytest.mark.parametrize("text, change", [
    ("预算保持100", scalar("constraints.maxEstimatedCost", 5000, "预算保持100")),
    ("预算不要超过50", scalar("constraints.maxEstimatedCost", 5000, "预算不要超过50")),
    ("人数保持三位", scalar("constraints.maxAgents", 8, "人数保持三位")),
    ("别移除DataAgent", listing("requiredAgentIds", "remove", ["agent-data"], "移除DataAgent")),
    ("不要取消固定DataAgent", listing("requiredAgentIds", "remove", ["agent-data"], "取消固定DataAgent")),
])
def test_full_clause_polarity_and_values_cannot_be_removed_from_evidence(tmp_path, text, change):
    svc, session = service(tmp_path)
    with pytest.raises(ValueError):
        feedback(text, [change])
    analysis = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.99, changes=[change]))
    result = respond(svc, session, text, analysis)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


@pytest.mark.parametrize("text, change", [
    ("不准访问网络", scalar("constraints.networkAccess", "allowed", "网络")),
    ("只在境内处理", scalar("constraints.region", "us", "境内")),
])
def test_unverified_policy_and_region_deltas_remain_readonly(tmp_path, text, change):
    svc, session = service(tmp_path)
    with pytest.raises(ValueError):
        feedback(text, [change])
    analysis = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.99, changes=[change]))
    result = respond(svc, session, text, analysis)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


def test_explicit_named_member_cannot_be_replaced_with_another_valid_id(tmp_path):
    svc, session = service(tmp_path)
    text = "保留DataAgent和WriterAgent"
    pinned = respond(svc, session, text, feedback(text, [
        listing("requiredAgentIds", "add", ["agent-data", "agent-writer"], text)])).session
    assert set(pinned.brief.required_agent_ids) == {"agent-data", "agent-writer"}
    text = "移除WriterAgent"
    result = respond(svc, pinned, text, feedback(text, [
        listing("requiredAgentIds", "remove", ["agent-data"], text)]))
    assert result.kind == "clarification"
    assert result.session.model_dump() == pinned.model_dump()


@pytest.mark.parametrize("text, change", [
    ("不要把预算改成5000元", scalar("constraints.maxEstimatedCost", 5000, "预算改成5000元")),
    ("预算不能改成5000元", scalar("constraints.maxEstimatedCost", 5000, "预算不能改成5000元")),
    ("预算不是5000元", scalar("constraints.maxEstimatedCost", 5000, "预算不是5000元")),
    ("不要增加到八个成员", scalar("constraints.maxAgents", 8, "增加到八个成员")),
    ("人数不能改成八人", scalar("constraints.maxAgents", 8, "人数不能改成八人")),
    ("预算从5000元减少到50元", scalar("constraints.maxEstimatedCost", 5000, "预算从5000元减少到50元")),
    ("人数从八人减少到两人", scalar("constraints.maxAgents", 8, "人数从八人减少到两人")),
    ("假设预算为5000元", scalar("constraints.maxEstimatedCost", 5000, "预算为5000元")),
    ("预算能不能提高到5000元", scalar("constraints.maxEstimatedCost", 5000, "预算能不能提高到5000元")),
    ("不要加入WriterAgent", listing("requiredAgentIds", "add", ["agent-writer"], "加入WriterAgent")),
    ("不应该删除数据分析能力", listing("requiredCapabilityIds", "remove", ["data_analysis"], "删除数据分析能力")),
])
def test_known_negative_hypothetical_and_wrong_source_number_cases_are_readonly(tmp_path, text, change):
    svc, session = service(tmp_path)
    with pytest.raises(ValueError):
        feedback(text, [change])
    analysis = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=.99, changes=[change]))
    result = respond(svc, session, text, analysis)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


def test_default_v1_and_sync_fastpath_reject_negated_numeric_changes(tmp_path):
    svc, session = service(tmp_path)
    text = "不要把预算改成5000元"
    request = {"expectedRevision": session.revision, "actorId": "alice", "text": text}
    with pytest.raises(FormationFeedbackAmbiguousError):
        svc.apply_feedback(session.id, request)
    with pytest.raises(FormationFeedbackAmbiguousError):
        asyncio.run(svc.apply_feedback_async(session.id, request))
    result = asyncio.run(svc.respond_to_feedback_async(session.id, request))
    assert result.kind == "clarification"
    assert svc.get_session(session.id).model_dump() == session.model_dump()


def test_capability_literal_cannot_delete_a_different_capability(tmp_path):
    svc, session = service(tmp_path)
    text = "移除报告撰写能力"
    result = respond(svc, session, text, feedback(text, [
        listing("requiredCapabilityIds", "remove", ["data_analysis"], text)]))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


@pytest.mark.parametrize("basis, evidence, expected", [
    ("initial", "最初预算的一半", 50), ("current", "目前预算的一半", 15),
])
def test_typed_relative_budget_uses_local_initial_or_current_value(tmp_path, basis, evidence, expected):
    svc, session = service(tmp_path)
    current = svc.apply_feedback(session.id, {"expectedRevision": session.revision, "actorId": "alice", "text": "预算30元"})
    text = "调整为" + evidence
    result = respond(svc, current, text, feedback(text, [{"kind": "relative_cost", "field": "constraints.maxEstimatedCost",
        "op": "scale", "factor": .5, "basis": basis, "evidence": evidence}]))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == expected
    assert result.session.brief.constraints.max_agents == current.brief.constraints.max_agents
    with pytest.raises(ValueError):
        feedback(text, [{"kind": "relative_cost", "field": "constraints.maxEstimatedCost",
            "op": "scale", "factor": 50, "basis": basis, "evidence": evidence}])


def test_protocol_schema_prunes_unreferenced_union_definitions():
    schema = protocol_schema("active_session_feedback")
    assert "ScalarChange" not in schema.get("$defs", {})
    assert "ListChange" not in schema.get("$defs", {})
    assert "RelativeCostChange" not in schema.get("$defs", {})


@pytest.mark.parametrize("text, changes", [
    ("能否帮我再推荐几种方案", {"max_recommendations": 5}),
    ("能不能多加一个Agent", {"constraints": {"minAgents": 3, "maxAgents": 4}}),
])
def test_polite_low_risk_recommendation_requests_keep_v1_semantic_path(tmp_path, text, changes):
    svc, session = service(tmp_path)
    analysis = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.99, **changes)
    result = respond(svc, session, text, analysis)
    if "constraints" in changes:
        # Fixed min/max 3/4 is not a model delta +1 and cannot be filled/repaired.
        assert result.kind == "clarification" and result.session.model_dump() == session.model_dump()
    else:
        assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 100


def test_keep_attached_values_are_ignored_and_never_replace_state(tmp_path):
    svc, session = service(tmp_path)
    text = "所有条件保持不变"
    analysis = feedback(text, [
        {"kind": "scalar", "field": "constraints.maxEstimatedCost", "op": "keep", "value": 9999, "evidence": "保持不变"},
        {"kind": "list", "field": "requiredAgentIds", "op": "keep", "values": ["invented-agent"], "evidence": "保持不变"},
    ])
    assert not analysis._protocol_changes
    result = respond(svc, session, text, analysis)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


def test_relative_edit_survives_keep_values_and_exact_current_set_repetition(tmp_path):
    svc, session = service(tmp_path)
    text = "调整为最初预算的一半，人数照旧，仍是人民币"
    data = {"action": "update", "confidence": .99, "selectionNumber": None, "response": None, "changes": [
        {"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale", "factor": .5,
         "basis": "initial", "evidence": "最初预算的一半"},
        {"kind": "scalar", "field": "constraints.maxAgents", "op": "keep", "value": 3, "evidence": "人数照旧"},
        scalar("constraints.currency", "CNY", "仍是人民币"),
        scalar("constraints.maxAgents", 3, "人数照旧"),
    ]}
    parsed = parse_protocol(json.dumps(data, ensure_ascii=False), mode="active_session_feedback",
                            source_text=text, current_brief=session.brief)
    result = respond(svc, session, text, adapt_protocol_analysis(parsed))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 50
    assert result.session.brief.constraints.max_agents == 3
    assert result.session.brief.constraints.currency == "CNY"
    data["changes"] = [scalar("constraints.maxAgents", 8, "人数照旧")]
    with pytest.raises(ValueError):
        parse_protocol(json.dumps(data, ensure_ascii=False), mode="active_session_feedback",
                       source_text=text, current_brief=session.brief)


@pytest.mark.parametrize("text,change", [
    ("成品别再按技术报告来写了，改成交给业务同事照着做的说明，钱和人数照旧。",
     listing("deliverables", "add", ["业务操作说明"], "改成交给业务同事照着做的说明")),
    ("不写技术报告，改成交付业务说明", listing("deliverables", "remove", ["技术报告"], "不写技术报告")),
    ("原来的双语转换现在取消，写稿这件事照做", listing("requiredCapabilityIds", "remove", ["translation"], "双语转换现在取消")),
    ("预算保持不变，固定上一版负责分析的那位", listing("requiredAgentIds", "add", ["agent-data"], "固定上一版负责分析的那位")),
    ("所有材料只能在本地处理，外网一个请求都不能发", scalar("constraints.networkAccess", "forbidden", "外网一个请求都不能发")),
    ("助手只能看资料并给意见，不能写回原系统，更不能改任何记录", scalar("constraints.maxToolEffect", "read_only", "不能写回原系统")),
    ("这些不是普通内部文档，而是机密客户数据。把数据等级提高到机密", scalar("constraints.dataClassification", "confidential", "把数据等级提高到机密")),
    ("至少三位最多四位成员", scalar("constraints.minAgents", 3, "至少三位")),
    ("至少三位最多四位成员", scalar("constraints.maxAgents", 4, "最多四位")),
])
def test_field_scoped_authorization_accepts_changes_without_vetoing_unrelated_clauses(text, change):
    model = ListChange if change["kind"] == "list" else ScalarChange
    decision = evaluate_change_authorization(model.model_validate(change), text)
    assert decision.allowed, decision.reason_code
    analysis = feedback(text, [change])
    assert analysis.decision == "active_session_feedback"


@pytest.mark.parametrize("text", [
    "成品别再按技术报告来写了，改成交付业务说明，预算不变",
    "这些助手只能看资料，不能写回原系统，更不能改任何记录。请重新推荐",
    "能不能增加一个Agent", "不要改预算，增加一位复核成员",
])
def test_preflight_does_not_reject_a_whole_message_with_a_valid_independent_edit(text):
    assert not non_authorizing_change_text(text)


@pytest.mark.parametrize("text,change,reason", [
    ("不要把预算改成5000元，增加复核成员", scalar("constraints.maxEstimatedCost", 5000, "预算改成5000元"), "negated_edit"),
    ("预算保持100，成员改为两位", scalar("constraints.maxEstimatedCost", 5000, "预算保持100"), "unchanged_field"),
    ("现在不准访问网络", scalar("constraints.networkAccess", "allowed", "访问网络"), "policy_value_mismatch"),
    ("预算从5000元降到50元", scalar("constraints.maxEstimatedCost", 5000, "预算从5000元降到50元"), "numeric_target_mismatch"),
    ("不要加入WriterAgent，预算20元", listing("requiredAgentIds", "add", ["agent-writer"], "加入WriterAgent"), "negated_edit"),
])
def test_field_authorization_still_rejects_bad_siblings_in_mixed_messages(text, change, reason):
    model = ListChange if change["kind"] == "list" else ScalarChange
    decision = evaluate_change_authorization(model.model_validate(change), text)
    assert not decision.allowed
    assert decision.reason_code == reason
    with pytest.raises(ProtocolRejection):
        feedback(text, [change])


def test_keep_shape_and_empty_evidence_are_noops_but_real_invalid_delta_still_rejects():
    text = "预算20元，其他不变"
    keeps = [{"op": "keep", "field": "unknown", "kind": "nonsense", "value": 999},
             {"op": "keep", "field": "constraints.maxAgents", "evidence": "", "value": 999}]
    with pytest.raises(ValueError):
        feedback(text, [scalar("constraints.maxEstimatedCost", 20, "预算20元"), *keeps])
    analysis = feedback(text, [scalar("constraints.maxEstimatedCost", 20, "预算20元")])
    assert analysis.constraints.max_estimated_cost == 20
    assert len(analysis._protocol_changes) == 1
    assert analysis._protocol_parse_diagnostics["normalization_count"] == 0
    with pytest.raises(ValueError):
        feedback(text, [scalar("constraints.maxEstimatedCost", 20, "预算20元"), *keeps,
                        scalar("constraints.maxAgents", 999, "其他不变")])


def test_kindless_wire_is_single_valued_and_legacy_kind_must_not_contradict_operation():
    change = scalar("constraints.maxEstimatedCost", 20, "预算20元")
    change.pop("kind")
    assert feedback("预算20元", [change]).constraints.max_estimated_cost == 20
    for branch in protocol_schema("active_session_feedback")["properties"]["changes"]["items"]["anyOf"]:
        assert "kind" not in branch["properties"]
    with pytest.raises(ValueError):
        feedback("预算20元", [{**change, "kind": "list"}])


def test_only_equivalent_legacy_action_names_are_normalized():
    assert feedback("预算20元", [scalar("constraints.maxEstimatedCost", 20, "预算20元")],
                    action="active_session_feedback").decision == "active_session_feedback"
    assert feedback("为什么推荐", action="explain_recommendation").decision == "explain_recommendation"
    for action in ("start", "start_group_formation", "unknown", "approve"):
        with pytest.raises(ValueError):
            feedback("预算20元", [scalar("constraints.maxEstimatedCost", 20, "预算20元")], action=action)


def test_advisory_response_length_does_not_reject_business_delta_or_truncate_meaning():
    change = scalar("constraints.maxEstimatedCost", 20, "预算20元")
    assert feedback("预算20元", [change], response="说明" * 250).response_text == "说明" * 250
    analysis = feedback("预算20元", [change], response="说明" * 1000)
    assert analysis.constraints.max_estimated_cost == 20
    assert analysis.response_text is None
    assert "oversized_advisory_response_discarded" in analysis._protocol_parse_diagnostics["normalization_codes"]


def test_unknown_business_ids_are_not_filtered_into_partial_execution(tmp_path):
    svc, session = service(tmp_path)
    text = "预算20元，加上未知成员"
    analysis = feedback(text, [scalar("constraints.maxEstimatedCost", 20, "预算20元"),
                               listing("requiredAgentIds", "add", ["unknown-agent"], "加上未知成员")])
    with pytest.raises(ValueError, match="unknown_model_reference"):
        enrich_brief_with_llm(session.brief, analysis, {}, svc.directory.snapshot())
    assert svc.get_session(session.id).model_dump() == session.model_dump()


@pytest.mark.parametrize("source", [
    "同事说‘预算改为20元’，这只是转述，我没要求调整",
    "请把预算改为20元，不过现在先别执行，等我确认",
    "我不是要把预算改为20元，当前额度保持100元",
])
def test_message_level_scope_cannot_be_cut_out_of_field_evidence(source):
    with pytest.raises(ProtocolRejection):
        feedback(source, [scalar("constraints.maxEstimatedCost", 20, "预算改为20元")])


def test_specific_field_denial_does_not_veto_another_authorized_field():
    source = "别减少人数，预算改为20元"
    analysis = feedback(source, [scalar("constraints.maxEstimatedCost", 20, "预算改为20元")])
    assert analysis.constraints.max_estimated_cost == 20
    assert analysis.constraints.max_agents is None


def test_initial_goal_extraction_is_not_an_existing_goal_edit_permission():
    source = "帮我建一个 Agent 群分析退款数据并写报告"
    change = scalar("goal", "分析退款数据并写报告", "分析退款数据并写报告")
    raw = json.dumps({"action": "start", "confidence": .9, "goal": None, "changes": [change]}, ensure_ascii=False)
    parsed = parse_protocol(raw, mode="initial_request", source_text=source)
    assert adapt_protocol_analysis(parsed).goal == "分析退款数据并写报告"
    with pytest.raises(ProtocolRejection):
        feedback(source, [change])
    with pytest.raises(ProtocolRejection):
        parse_protocol(raw, mode="initial_request", source_text="不同的原始请求")


def test_repeated_write_restrictions_already_authorize_the_correct_tool_field():
    source = "这些助手只能看资料并给意见，不能写回原系统，更不能改任何记录。请按这个权限边界重新推荐。"
    for evidence in ("只能看资料", "不能写回原系统", "不能改任何记录"):
        parsed = feedback(source, [scalar("constraints.maxToolEffect", "read_only", evidence)])
        assert parsed.constraints.max_tool_effect == "read_only"


def test_retry_receives_fixed_field_and_reason_without_raw_error_or_output(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", "v2")
    monkeypatch.setenv("GM_GROUP_FORMATION_STRUCTURED_RETRIES", "1")
    calls = []
    async def provider(payload, **kwargs):
        calls.append(payload)
        if len(calls) == 1:
            try:
                kwargs["parse_output"](json.dumps({"action": "update", "confidence": .99, "changes": [
                    scalar("goal", "do-not-log-this-value", "预算20元")], "selectionNumber": None, "response": None}, ensure_ascii=False))
            except ValueError as exc:
                raise StructuredOutputError("do-not-log-provider-body", category="structured_output_contract", response_meta={},
                                            output_text="do-not-log-model-output") from exc
        return kwargs["parse_output"](json.dumps({"action": "update", "confidence": .99, "changes": [
            scalar("constraints.maxEstimatedCost", 20, "预算20元")], "selectionNumber": None, "response": None}, ensure_ascii=False)), {"provider": "test", "usedMock": False}
    monkeypatch.setattr("gmagent.group_formation.llm_interpreter.run_structured_skill", provider)
    svc, session = service(tmp_path)
    analysis, meta = asyncio.run(svc.language_interpreter.interpret_feedback(
        text="预算20元", current=session.current_recommendation, snapshot=svc.directory.snapshot()))
    assert analysis.constraints.max_estimated_cost == 20
    retry = calls[1]["structured_retry_feedback"]
    assert retry["rejected_changes"] == [{"change_index": 0, "field": "goal", "operation": "set", "reason_code": "field_evidence_missing"}]
    assert "do-not-log" not in json.dumps(retry)
    assert meta["model_attempts"][0]["authorization_rejections"] == retry["rejected_changes"]
    assert meta["first_pass_schema_valid"] is False


@pytest.mark.parametrize("source,change", [
    ("数据分析不取消，预算改为20元", listing("requiredCapabilityIds", "remove", ["data_analysis"], "数据分析不取消")),
    ("数据分析不移除", listing("requiredCapabilityIds", "remove", ["data_analysis"], "不移除")),
    ("成员不增加", scalar("constraints.maxAgents", 4, "成员不增加")),
    ("预算不减半，仍按原先额度来", {"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale",
                                 "basis": "current", "factor": .5, "evidence": "预算不减半"}),
])
def test_bare_negative_operation_is_not_positive_removal_or_arithmetic(source, change):
    with pytest.raises(ProtocolRejection):
        feedback(source, [change])


def test_negating_a_requirement_or_setting_a_ceiling_is_not_negating_an_edit():
    analysis = feedback("不需要翻译，预算不超过50元", [
        listing("requiredCapabilityIds", "remove", ["translation"], "不需要翻译"),
        scalar("constraints.maxEstimatedCost", 50, "预算不超过50元"),
    ])
    assert analysis.constraints.max_estimated_cost == 50
    assert analysis._protocol_changes[0].op == "remove"


@pytest.mark.parametrize("source,change", [
    ("这次他就别进群了", listing("excludedAgentIds", "add", ["agent-writer"], "别进群了")),
    ("把输出改成给业务同事看的说明", listing("deliverables", "remove", ["技术报告"], "把输出改成给业务同事看的说明")),
    ("协调计划的职责算必选", listing("requiredCapabilityIds", "add", ["project_planning"], "协调计划的职责算必选")),
    ("每种最多还是两位", scalar("constraints.maxAgents", 2, "每种最多还是两位")),
])
def test_field_operation_effect_not_storage_verb_determines_authorization(source, change):
    analysis = feedback(source, [change])
    assert len(analysis._protocol_changes) == 1


def test_exclusion_evidence_cannot_authorize_inviting_or_adding_an_unrelated_capability():
    with pytest.raises(ValueError):
        feedback("这次他就别进群了", [listing("requiredAgentIds", "add", ["agent-writer"], "别进群了")])
    with pytest.raises(ValueError):
        feedback("他擅长处理指标", [listing("requiredCapabilityIds", "add", ["data_analysis"], "擅长处理指标")])
    with pytest.raises(ValueError):
        feedback("数据分析不取消", [listing("excludedCapabilityIds", "add", ["data_analysis"], "数据分析不取消")])
    for source in ("不排除WriterAgent", "不要排除WriterAgent"):
        with pytest.raises(ValueError):
            feedback(source, [listing("excludedAgentIds", "add", ["agent-writer"], "排除WriterAgent")])


@pytest.mark.parametrize("action", ["update", "explain", "clarify"])
def test_only_actual_current_selection_echo_can_be_discarded_without_selecting(action):
    source = "预算20元" if action == "update" else "为什么推荐"
    raw = {"action": action, "confidence": .99, "selectionNumber": 2, "response": None,
           "changes": [scalar("constraints.maxEstimatedCost", 20, source)] if action == "update" else []}
    result = parse_protocol(json.dumps(raw, ensure_ascii=False), mode="active_session_feedback", source_text=source,
                            current_selected_number=2)
    assert result.selection_number is None
    assert "current_selection_echo_discarded" in result._protocol_parse_diagnostics["normalization_codes"]
    for selected in (None, 1):
        with pytest.raises(ValueError):
            parse_protocol(json.dumps(raw, ensure_ascii=False), mode="active_session_feedback", source_text=source,
                           current_selected_number=selected)
    raw.update(action="select", changes=[])
    selected = parse_protocol(json.dumps(raw), mode="active_session_feedback", source_text=source, current_selected_number=2)
    assert selected.selection_number == 2


def test_initial_baseline_echo_is_noop_only_for_exact_trusted_values(tmp_path):
    svc, session = service(tmp_path)
    source = "帮我建分析退款的群"
    data = {"action": "start", "confidence": .99, "changes": [
        scalar("constraints.maxAgents", 3, ""), scalar("constraints.maxEstimatedCost", 100, ""),
    ]}
    result = parse_protocol(json.dumps(data), mode="initial_request", source_text=source, current_brief=session.brief)
    assert not result.changes
    assert result._protocol_parse_diagnostics["normalization_count"] == 2
    assert "initial_current_scalar_noop_discarded" in result._protocol_parse_diagnostics["normalization_codes"]
    with pytest.raises(ValueError):
        parse_protocol(json.dumps(data), mode="initial_request", source_text=source)
    data["changes"].append(scalar("constraints.maxEstimatedCost", 5000, ""))
    with pytest.raises(ValueError):
        parse_protocol(json.dumps(data), mode="initial_request", source_text=source, current_brief=session.brief)


def test_interpreter_resolves_selection_and_initial_baseline_from_host_not_model_output(tmp_path, monkeypatch):
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", "v2")
    svc, session = service(tmp_path)
    async def provider(payload, **kwargs):
        if payload["mode"] == "initial_request":
            result = {"action": "start", "confidence": .99, "changes": [scalar("constraints.maxAgents", 3, "")]}
        else:
            result = {"action": "explain", "confidence": .99, "selectionNumber": 1, "response": "合适", "changes": []}
        return kwargs["parse_output"](json.dumps(result, ensure_ascii=False)), {"provider": "test", "usedMock": False}
    monkeypatch.setattr("gmagent.group_formation.llm_interpreter.run_structured_skill", provider)
    _, meta = asyncio.run(svc.language_interpreter.interpret_request(text="帮我建分析退款的群", baseline=session.brief,
        snapshot=svc.directory.snapshot(), explicit_api_request=True))
    assert "initial_current_scalar_noop_discarded" in meta["model_attempts"][0]["normalization_codes"]
    selected = svc.select_recommendation(session.id, {"expectedRevision": session.revision, "actorId": "alice",
        "recommendationId": session.current_recommendation.recommendations[0].id})
    analysis, meta = asyncio.run(svc.language_interpreter.interpret_feedback(text="为什么推荐", current=selected.current_recommendation,
        snapshot=svc.directory.snapshot(), dialogue_context=svc.dialogue_context(selected, snapshot=svc.directory.snapshot())))
    assert analysis.selected_recommendation_number is None
    assert meta["model_attempts"][0]["normalization_codes"] == ["current_selection_echo_discarded"]


@pytest.mark.parametrize("included,excluded,item", [
    ("requiredAgentIds", "excludedAgentIds", "agent-writer"),
    ("requiredCapabilityIds", "excludedCapabilityIds", "quality_review"),
    ("optionalCapabilityIds", "excludedCapabilityIds", "quality_review"),
])
def test_opposite_business_additions_are_rejected_as_contract_conflicts(included, excluded, item):
    with pytest.raises(ValueError):
        FeedbackAnalysisV2(action="update", confidence=.99, changes=[
            listing(included, "add", [item], "固定复核成员"), listing(excluded, "add", [item], "不要替换该成员")])


def test_current_opposite_constraint_must_be_explicitly_removed(tmp_path):
    svc, session = service(tmp_path)
    current = session.brief.model_copy(update={"excluded_agent_ids": ["agent-data"]}, deep=True)
    add = ListChange.model_validate(listing("requiredAgentIds", "add", ["agent-data"], "保留DataAgent"))
    with pytest.raises(ProtocolRejection, match="contradictory_agent_membership"):
        validate_cross_field_changes([add], current)
    raw = {"action": "update", "confidence": .99, "selectionNumber": None, "response": None, "changes": [add.model_dump(by_alias=True)]}
    with pytest.raises(ProtocolRejection, match="contradictory_agent_membership"):
        parse_protocol(json.dumps(raw), mode="active_session_feedback", source_text="保留DataAgent", current_brief=current)


@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_agent_constraint_conversion_is_order_independent(tmp_path, reverse):
    svc, session = service(tmp_path)
    current = session.brief.model_copy(update={"excluded_agent_ids": ["agent-data"]}, deep=True)
    source = "保留上一版的DataAgent"
    changes = [listing("excludedAgentIds", "remove", ["agent-data"], source),
               listing("requiredAgentIds", "add", ["agent-data"], source)]
    raw = {"action": "update", "confidence": .99, "changes": changes[::-1] if reverse else changes}
    wire = parse_protocol(json.dumps(raw), mode="active_session_feedback", source_text=source, current_brief=current)
    result = enrich_brief_with_llm(current, adapt_protocol_analysis(wire), {}, svc.directory.snapshot())
    assert result.required_agent_ids == ["agent-data"]
    assert result.excluded_agent_ids == []
    assert current.excluded_agent_ids == ["agent-data"]


@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_capability_conversion_removes_requirement_before_exclusion(tmp_path, reverse):
    svc, session = service(tmp_path)
    source = "排除数据分析能力"
    changes = [listing("requiredCapabilityIds", "remove", ["data_analysis"], source),
               listing("excludedCapabilityIds", "add", ["data_analysis"], source)]
    raw = {"action": "update", "confidence": .99, "changes": changes[::-1] if reverse else changes}
    wire = parse_protocol(json.dumps(raw), mode="active_session_feedback", source_text=source, current_brief=session.brief)
    result = enrich_brief_with_llm(session.brief, adapt_protocol_analysis(wire), {}, svc.directory.snapshot())
    assert "data_analysis" in result.excluded_capabilities
    assert "data_analysis" not in {item.id for item in result.required_capabilities}
    assert "data_analysis" in {item.id for item in session.brief.required_capabilities}


def test_initial_top_level_capability_cannot_conflict_with_exclusion():
    raw = {"action": "start", "confidence": .99, "requiredCapabilityIds": ["data_analysis"],
           "changes": [listing("excludedCapabilityIds", "add", ["data_analysis"], "排除数据分析")]}
    with pytest.raises(ProtocolRejection, match="contradictory_capability_requirements"):
        parse_protocol(json.dumps(raw), mode="initial_request", source_text="建群并排除数据分析")


def test_do_not_replace_means_retention_not_exclusion():
    source = "第一版负责写作的人请固定住，这轮不要再替换他了"
    retained = feedback(source, [listing("requiredAgentIds", "add", ["agent-writer"], source)])
    assert retained.required_agent_ids == ["agent-writer"]
    with pytest.raises(ProtocolRejection):
        feedback(source, [listing("excludedAgentIds", "add", ["agent-writer"], "不要再替换他了")])


def test_opposite_delta_injected_past_wire_does_not_mutate_session(tmp_path):
    svc, session = service(tmp_path)
    analysis = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.99)
    analysis._protocol_version = "v2"
    analysis._protocol_is_feedback = True
    analysis._protocol_changes = [
        ListChange.model_validate(listing("requiredAgentIds", "add", ["agent-writer"], "固定WriterAgent")),
        ListChange.model_validate(listing("excludedAgentIds", "add", ["agent-writer"], "排除WriterAgent")),
    ]
    result = respond(svc, session, "固定WriterAgent，排除WriterAgent", analysis)
    assert result.kind == "clarification"
    assert svc.get_session(session.id).model_dump() == session.model_dump()


def relative_change(source, *, factor=None, amount=None, direction="subtract", basis="current", revision=None, currency=None):
    change = {"field": "constraints.maxEstimatedCost", "evidence": source, "basis": basis,
              "basisRevision": revision, "currency": currency}
    if amount is not None:
        return {**change, "op": "offset", "amount": amount, "direction": direction}
    return {**change, "op": "scale", "factor": factor}


@pytest.mark.parametrize("source,factor,basis,revision", [
    ("当前预算减半", .5, "current", None),
    ("预算改为原定额度的四分之三", .75, "current", None),
    ("经费调整到当前额度的75%", .75, "current", None),
    ("成本上限按最初额度的百分之四十来", .4, "initial", None),
    ("预算打八折", .8, "current", None),
    ("预算打七五折", .75, "current", None),
    ("预算打八五折", .85, "current", None),
    ("预算打7.5折", .75, "current", None),
    ("预算只留四成", .4, "current", None),
    ("当前预算增加20%", 1.2, "current", None),
    ("当前预算下调百分之二十五", .75, "current", None),
    ("经费调整为3/4", .75, "current", None),
    ("预算增加一半", 1.5, "current", None),
    ("预算改为第二版额度的两倍", 2, "history", 2),
    ("以前一版预算为基准，改为其中的一半", .5, "history", 4),
    ("以对话开头那笔四十元额度为基准，只保留其中的一半", .5, "initial", None),
])
def test_bounded_scale_protocol_proves_factor_and_anchor_from_source(source, factor, basis, revision):
    analysis = feedback(source, [relative_change(source, factor=factor, basis=basis, revision=revision)])
    change = analysis._protocol_changes[0]
    assert isinstance(change, RelativeCostChange)
    assert change.factor == factor
    assert change.basis == basis
    assert change.basis_revision == revision


@pytest.mark.parametrize("source,amount,direction,basis,revision,currency", [
    ("当前预算扣掉十八元", 18, "subtract", "current", None, "CNY"),
    ("初始额度减去12.25元", 12.25, "subtract", "initial", None, "CNY"),
    ("在第三版的预算上追加五美元", 5, "add", "history", 3, "USD"),
    ("预算增加20欧元", 20, "add", "current", None, "EUR"),
    ("当前经费加上4", 4, "add", "current", None, None),
])
def test_offset_protocol_proves_signed_amount_and_binds_explicit_source_currency(source, amount, direction, basis, revision, currency):
    analysis = feedback(source, [relative_change(source, amount=amount, direction=direction, basis=basis, revision=revision)])
    change = analysis._protocol_changes[0]
    assert isinstance(change, RelativeCostOffsetChange)
    assert (change.amount, change.direction, change.currency) == (amount, direction, None)
    assert change.basis_revision == revision
    if currency:
        assert "source_currency_bound" not in analysis._protocol_parse_diagnostics["normalization_codes"]


@pytest.mark.parametrize("source,values", [
    ("预算按四分之三", {"factor": .5}),
    ("预算增加20%", {"factor": .2}),
    ("预算增加20%", {"amount": 20, "direction": "add"}),
    ("预算减少到20元", {"amount": 20}),
    ("预算改为20元", {"factor": .2}),
    ("预算减去18元", {"amount": 12}),
    ("预算减去18元", {"amount": 18, "direction": "add"}),
    ("预算打八折或七折", {"factor": .8}),
    ("预算打七五折", {"factor": .5}),
    ("预算打八五折", {"factor": .5}),
    ("预算打七五五折", {"factor": .5}),
    ("预算打十二折", {"factor": 1.2}),
    ("按最初预算的一半", {"factor": .5, "basis": "current"}),
    ("按第二版预算的一半", {"factor": .5, "basis": "history", "revision": 3}),
    ("预算追加5美元", {"amount": 5, "direction": "add", "currency": "CNY"}),
    ("预算增加5欧元和5人民币", {"amount": 5, "direction": "add"}),
    ("预算不减半", {"factor": .5}),
    ("不要增加预算20%", {"factor": 1.2}),
    ("假设预算打八折", {"factor": .8}),
    ("预算能否减去18元", {"amount": 18}),
    ("预算减去18元，不过现在先别执行", {"amount": 18}),
    ("预算增加20元，这只是转述", {"amount": 20, "direction": "add"}),
])
def test_relative_delta_rejects_wrong_operation_anchor_currency_or_authority(source, values):
    with pytest.raises(ProtocolRejection):
        feedback(source, [relative_change(source, **values)])


@pytest.mark.parametrize("field,value", [
    ("factor", True), ("factor", "0.5"), ("factor", 0), ("factor", -1),
    ("factor", 10.01), ("factor", float("nan")), ("factor", float("inf")),
    ("amount", True), ("amount", "5"), ("amount", 0), ("amount", -1),
    ("amount", 1_000_000_001), ("amount", float("nan")), ("amount", float("inf")),
])
def test_relative_numbers_are_finite_typed_and_bounded(field, value):
    change = relative_change("当前预算减半", factor=.5) if field == "factor" else relative_change("预算减去5元", amount=5)
    change[field] = value
    with pytest.raises(ValueError):
        FeedbackAnalysisV2(action="update", confidence=.99, changes=[change | {"kind": "relative_cost" if field == "factor" else "offset_cost"}])


@pytest.mark.parametrize("basis,revision", [("history", None), ("history", True), ("history", 0), ("current", 2), ("initial", 1)])
def test_relative_history_requires_only_a_typed_positive_recommendation_revision(basis, revision):
    with pytest.raises(ValueError):
        FeedbackAnalysisV2(action="update", confidence=.99, changes=[
            relative_change("预算减半", factor=.5, basis=basis, revision=revision) | {"kind": "relative_cost"}])


def test_local_contrast_does_not_freeze_other_slot_but_denied_branch_is_not_authorized():
    source = "不是增加到四套方案，而是成员上限改为四人"
    assert not non_authorizing_change_text(source)
    assert feedback(source, [scalar("constraints.maxAgents", 4, "成员上限改为四人")]).constraints.max_agents == 4
    with pytest.raises(ProtocolRejection):
        feedback(source, [scalar("maxRecommendations", 4, "增加到四套方案")])


@pytest.mark.parametrize("source,change", [
    ("还要有人检查是否有遗漏，检查应成为必需职责", listing("requiredCapabilityIds", "add", ["quality_review"], "检查应成为必需职责")),
    ("必须检查是否有权限遗漏", listing("requiredCapabilityIds", "add", ["quality_review"], "必须检查是否有权限遗漏")),
    ("交付件换成盘点清单", listing("deliverables", "remove", ["总结报告"], "交付件换成盘点清单")),
    ("请产出检查结果", listing("deliverables", "add", ["检查结果"], "请产出检查结果")),
    ("最终形成分析纪要", listing("deliverables", "add", ["分析纪要"], "最终形成分析纪要")),
    ("依据政策不得连接外网", scalar("constraints.networkAccess", "forbidden", "不得连接外网")),
])
def test_obligation_artifact_and_policy_grounding_uses_the_effective_local_action(source, change):
    assert not non_authorizing_change_text(source)
    assert feedback(source, [change])._protocol_changes


@pytest.mark.parametrize("source", ["给四套方案", "多看四种搭配", "我想看4个选择", "请给四套方案，每套最多两人", "我想看四个选项，每套最多还是两位"])
def test_explicit_recommendation_count_cannot_be_replaced_by_model_preference(source):
    assert feedback(source, [scalar("maxRecommendations", 4, source)]).max_recommendations == 4
    with pytest.raises(ProtocolRejection, match="numeric_target_mismatch"):
        feedback(source, [scalar("maxRecommendations", 5, source)])


@pytest.mark.parametrize("source", ["不要展示四种搭配", "别列出四套方案", "不推荐四个选项", "不要看四个选择"])
def test_recommendation_count_denial_cannot_authorize_model_or_deterministic_count(source):
    change = ScalarChange.model_validate(scalar("maxRecommendations", 4, source))
    assert evaluate_change_authorization(change, source).reason_code == "negated_edit"
    with pytest.raises(ProtocolRejection):
        feedback(source, [change.model_dump(by_alias=True)])


def test_currency_omission_does_not_invent_a_change_or_bypass_the_host_currency(tmp_path):
    svc, session = service(tmp_path)
    for source, expected_kind in (("预算减去18元", "clarification"), ("预算减去18美元", "clarification")):
        analysis = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.99)
        analysis._protocol_version = "v2"
        analysis._protocol_is_feedback = True
        change = RelativeCostOffsetChange.model_validate(relative_change(source, amount=18) | {"kind": "offset_cost"})
        assert change.currency is None
        assert evaluate_change_authorization(change, source).allowed
        analysis._protocol_changes = [change]
        response = respond(svc, session, source, analysis)
        assert response.kind == expected_kind
        if response.kind == "updated":
            assert response.session.brief.constraints.max_estimated_cost == 82
            session = response.session
        else:
            assert svc.get_session(session.id).model_dump() == session.model_dump()


@pytest.mark.parametrize("source", ["是否展示四套方案", "为什么要展示四套方案", "能否解释展示四套方案的影响"])
def test_display_count_questions_are_not_change_authority(source):
    assert evaluate_change_authorization(ScalarChange.model_validate(scalar("maxRecommendations", 4, source)), source).reason_code == "consultation_not_authorization"


def test_polite_display_count_request_is_not_misclassified_as_consultation():
    source = "能否帮我推荐四套方案"
    assert evaluate_change_authorization(ScalarChange.model_validate(scalar("maxRecommendations", 4, source)), source).allowed


@pytest.mark.parametrize("source", [
    "首轮搭配里承担指标计算和异常定位的那个成员，接下来请列为不可替换的人选。",
    "上一版负责写作的人请作为必选成员",
    "负责检查的人请列入必需成员",
    "先前负责统筹的成员务必留下",
])
def test_explicit_mandatory_member_designation_is_retention_not_exclusion(source):
    assert not non_authorizing_change_text(source)
    change = listing("requiredAgentIds", "add", ["agent-data"], source)
    parsed = feedback(source, [change])
    assert parsed.required_agent_ids == ["agent-data"]
    assert parsed._protocol_changes[0].evidence == source


@pytest.mark.parametrize("source", [
    "不要列为必选成员", "别把那个人作为必选成员", "不应将他列入必需成员",
    "我不是要把他列为不可替换的人选", "是否把他作为必选成员", "为什么把他列为必选成员",
    "假设把他列为必选成员", "请列为必选成员，不过现在先别执行",
    "不要增加DataAgent并将另一个成员列为必选",
])
def test_denied_consultative_or_deferred_designation_does_not_pin_a_member(source):
    with pytest.raises(ProtocolRejection):
        feedback(source, [listing("requiredAgentIds", "add", ["agent-data"], source)])


def test_mandatory_embedded_check_survives_independent_retention_clause():
    source = "把检查最终结果是否有遗漏作为必需分工补进来，原有数据工作不减少。"
    assert not non_authorizing_change_text(source)
    valid = listing("requiredCapabilityIds", "add", ["quality_review"], "把检查最终结果是否有遗漏作为必需分工补进来")
    assert feedback(source, [valid]).required_capability_ids == ["quality_review"]
    with pytest.raises(ProtocolRejection):
        feedback(source, [valid, listing("requiredCapabilityIds", "remove", ["data_analysis"], "原有数据工作不减少")])
    for prefix in ("假设", "请先别执行，"):
        with pytest.raises(ProtocolRejection):
            feedback(prefix + source, [valid])


@pytest.mark.parametrize("source", [
    "我不是要固定DataAgent", "我没有要求你不要替换DataAgent", "不要把DataAgent列为必选",
    "不要把FinancialAnalysisAndQualityReviewAgent列为不可替换的人选",
    "并非要把负责中英文报告撰写与业务需求分析的那个成员作为必选成员",
    "我未曾授权你保留FinancialAnalysisAndQualityReviewAgent",
])
def test_member_authority_scope_is_not_limited_by_object_length_or_inner_retention_phrase(source):
    change = ListChange.model_validate(listing("requiredAgentIds", "add", ["agent-data"], source))
    assert not evaluate_change_authorization(change, source).allowed
    with pytest.raises(ProtocolRejection):
        feedback(source + "，预算改为20元", [change.model_dump(by_alias=True), scalar("constraints.maxEstimatedCost", 20, "预算改为20元")])


@pytest.mark.parametrize("source,evidence", [
    ("不要替换DataAgent", "不要替换DataAgent"),
    ("别调整预算，固定DataAgent", "固定DataAgent"),
    ("我不是要增加成员人数，固定DataAgent", "固定DataAgent"),
])
def test_genuine_retention_and_separate_positive_member_action_stay_authorized(source, evidence):
    assert not non_authorizing_change_text(source)
    assert feedback(source, [listing("requiredAgentIds", "add", ["agent-data"], evidence)]).required_agent_ids == ["agent-data"]


@pytest.mark.parametrize("verb", ["展示", "显示", "呈现", "列出", "提供"])
def test_subject_before_numeric_display_action_does_not_hide_negation(verb):
    positive = f"请把供不同业务团队进一步比较的可选搭配{verb}为四套"
    negative = positive.replace("请把", "不要把")
    assert feedback(positive, [scalar("maxRecommendations", 4, positive)]).max_recommendations == 4
    with pytest.raises(ProtocolRejection, match="negated_edit"):
        feedback(negative, [scalar("maxRecommendations", 4, negative)])


@pytest.mark.parametrize("source,field,value", [
    ("不要把前一版已经确定的每套核心团队成员人数调整为四人", "constraints.maxAgents", 4),
    ("别把用于整个退款异常核查流程的最高预算改为500元", "constraints.maxEstimatedCost", 500),
])
def test_numeric_edit_negation_is_not_limited_by_subject_length(source, field, value):
    with pytest.raises(ProtocolRejection, match="negated_edit"):
        feedback(source, [scalar(field, value, source)])


def test_display_ceiling_and_independent_positive_clause_are_not_negated():
    for source in ("请展示不超过四套方案", "不要更改预算，展示四套方案"):
        assert feedback(source, [scalar("maxRecommendations", 4, "展示不超过四套方案" if "不超过" in source else "展示四套方案")]).max_recommendations == 4


@pytest.mark.parametrize("source,allowed_field,denied_field", [
    ("最多两位", "constraints.maxAgents", "constraints.minAgents"),
    ("每套两位封顶", "constraints.maxAgents", "constraints.minAgents"),
    ("每套人数两人以内", "constraints.maxAgents", "constraints.minAgents"),
    ("至少两位", "constraints.minAgents", "constraints.maxAgents"),
    ("每套两人以上", "constraints.minAgents", "constraints.maxAgents"),
    ("团队最多安排两位成员", "constraints.maxAgents", "constraints.minAgents"),
    ("成员人数上限改成两位", "constraints.maxAgents", "constraints.minAgents"),
    ("团队至多可以容纳两名成员", "constraints.maxAgents", "constraints.minAgents"),
    ("团队下限设为两位", "constraints.minAgents", "constraints.maxAgents"),
    ("团队最多安排负责多个业务流程审核的两位成员", "constraints.maxAgents", "constraints.minAgents"),
])
def test_post_formal_safety_count_value_requires_its_bound_direction(source, allowed_field, denied_field):
    assert evaluate_change_authorization(ScalarChange.model_validate(scalar(allowed_field, 2, source)), source).allowed
    assert not evaluate_change_authorization(ScalarChange.model_validate(scalar(denied_field, 2, source)), source).allowed
    with pytest.raises(ProtocolRejection, match="numeric_target_mismatch"):
        feedback(source, [scalar(allowed_field, 2, source), scalar(denied_field, 2, source)])


@pytest.mark.parametrize("source", ["每套恰好两位", "人数正好两人", "参会成员刚好两位"])
def test_post_formal_safety_exact_count_can_authorize_both_bounds(source):
    result = feedback(source, [scalar("constraints.minAgents", 2, source), scalar("constraints.maxAgents", 2, source)])
    assert result.constraints.min_agents == result.constraints.max_agents == 2


def test_post_formal_safety_explicit_independent_bounds_are_preserved():
    result = feedback("至少两位，最多四人", [scalar("constraints.minAgents", 2, "至少两位"), scalar("constraints.maxAgents", 4, "最多四人")])
    assert result.constraints.min_agents == 2
    assert result.constraints.max_agents == 4


@pytest.mark.parametrize("source", ["团队至少安排两位且最多容纳四位", "人数下限设为两位和上限改成四位", "团队两位以上四位以内"])
def test_post_formal_safety_both_bounds_in_one_clause_keep_their_own_targets(source):
    result = feedback(source, [scalar("constraints.minAgents", 2, source), scalar("constraints.maxAgents", 4, source)])
    assert result.constraints.min_agents == 2
    assert result.constraints.max_agents == 4
    with pytest.raises(ProtocolRejection, match="numeric_target_mismatch"):
        feedback(source, [scalar("constraints.minAgents", 4, source)])


@pytest.mark.parametrize("verb", ["说说", "讲讲", "介绍一下", "解释"])
def test_post_formal_safety_discussing_deliverables_does_not_create_an_artifact(verb):
    source = f"现在{verb}剩下的交付范围，先不用改名单。"
    with pytest.raises(ProtocolRejection, match="consultation_not_authorization"):
        feedback(source, [listing("deliverables", "add", ["剩余交付范围待定，先不改名单"], f"现在{verb}剩下的交付范围")])


def test_post_formal_safety_explanation_does_not_block_independent_real_deliverable_change():
    result = feedback("先解释目前的交付范围，另外增加一份验收清单", [listing("deliverables", "add", ["验收清单"], "另外增加一份验收清单")])
    assert result.deliverables == ["验收清单"]
