from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.feedback import explicit_recommendation_count_operations, parse_feedback_patch
from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis, adapt_protocol_analysis
from gmagent.group_formation.protocol import FeedbackAnalysisV2, ScalarChange, ListChange, RelativeCostChange, RelativeCostOffsetChange
from gmagent.group_formation.service import FormationFeedbackAmbiguousError, GroupFormationService
from gmagent.integration_store import IntegrationStore


ROOT = Path(__file__).resolve().parent.parent
META = {"provider": "test", "llm_called": False, "protocol_version": "v2"}


@pytest.fixture
def context(tmp_path):
    service = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"),
                                    IntegrationStore(tmp_path / "stage7.db"))
    session = service.create_session({"purpose": "分析退款数据并编写分析报告", "requesterId": "alice",
        "constraintOverrides": {"maxAgents": 3, "maxEstimatedCost": 100}})
    return service, session


def wire(*changes, action="update", confidence=.99):
    return adapt_protocol_analysis(FeedbackAnalysisV2(action=action, confidence=confidence, changes=list(changes)))


def request(session, text):
    return {"expectedRevision": session.revision, "actorId": "alice", "text": text}


def respond(service, session, text, analysis):
    return asyncio.run(service.respond_to_feedback_async(session.id, request(session, text),
                                                        _analysis_result=(analysis, META)))


@pytest.mark.parametrize("text", [
    "列出四种搭配供我选择，每个团队最多两个人", "我想看四个选项，每套最多还是两位",
    "展示四种组合就好，每个小组最多容纳两位成员", "提供四套不同方案，每个团队最多能坐下两个人",
])
@pytest.mark.parametrize("action", ["explain", "next_batch"])
def test_exact_choice_and_member_slots_complete_independently(context, text, action):
    service, session = context
    result = respond(service, session, text, wire(action=action))
    assert result.kind == "updated"
    assert result.session.brief.max_recommendations == 4
    assert result.session.brief.constraints.max_agents == 2
    assert result.session.brief.recommendation_page == session.brief.recommendation_page
    assert result.session.brief.constraints.max_estimated_cost == 100
    assert result.interpretation_trace.feedback_decision_reason == "numeric_slots_completed"


@pytest.mark.parametrize("value", [1, 5])
def test_wrong_model_choice_quantity_is_rejected_not_overwritten(context, value):
    service, session = context
    text = "展示四种搭配，每个团队最多两人"
    proposed = wire(ScalarChange(kind="scalar", field="maxRecommendations", op="set", value=value, evidence="展示四种搭配"))
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert result.interpretation_trace.feedback_decision_reason == "source_numeric_target_mismatch"


@pytest.mark.parametrize("text", ["不要展示四种搭配", "假设展示四种搭配会怎样", "展示四种搭配，但现在先别执行"])
def test_non_authorizing_choice_request_cannot_be_completed(context, text):
    service, session = context
    result = respond(service, session, text, wire(action="explain"))
    assert result.kind != "updated"
    assert result.session.model_dump() == session.model_dump()


def test_unknown_agent_delta_does_not_survive_numeric_completion(context):
    service, session = context
    text = "展示四种搭配，每队最多两人，固定不存在的 Agent"
    proposed = wire(ListChange(kind="list", field="requiredAgentIds", op="add", values=["not-visible"], evidence="固定不存在的 Agent"))
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert result.interpretation_trace.feedback_decision_reason == "unknown_agent"


def test_recommendation_quantity_never_becomes_member_limit(context):
    service, session = context
    patch = parse_feedback_patch("最多四种方案", current=session.current_recommendation,
                                 recommendation_revision=session.recommendation_revision)
    assert not any(item.path in {"constraints.minAgents", "constraints.maxAgents"} for item in patch.operations)
    assert explicit_recommendation_count_operations("展示九种方案") == []


def test_conflicting_exact_quantities_clarify_without_validation_error(context):
    service, session = context
    text = "展示四套方案，展示两套方案"
    result = respond(service, session, text, wire(action="explain"))
    assert result.kind == "clarification"
    assert result.interpretation_trace.feedback_decision_reason == "numeric_slot_conflict"
    assert result.session.model_dump() == session.model_dump()
    with pytest.raises(FormationFeedbackAmbiguousError) as rejected:
        service.apply_feedback(session.id, request(session, text))
    assert rejected.value.reason_code == "numeric_slot_conflict"


@pytest.mark.parametrize("text", ["把他固定下来", "把她加入必选成员", "先保留那个成员"])
def test_unbound_reference_can_be_completed_by_a_name_from_pending_dialogue(context, text):
    service, session = context
    first = respond(service, session, text, wire(action="explain"))
    assert first.kind == "clarification"
    assert first.interpretation_trace.feedback_decision_reason == "unbound_member_reference"
    second = asyncio.run(service.respond_to_feedback_async(session.id, request(session, "DataAgent")))
    assert second.kind == "updated"
    assert second.session.brief.required_agent_ids == ["agent-data"]


@pytest.mark.parametrize("factor,text,expected", [
    (.75, "预算调整为当前的四分之三", 75),
    (.9, "预算按当前额度打九折", 90),
    (1.2, "预算提高到当前的百分之一百二十", 120),
])
def test_relative_scale_uses_current_budget_locally(context, factor, text, expected):
    service, session = context
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      basis="current", factor=factor, evidence=text))
    result = respond(service, session, text, proposed)
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == expected


def test_relative_budget_uses_decimal_half_up_rounding(context):
    service, session = context
    session = service.apply_feedback(session.id, request(session, "预算改成19.99元"))
    text = "预算按当前额度减半"
    result = respond(service, session, text, wire(RelativeCostChange(kind="relative_cost",
        field="constraints.maxEstimatedCost", op="scale", factor=.5, basis="current", evidence=text)))
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 10.0


@pytest.mark.parametrize("revision,expected_kind", [(2, "updated"), (1, "clarification"), (99, "clarification")])
def test_history_budget_anchor_is_the_actual_previous_recommendation(context, revision, expected_kind):
    service, session = context
    session = service.apply_feedback(session.id, request(session, "预算改成80元"))
    session = service.apply_feedback(session.id, request(session, "预算改成60元"))
    text = "预算改为上一版额度的一半"
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=.5, basis="history", basis_revision=revision, evidence=text))
    result = respond(service, session, text, proposed)
    assert result.kind == expected_kind
    assert result.session.brief.constraints.max_estimated_cost == (40 if expected_kind == "updated" else 60)
    if expected_kind != "updated":
        assert result.session.model_dump() == session.model_dump()


def test_missing_initial_budget_never_uses_current_amount(context):
    service, session = context
    with service.store._connection() as connection:
        connection.execute("DELETE FROM group_formation_recommendation WHERE session_id=?", (session.id,))
    text = "预算改成最初的一半"
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=.5, basis="initial", evidence=text))
    with pytest.raises(FormationFeedbackAmbiguousError) as rejected:
        service._resolve_protocol_arithmetic(session, proposed, text)
    assert rejected.value.reason_code == "relative_budget_basis_unavailable"


def test_source_currency_is_checked_even_when_model_omits_currency(context):
    service, session = context
    text = "预算在当前基础上增加十美元"
    proposed = wire(RelativeCostOffsetChange(kind="offset_cost", field="constraints.maxEstimatedCost", op="offset",
        amount=10, direction="add", basis="current", evidence=text))
    with pytest.raises(FormationFeedbackAmbiguousError) as rejected:
        service._resolve_protocol_arithmetic(session, proposed, text)
    assert rejected.value.reason_code == "relative_budget_currency_mismatch"


def test_relative_offset_rounding_and_bounds(context):
    service, session = context
    text = "预算在当前基础上减少0.005元"
    result = respond(service, session, text, wire(RelativeCostOffsetChange(kind="offset_cost",
        field="constraints.maxEstimatedCost", op="offset", amount=.005, direction="subtract", basis="current", evidence=text)))
    # 99.995 is rounded with the documented HALF_UP rule, not a binary float.
    assert result.session.brief.constraints.max_estimated_cost == 100
    assert result.kind == "clarification"  # Effective no-op does not bump history.
    assert result.interpretation_trace.feedback_decision_reason == "no_business_change"
    assert result.session.revision == session.revision


@pytest.mark.parametrize("obligation,unchanged", [
    ("把检查最终结果是否有遗漏作为必需分工补进来", "原有数据工作不减少"),
    ("将核对交付是否齐全纳为必须的复核职责", "原有数据分析不减少"),
    ("把审核资料有没有遗漏设为必选分工", "现有报告生成不取消"),
    ("需要有人检查预算是否合规", "已经固定的成员不移除"),
    ("验证结果是否可靠是必需职责", "数据整理不删除，费用保持不变"),
])
@pytest.mark.parametrize("entry", ["dialogue", "direct_async"])
def test_embedded_question_obligation_survives_unrelated_negative_keep(context, obligation, unchanged, entry):
    service, session = context
    proposed = wire(ListChange(kind="list", field="requiredCapabilityIds", op="add",
                              values=["quality_review"], evidence=obligation))

    class Interpreter:
        minimum_confidence = .72
        calls = 0

        async def interpret_feedback(self, **kwargs):
            self.calls += 1
            assert not kwargs["dialogue_context"].get("readOnly"), "a local keep is not global read-only authority"
            return proposed, META

    interpreter = Interpreter()
    service.language_interpreter = interpreter
    text = f"{obligation}，{unchanged}。"
    if entry == "dialogue":
        result = asyncio.run(service.respond_to_feedback_async(session.id, request(session, text)))
        assert result.kind == "updated"
        updated = result.session
    else:
        updated = asyncio.run(service.apply_feedback_async(session.id, request(session, text)))
    assert interpreter.calls == 1
    assert "quality_review" in {item.id for item in updated.brief.required_capabilities}
    assert {item.id for item in session.brief.required_capabilities} <= {item.id for item in updated.brief.required_capabilities}
    assert updated.brief.constraints == session.brief.constraints
    assert updated.brief.required_agent_ids == session.brief.required_agent_ids


@pytest.mark.parametrize("template", [
    "假设{obligation}，原有数据工作不减少。",
    "不要{obligation}，原有数据工作不减少。",
    "同事说‘{obligation}’，这只是转述，原有数据工作不减少。",
    "{obligation}，原有数据工作不减少，但现在先别执行，等我确认。",
])
@pytest.mark.parametrize("protocol", ["v1", "v2"])
def test_embedded_obligation_never_overrides_real_withdrawal(context, template, protocol):
    service, session = context
    obligation = "把检查最终结果是否有遗漏作为必需分工补进来"
    text = template.format(obligation=obligation)
    proposed = wire(ListChange(kind="list", field="requiredCapabilityIds", op="add",
                              values=["quality_review"], evidence=obligation))
    if protocol == "v1":
        proposed = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.99,
            required_capability_ids=["quality_review"], changed_fields=["requiredCapabilityIds"])
    before_history = service.store.list_formation_recommendations(session.id)
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert service.store.list_formation_recommendations(session.id) == before_history


def test_local_obligation_never_authorizes_mutation_of_preserved_field(context):
    service, session = context
    obligation = "把检查结果是否有遗漏作为必需分工补进来"
    text = f"{obligation}，原有数据工作不减少，预算保持100元不变。"
    proposed = wire(ListChange(kind="list", field="requiredCapabilityIds", op="add",
                              values=["quality_review"], evidence=obligation),
                    ScalarChange(kind="scalar", field="constraints.maxEstimatedCost", op="set", value=20,
                                 evidence="预算保持100元不变"))
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()


def long_history(service, session):
    for amount in range(61, 83):
        session = service.apply_feedback(session.id, request(session, f"预算改成{amount}元"))
    recent = service.store.list_formation_recommendations(session.id)
    assert len(recent) == 20
    assert min(item["recommendation_revision"] for item in recent) > 1
    return session


def test_initial_budget_and_context_do_not_use_oldest_recent_twenty(context):
    service, session = context
    session = long_history(service, session)
    before = session
    dialogue = service.dialogue_context(session)
    assert dialogue["initialRevision"] == 1
    assert dialogue["previousRevision"] == session.recommendation_revision - 1
    assert [item["revision"] for item in dialogue["versions"] if item["isInitial"]] == [1]
    assert len(dialogue["versions"]) <= 4
    text = "预算调整为最初的四分之三"
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=.75, basis="initial", evidence=text))
    payload = {**request(session, text), "sourceMessageId": "long-initial-budget"}
    first = asyncio.run(service.respond_to_feedback_async(session.id, payload, _analysis_result=(proposed, META)))
    repeated = asyncio.run(service.respond_to_feedback_async(session.id, payload, _analysis_result=(proposed, META)))
    assert first.kind == repeated.kind == "updated"
    assert first.session.brief.constraints.max_estimated_cost == 75
    assert repeated.session.model_dump() == first.session.model_dump()
    assert first.session.recommendation_revision == before.recommendation_revision + 1


def test_legacy_sync_initial_half_uses_first_version_after_twenty_changes(context):
    service, session = context
    session = long_history(service, session)
    updated = service.apply_feedback(session.id, request(session, "预算降到最初的一半"))
    assert updated.brief.constraints.max_estimated_cost == 50


def test_exact_old_history_budget_outside_recent_window_is_resolved(context):
    service, session = context
    session = long_history(service, session)
    text = "预算改为第2版的一半"
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=.5, basis="history", basis_revision=2, evidence=text))
    result = respond(service, session, text, proposed)
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 30.5


@pytest.mark.parametrize("text,factor", [("预算降到最初的一半", .5), ("预算调整为最初的四分之三", .75)])
def test_deleted_first_version_never_becomes_oldest_remaining_budget(context, text, factor):
    service, session = context
    session = long_history(service, session)
    with service.store._connection() as connection:
        connection.execute("DELETE FROM group_formation_recommendation WHERE session_id=? AND recommendation_revision=1",
                           (session.id,))
    history = service.store.list_formation_recommendations(session.id, limit=100)
    dialogue = service.dialogue_context(session)
    assert dialogue["initialRevision"] is None
    assert not any(item["isInitial"] for item in dialogue["versions"])
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=factor, basis="initial", evidence=text))
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.interpretation_trace.feedback_decision_reason == "relative_budget_basis_unavailable"
    assert result.session.model_dump() == session.model_dump()
    assert service.store.list_formation_recommendations(session.id, limit=100) == history
    if factor == .5:
        with pytest.raises(FormationFeedbackAmbiguousError) as rejected:
            service.apply_feedback(session.id, request(session, text))
        assert rejected.value.reason_code == "relative_budget_basis_unavailable"


def test_deleted_previous_version_never_falls_back_to_older_record(context):
    service, session = context
    session = long_history(service, session)
    previous = session.recommendation_revision - 1
    with service.store._connection() as connection:
        connection.execute("DELETE FROM group_formation_recommendation WHERE session_id=? AND recommendation_revision=?",
                           (session.id, previous))
    assert service.dialogue_context(session)["previousRevision"] is None
    text = "预算改成上一版的一半"
    for revision in (previous, previous - 1):
        proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                          factor=.5, basis="history", basis_revision=revision, evidence=text))
        result = respond(service, session, text, proposed)
        assert result.kind == "clarification"
        assert result.session.model_dump() == session.model_dump()


def test_long_history_initial_currency_mismatch_rejects_companion_change_atomically(context):
    service, session = context
    session = long_history(service, session)
    session = service.apply_feedback(session.id, request(session, "预算改成60美元"))
    assert session.brief.constraints.currency == "USD"
    text = "预算调整为最初一半，展示四套方案"
    proposed = wire(RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost", op="scale",
                                      factor=.5, basis="initial", evidence="预算调整为最初一半"),
                    ScalarChange(kind="scalar", field="maxRecommendations", op="set", value=4, evidence="展示四套方案"))
    result = respond(service, session, text, proposed)
    assert result.kind == "clarification"
    assert result.interpretation_trace.feedback_decision_reason == "relative_budget_currency_mismatch"
    assert result.session.model_dump() == session.model_dump()
