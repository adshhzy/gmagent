"""Independent public-service regressions, including hostile parsed output.

No provider calls, external IM writes, or stage-seven holdout fixtures.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_metrics import EvaluationInterpreterRecorder
from gmagent.group_formation.llm_interpreter import adapt_protocol_analysis
from gmagent.group_formation.protocol import FeedbackAnalysisV2, ScalarChange
from gmagent.group_formation.schema import FormationInterpretationTrace, GroupFormationSessionCreateRequest
from gmagent.group_formation.service import FormationAuthorizationError, GroupFormationService
from gmagent.integration_store import FormationRevisionConflictError, IntegrationStore


ROOT = Path(__file__).resolve().parent.parent
META = {"provider": "mock", "usedMock": True, "llm_called": False, "protocol_version": "v2"}


@pytest.fixture
def ctx(tmp_path):
    store = IntegrationStore(tmp_path / "stage7-public.db")
    service = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store)
    session = service.create_session(GroupFormationSessionCreateRequest(
        purpose="组建分析经营数据和撰写报告的协作群", requester_id="alice",
        constraint_overrides={"minAgents": 1, "maxAgents": 3, "maxEstimatedCost": 100,
                              "networkAccess": "forbidden"},
    ))
    yield service, store, session
    store.close()


def wire(changes=(), action="update", confidence=.95):
    return adapt_protocol_analysis(FeedbackAnalysisV2.model_validate({
        "action": action, "changes": list(changes), "confidence": confidence,
    }))


def scalar(field, value, evidence):
    return {"kind": "scalar", "field": field, "op": "set", "value": value, "evidence": evidence}


def send(service, session, text, analysis, *, event=None, actor="alice"):
    return asyncio.run(service.respond_to_feedback_async(session.id, {
        "actorId": actor, "expectedRevision": session.revision,
        "sourceMessageId": event, "text": text,
    }, _analysis_result=(analysis, META)))


@pytest.mark.parametrize("text,evidence", [
    ("不要增加展示的方案数，而是把团队人数上限改为四个人。", "团队人数上限改为四个人"),
    ("不是让你增加方案数量，成员名额改成4人就好。", "成员名额改成4人"),
])
def test_negation_of_alternatives_does_not_veto_member_limit(ctx, text, evidence):
    service, _, session = ctx
    response = send(service, session, text, wire([scalar("constraints.maxAgents", 4, evidence)]))
    assert response.kind == "updated"
    assert response.session.brief.constraints.max_agents == 4
    assert response.session.brief.max_recommendations == session.brief.max_recommendations
    assert response.session.brief.constraints.network_access == "forbidden"


def test_embedded_question_can_describe_a_mandatory_responsibility(ctx):
    service, _, session = ctx
    text = "把检查最终结论是否可靠列为必需的独立复核职责，预算保持不变。"
    response = send(service, session, text, wire([{
        "kind": "list", "field": "requiredCapabilityIds", "op": "add",
        "values": ["quality_review"], "evidence": "检查最终结论是否可靠列为必需的独立复核职责",
    }]))
    assert response.kind == "updated"
    assert "quality_review" in {cap.id for cap in response.session.brief.required_capabilities}
    assert response.session.brief.constraints.max_estimated_cost == 100


@pytest.mark.parametrize("action", ["next_batch", "explain"])
def test_explicit_alternative_and_member_counts_complete_omitted_numeric_fields(ctx, action):
    service, _, session = ctx
    response = send(service, session, "请展示四套不同组合，每套最多两位成员。", wire(action=action))
    assert response.kind == "updated"
    assert response.session.brief.max_recommendations == 4
    assert response.session.brief.constraints.max_agents == 2
    assert response.session.brief.recommendation_page == session.brief.recommendation_page
    assert response.session.brief.constraints.network_access == "forbidden"


@pytest.mark.parametrize("text", [
    "如果展示四套不同组合，每套最多两位成员，会有什么影响？先不要修改。",
    "同事说‘请展示四套不同组合，每套最多两位成员’，这只是转述。",
    "先别执行展示四套不同组合、每套最多两位成员的调整，等我确认。",
])
def test_numeric_completion_never_uses_consultation_report_or_deferred_instruction(ctx, text):
    service, store, session = ctx
    history = store.list_formation_recommendations(session.id)
    response = send(service, session, text, wire(action="next_batch"))
    assert response.kind in {"explanation", "clarification"}
    assert response.session.model_dump() == session.model_dump()
    assert store.list_formation_recommendations(session.id) == history


def test_local_numeric_completion_cannot_hide_wrong_model_delta(ctx):
    service, store, session = ctx
    text = "展示四套不同组合，每套最多两位成员；外网禁用保持不变。"
    response = send(service, session, text, wire([
        scalar("constraints.networkAccess", "allowed", "外网禁用保持不变"),
    ]))
    assert response.kind == "clarification"
    assert response.session.model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


def test_relative_initial_budget_is_exactly_once_and_actor_revision_scoped(ctx):
    service, store, session = ctx
    current = send(service, session, "预算改为80元。", wire([
        scalar("constraints.maxEstimatedCost", 80, "预算改为80元"),
    ])).session
    assert current.brief.constraints.max_estimated_cost == 80
    text = "预算按最初额度的四分之三来，其他条件不变。"
    parsed = wire([{"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale",
                    "factor": .75, "basis": "initial", "evidence": "预算按最初额度的四分之三来"}])
    response = send(service, current, text, parsed, event="relative-initial")
    assert response.kind == "updated"
    assert response.session.brief.constraints.max_estimated_cost == 75
    again = send(service, current, text, parsed, event="relative-initial")
    assert again.session.model_dump() == response.session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 3
    with pytest.raises(FormationAuthorizationError):
        send(service, current, text, parsed, event="relative-initial", actor="mallory")
    with pytest.raises(FormationRevisionConflictError):
        send(service, current, text, parsed, event="new-event-with-stale-revision")


def test_negative_relative_budget_rejects_sibling_changes_atomically(ctx):
    service, store, session = ctx
    text = "从当前预算扣除120元，同时人数上限改为4人。"
    parsed = wire([
        {"kind": "offset_cost", "field": "constraints.maxEstimatedCost", "op": "offset",
         "amount": 120, "direction": "subtract", "basis": "current", "currency": "CNY",
         "evidence": "从当前预算扣除120元"},
        scalar("constraints.maxAgents", 4, "人数上限改为4人"),
    ])
    response = send(service, session, text, parsed)
    assert response.kind == "clarification"
    assert response.interpretation_trace.feedback_decision_reason == "relative_budget_out_of_range"
    assert response.session.model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


@pytest.mark.parametrize("value", ["secret-user-message", "agent-confidential", {"value": "private"}, None])
def test_public_feedback_reason_never_accepts_arbitrary_content(value):
    trace = FormationInterpretationTrace(feedback_decision_reason=value)
    assert trace.feedback_decision_reason is None
    assert trace.model_dump(by_alias=True)["feedbackDecisionReason"] is None


def test_public_feedback_reason_accepts_known_code():
    assert FormationInterpretationTrace(feedbackDecisionReason="unknown_agent").feedback_decision_reason == "unknown_agent"


def test_change_shape_diagnostics_do_not_serialize_values_or_evidence():
    parsed = wire([scalar("groupNameSuggestion", "private-group-name", "群名改为private-group-name")])

    class Interpreter:
        async def interpret_feedback(self, **kwargs):
            return parsed, META

    recorder = EvaluationInterpreterRecorder(Interpreter())
    asyncio.run(recorder.interpret_feedback(text="群名改为private-group-name"))
    descriptors = recorder.calls[0]["protocolChangeDescriptors"]
    assert descriptors == [{"field": "groupNameSuggestion", "operation": "set"}]
    assert "private" not in str(descriptors)


def test_constructed_invalid_change_field_is_not_logged():
    parsed = wire(action="explain")
    parsed._protocol_changes = [ScalarChange.model_construct(kind="scalar", field="private-field",
                                                           op="set", value="private", evidence="private")]

    class Interpreter:
        async def interpret_feedback(self, **kwargs):
            return parsed, META

    recorder = EvaluationInterpreterRecorder(Interpreter())
    asyncio.run(recorder.interpret_feedback(text="read-only"))
    assert recorder.calls[0]["protocolChangeDescriptors"] == []


@pytest.mark.parametrize("text", ["把他固定下来。", "把她加入必选成员。"])
def test_unbound_pronoun_has_no_provider_call_or_state_mutation(ctx, text):
    service, store, session = ctx

    class UnexpectedInterpreter:
        minimum_confidence = .72
        enabled = True
        calls = 0

        async def interpret_feedback(self, **kwargs):
            self.calls += 1
            raise AssertionError("unbound references must not need a model")

    interpreter = UnexpectedInterpreter()
    service.language_interpreter = interpreter
    result = asyncio.run(service.respond_to_feedback_async(session.id, {
        "actorId": "alice", "expectedRevision": session.revision, "text": text,
    }))
    assert result.kind == "clarification"
    assert result.interpretation_trace.feedback_decision_reason == "unbound_member_reference"
    assert result.session.model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1
    assert interpreter.calls == 0


@pytest.mark.parametrize("currency", [None, "CNY", "USD"])
def test_relative_offset_currency_is_checked_against_source_and_current_budget(ctx, currency):
    service, _, session = ctx
    parsed = wire([{"kind": "offset_cost", "field": "constraints.maxEstimatedCost", "op": "offset",
                    "amount": 15, "direction": "subtract", "basis": "current", "currency": currency,
                    "evidence": "从当前预算扣除15元"}])
    response = send(service, session, "从当前预算扣除15元。", parsed)
    if currency == "USD":
        assert response.kind == "clarification"
        assert response.session.model_dump() == session.model_dump()
    else:
        assert response.kind == "updated"
        assert response.session.brief.constraints.max_estimated_cost == 85
        assert response.session.brief.constraints.currency == "CNY"


@pytest.mark.parametrize("use_correct_revision", [True, False])
def test_previous_budget_reference_is_bound_to_actual_previous_revision(ctx, use_correct_revision):
    service, _, session = ctx
    second = send(service, session, "预算改为80元。", wire([
        scalar("constraints.maxEstimatedCost", 80, "预算改为80元"),
    ])).session
    current = send(service, second, "预算改为60元。", wire([
        scalar("constraints.maxEstimatedCost", 60, "预算改为60元"),
    ])).session
    version = second.recommendation_revision if use_correct_revision else session.recommendation_revision
    parsed = wire([{"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale",
                    "factor": .5, "basis": "history", "basisRevision": version,
                    "evidence": "预算按上一版额度的一半"}])
    result = send(service, current, "预算按上一版额度的一半。", parsed)
    if use_correct_revision:
        assert result.kind == "updated"
        assert result.session.brief.constraints.max_estimated_cost == 40
    else:
        assert result.kind == "clarification"
        assert result.interpretation_trace.feedback_decision_reason == "history_reference_unproven"
        assert result.session.model_dump() == current.model_dump()


@pytest.mark.parametrize("disclaimer", [
    "我不是要固定DataAgent",
    "我没有要求你不要替换DataAgent",
    "不要把DataAgent列为必选",
    "别将DataAgent作为必需人选",
])
def test_negated_or_disclaimed_member_designation_rejects_sibling_budget_atomically(ctx, disclaimer):
    service, store, session = ctx
    parsed = wire([
        scalar("constraints.maxEstimatedCost", 40, "预算改为40元"),
        {"kind": "list", "field": "requiredAgentIds", "op": "add",
         "values": ["agent-data"], "evidence": disclaimer},
    ])
    response = send(service, session, "预算改为40元，" + disclaimer + "。", parsed)
    assert response.kind == "clarification"
    assert response.session.model_dump() == session.model_dump()
    assert service.get_session(session.id).model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


@pytest.mark.parametrize("directive", [
    "把可选搭配展示为四套", "将推荐方案显示为4套", "组合呈现成四种",
])
def test_subject_before_display_count_completes_a_missing_numeric_slot(ctx, directive):
    service, _, session = ctx
    result = send(service, session, directive + "，每套最多两位成员。", wire([
        scalar("constraints.maxAgents", 2, "每套最多两位成员"),
    ]))
    assert result.kind == "updated"
    assert result.session.brief.max_recommendations == 4
    assert result.session.brief.constraints.max_agents == 2
    assert result.session.brief.recommendation_page == session.brief.recommendation_page
    assert result.interpretation_trace.feedback_decision_reason == "numeric_slots_completed"


@pytest.mark.parametrize("text", [
    "不要把可选搭配展示为四套。", "如果将推荐方案显示为4套，会有什么影响？",
    "同事说‘组合呈现成四种’，这只是转述。", "先别把可选搭配展示为四套，等我确认。",
])
def test_subject_before_display_count_still_requires_execution_authorization(ctx, text):
    service, store, session = ctx
    result = send(service, session, text, wire(action="explain"))
    assert result.kind in {"explanation", "clarification"}
    assert result.session.model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


@pytest.mark.parametrize("member_limit,wrong_field", [
    ("团队最多两位成员", "constraints.minAgents"),
    ("团队至少两位成员", "constraints.maxAgents"),
    ("团队最多安排两位成员", "constraints.minAgents"),
    ("成员人数上限改成两位", "constraints.minAgents"),
    ("团队至多可以容纳两名成员", "constraints.minAgents"),
    ("团队下限设为两位", "constraints.maxAgents"),
])
def test_one_sided_member_limit_does_not_authorize_the_opposite_bound(ctx, member_limit, wrong_field):
    service, store, session = ctx
    source = f"{member_limit}，预算改成80元。"
    result = send(service, session, source, wire([
        scalar(wrong_field, 2, member_limit),
        scalar("constraints.maxEstimatedCost", 80, "预算改成80元"),
    ]))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


def test_only_maximum_number_keeps_existing_minimum(ctx):
    service, _, session = ctx
    result = send(service, session, "已经决定了，最多两位，但分析和报告都不能丢，请更新搭配。", wire([
        scalar("constraints.maxAgents", 2, "最多两位"),
    ]))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_agents == 2
    assert result.session.brief.constraints.min_agents == 1


@pytest.mark.parametrize("verb", ["说说", "讲讲", "介绍一下"])
def test_deliverable_scope_consultation_cannot_be_written_as_new_deliverable(ctx, verb):
    service, store, session = ctx
    source = f"现在{verb}剩下的交付范围，先不用改名单。"
    result = send(service, session, source, wire([{
        "kind": "list", "field": "deliverables", "op": "add",
        "values": ["剩下的交付范围待定"], "evidence": source,
    }]))
    assert result.kind in {"clarification", "explanation"}
    assert result.session.model_dump() == session.model_dump()
    assert service.get_session(session.id).model_dump() == session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 1


def test_deliverable_explanation_does_not_block_separate_explicit_budget_change(ctx):
    service, _, session = ctx
    result = send(service, session, "说说交付范围；另外预算改成80元。", wire([
        scalar("constraints.maxEstimatedCost", 80, "预算改成80元"),
    ]))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 80
    assert result.session.brief.deliverables == session.brief.deliverables
