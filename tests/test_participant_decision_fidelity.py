"""GF-22: incorrect model decisions may be rejected, never silently repaired.

Synthetic proposals deliberately conflict with source/state. These tests measure
decision fidelity, not language accuracy, and never alter frozen language golds.
"""
from copy import deepcopy
from dataclasses import replace
import time

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from test_participant_operation_iteration import compiler, op
from test_participant_followup_semantics import identity_fixture


def run(bound, text, operations=(), route="related", ask=None):
    context, draft, resolver = bound
    proposal = dict(route=route, draft=1, ops=list(operations), ask=ask)
    original = deepcopy(proposal)
    state = draft.model_dump()
    edit, mode = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert proposal == original
    assert draft.model_dump() == state
    return edit


@pytest.mark.parametrize("text", ["再增加一个Agent", "Agent总共要两个", "Agent上限调整为四个"])
def test_unrelated_never_becomes_an_edit(compiler, text):
    compiler[1].last_related_at = time.time()
    edit = run(compiler, text, route="unrelated")
    assert edit.action == "ignore"
    assert not edit.semantic_operations and edit.target_agents is None and edit.max_agents is None


@pytest.mark.parametrize("text", ["季晨要测试的", "季晨就选季晨-测试那个"])
def test_ambiguous_never_becomes_an_identity_action(compiler, text):
    edit = run(identity_fixture(compiler), text, route="ambiguous", ask="identity")
    assert edit.action == "clarify" and not edit.add_references


def test_replace_cannot_turn_into_add(compiler):
    text = "季晨要测试的"
    edit = run(identity_fixture(compiler), text, [
        op("members", text, target="human", mode="replace", value=["季晨", "季晨-测试"])])
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references


def test_correct_identity_add_remains_add(compiler):
    text = "季晨要测试的"
    edit = run(identity_fixture(compiler), text, [
        op("members", text, target="human", mode="add", value=["季晨-测试"])])
    assert edit.action == "edit" and edit.add_references == ["ji-qa"]
    assert not edit.remove_references


@pytest.mark.parametrize("operation", [
    op("count", "拉两个合适的Agent", target="agent", mode="delta", value=2),
    op("recommend", "推荐两个Agent", mode="first", value=2),
])
def test_wrong_quantity_kind_is_rejected_not_rewritten(compiler, operation):
    edit = run(compiler, operation["evidence"], [operation])
    assert edit.action == "clarify" and edit.target_agents is None


def test_reversed_replacement_is_rejected_not_swapped(compiler):
    text = "把黄挺换成何嘉"
    edit = run(compiler, text, [op("members", text, target="human", mode="replace", value=["何嘉", "黄挺"])])
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references


def test_correct_replacement_keeps_its_order(compiler):
    text = "把黄挺换成何嘉"
    edit = run(compiler, text, [op("members", text, target="human", mode="replace", value=["黄挺", "何嘉"])])
    assert edit.action == "edit" and edit.remove_references == ["huang"] and edit.add_references == ["he"]


@pytest.mark.parametrize("query", ["名单先留着", "我还要核对", "其他不变"])
def test_query_is_not_removed_to_execute_pause(compiler, query):
    edit = run(compiler, query + "，暂停建群", [
        op("query", query, mode="status"), op("control", "暂停建群", mode="pause")])
    assert edit.action == "clarify" and not edit.semantic_operations


@pytest.mark.parametrize("mode", ["pause", "cancel"])
def test_control_not_removed_to_execute_query(compiler, mode):
    edit = run(compiler, "看看名单，先不建", [
        op("query", "看看名单", mode="status"), op("control", "先不建", mode=mode)])
    assert edit.action == "clarify"


def test_field_value_is_never_trimmed_or_completed(compiler):
    compiler[1].pending_questions = [{"field": "purpose", "revision": compiler[1].revision}]
    text = "主要是采购的事"
    proposal = op("set", text, target="purpose", value=text)
    edit = run(compiler, text, [proposal])
    assert edit.action == "clarify" or edit.purpose == text


def test_model_value_is_not_silently_dropped_as_unchanged(compiler):
    edit = run(compiler, "用途保持不变", [op("set", "用途保持不变", target="purpose", value="新的用途")])
    assert edit.action == "clarify"


def test_missing_recommendation_count_is_not_filled(compiler):
    edit = run(compiler, "推荐四套Agent方案", [
        op("recommend", "推荐四套Agent方案", mode="more")])
    assert edit.action == "clarify" and edit.max_recommendations is None


def test_numeric_target_does_not_silently_raise_another_field(compiler):
    compiler[1].max_agents = 3
    edit = run(compiler, "Agent总共四个", [
        op("count", "Agent总共四个", target="agent", mode="exact", value=4)])
    assert edit.action == "clarify" and edit.max_agents is None


def test_rejected_batch_has_no_effective_operations_but_retains_proposal(compiler):
    original = [op("members", "拉上何嘉", target="human", mode="add", value=["何嘉"]),
                op("count", "拉两个合适的Agent", target="agent", mode="delta", value=2)]
    edit = run(compiler, "拉上何嘉，拉两个合适的Agent", original)
    assert edit.action == "clarify" and not edit.semantic_operations and not edit.add_references
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == original
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert edit.semantic_metrics["decisionAudit"]["outcome"] == "rejected"


def test_runtime_fence_rejects_future_semantic_rewriter(compiler, monkeypatch):
    from gmagent.group_formation.participants import ParticipantEdit
    altered = op("count", "再加一个Agent", target="agent", mode="exact", value=1)
    monkeypatch.setattr("gmagent.group_formation.participant_operations._compile_operations",
                        lambda *args: (ParticipantEdit(action="edit", target_agents=1,
                            semantic_operations=[altered]), "llm_ops"))
    edit = run(compiler, "再加一个Agent", [
        op("count", "再加一个Agent", target="agent", mode="delta", value=1)])
    assert edit.action == "clarify" and edit.target_agents is None
    assert edit.semantic_metrics["decisionConflict"]


def test_lower_cap_conflict_does_not_erase_existing_goal(compiler):
    edit = run(compiler, "Agent上限改成两个", [
        op("count", "Agent上限改成两个", target="agent", mode="max", value=2)])
    assert edit.action == "clarify" and edit.max_agents is None
    assert compiler[1].target_agents == 3


def test_valid_exact_quantity_within_cap_still_executes(compiler):
    edit = run(compiler, "Agent总共两个", [
        op("count", "Agent总共两个", target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2 and edit.max_agents is None
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == edit.semantic_operations


def test_plain_pause_is_not_refused_or_changed(compiler):
    edit = run(compiler, "暂停建群", [op("control", "暂停建群", mode="pause")])
    assert edit.action == "pause" and len(edit.semantic_operations) == 1


def test_legacy_feedback_merge_does_not_insert_or_drop_model_operations():
    from gmagent.group_formation.llm_interpreter import merge_feedback_patches
    from gmagent.group_formation.schema import FormationFeedbackPatch, FeedbackOperation
    rule = FormationFeedbackPatch(operations=[
        FeedbackOperation(operation="set_max_agents", path="constraints.maxAgents", value=4, evidence="最多四个")])
    model = FormationFeedbackPatch(operations=[
        FeedbackOperation(operation="cancel_session", evidence="取消")])
    prior = model.model_dump()
    result = merge_feedback_patches(rule, model, original_text="取消")
    assert result.model_dump() == prior == model.model_dump()


def test_legacy_guard_cannot_return_a_rewritten_decision(monkeypatch):
    from gmagent.group_formation.service import GroupFormationService, FormationFeedbackAmbiguousError
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
    from gmagent.group_formation.schema import FormationFeedbackPatch
    service = GroupFormationService(None)
    original = LLMGroupFormationAnalysis(decision="explain_recommendation", confidence=1)
    rewritten = original.model_copy(update={"decision": "active_session_feedback", "max_recommendations": 4})
    monkeypatch.setattr(service, "_check_feedback_analysis", lambda *args: rewritten)
    before = original.model_dump()
    with pytest.raises(FormationFeedbackAmbiguousError):
        service._guard_feedback_analysis(None, original, FormationFeedbackPatch(
            operations=[{"operation": "clear_selection", "evidence": "fixture"}]), "多给几套")
    assert original.model_dump() == before


def test_rejected_followup_cannot_modify_real_sqlite_roster(tmp_path):
    from gmagent.group_formation.participants import ParticipantFormationService
    from gmagent.integration_store import IntegrationStore
    from gmagent.scenarios.module_runtime import ScenarioDispatchContext
    service = ParticipantFormationService(IntegrationStore(tmp_path / "fidelity.sqlite3"))
    context = ScenarioDispatchContext(tenant_id="t", platform="im", origin_group_key="g",
        requester_id="owner", requester_name="梁清", requester_type="human", requester_permissions=(),
        message_id="f1", text="拉黄挺建一个分析群", group_members=(
            {"id": "owner", "displayName": "梁清", "actorType": "human"},
            {"id": "huang", "displayName": "黄挺", "actorType": "human"},
            {"id": "he", "displayName": "何嘉", "actorType": "human"}))
    initial, complete = service.parse(context, None)
    assert complete
    draft = service.apply(context, initial)
    later = replace(context, text="拉上何嘉，拉两个合适的Agent", message_id="f2")
    proposal = dict(route="related", draft=1, ask=None, ops=[
        op("members", "拉上何嘉", target="human", mode="add", value=["何嘉"]),
        op("count", "拉两个合适的Agent", target="agent", mode="delta", value=2)])
    edit, mode = compile_operations(proposal, later, [draft], service.resolver)
    assert edit.action == "clarify"
    service.apply(later, edit, mode, expected_revision=draft.revision)
    saved = service.repository.load(later)
    assert saved.references == draft.references
    assert saved.purpose == draft.purpose and saved.target_agents == draft.target_agents
    assert {p.directory_id for p in saved.participants} == {p.directory_id for p in draft.participants}
    assert not saved.external_group_id


def test_legacy_typed_keep_cannot_hide_an_invalid_sibling():
    import json
    from gmagent.group_formation.protocol import parse_protocol
    proposal = dict(action="update", confidence=1, changes=[
        dict(kind="scalar", field="unrecognized", op="keep", evidence="其他不变"),
        dict(kind="scalar", field="maxRecommendations", op="set", value=3, evidence="给三套方案")])
    original = deepcopy(proposal)
    with pytest.raises(ValueError):
        parse_protocol(json.dumps(proposal), mode="active_session_feedback", source_text="其他不变，给三套方案")
    assert proposal == original


def test_legacy_typed_keep_is_not_reclassified_as_explanation():
    from gmagent.group_formation.protocol import FeedbackAnalysisV2
    from gmagent.group_formation.llm_interpreter import adapt_protocol_analysis
    wire = FeedbackAnalysisV2(action="update", confidence=1, changes=[
        dict(kind="scalar", field="maxRecommendations", op="keep", value=3, evidence="方案套数不变")])
    original = wire.model_dump()
    result = adapt_protocol_analysis(wire)
    assert result.decision == "active_session_feedback"
    assert wire.model_dump() == original and wire.changes[0].value == 3


def test_legacy_relative_currency_is_not_filled_from_source():
    import json
    from gmagent.group_formation.protocol import parse_protocol
    change = dict(kind="offset_cost", field="constraints.maxEstimatedCost", op="offset",
                  basis="current", direction="add", amount=20, evidence="预算增加20元")
    result = parse_protocol(json.dumps(dict(action="update", confidence=1, changes=[change])),
                            mode="active_session_feedback", source_text=change["evidence"])
    assert result.changes[0].currency is None


@pytest.mark.parametrize("field,old,new", [
    ("maxEstimatedCost", 100, 200),
    ("networkAccess", "forbidden", "allowed"),
    ("dataClassification", "confidential", "public"),
    ("maxToolEffect", "none", "read_only"),
    ("maxAgents", 3, 2),
])
def test_legacy_execution_does_not_clip_or_drop_decisions(tmp_path, field, old, new):
    from test_group_formation_stage6_safety import make_service
    from gmagent.group_formation.llm_interpreter import adapt_protocol_analysis, apply_protocol_changes
    from gmagent.group_formation.protocol import InitialAnalysisV2
    service, session = make_service(tmp_path)
    brief = session.brief.model_copy(deep=True)
    values = brief.constraints.model_dump(by_alias=True)
    values[field] = old
    if field == "maxAgents":
        values["minAgents"] = old
    brief.constraints = type(brief.constraints).model_validate(values)
    analysis = adapt_protocol_analysis(InitialAnalysisV2(action="start", confidence=1, changes=[
        dict(kind="scalar", field="groupNameSuggestion", op="set", value="不得部分提交", evidence="改名"),
        dict(kind="scalar", field="constraints." + field, op="set", value=new, evidence="修改条件")]))
    original, proposed = brief.model_dump(), analysis.model_dump()
    with pytest.raises(ValueError):
        apply_protocol_changes(brief, analysis, service.directory.snapshot())
    assert brief.model_dump() == original and analysis.model_dump() == proposed


def test_legacy_execution_does_not_skip_unresolved_arithmetic(tmp_path):
    from test_group_formation_stage6_safety import make_service
    from gmagent.group_formation.llm_interpreter import adapt_protocol_analysis, apply_protocol_changes
    from gmagent.group_formation.protocol import FeedbackAnalysisV2
    service, session = make_service(tmp_path)
    analysis = adapt_protocol_analysis(FeedbackAnalysisV2(action="update", confidence=1, changes=[
        dict(kind="offset_cost", field="constraints.maxEstimatedCost", op="offset",
             basis="current", direction="add", amount=20, evidence="预算增加20元")]))
    with pytest.raises(ValueError, match="unresolved_protocol_arithmetic"):
        apply_protocol_changes(session.brief, analysis, service.directory.snapshot())


@pytest.mark.parametrize("decision", ["active_session_feedback", "clarify_group_formation", "explain_recommendation"])
def test_legacy_empty_proposal_does_not_create_refresh_or_clear_selection(tmp_path, decision):
    from test_group_formation_stage6_safety import make_service
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis, feedback_patch_from_llm
    service, session = make_service(tmp_path)
    with pytest.raises(ValueError, match="no_model_business_change"):
        feedback_patch_from_llm(LLMGroupFormationAnalysis(decision=decision, confidence=1),
            current=session.current_recommendation, recommendation_revision=session.recommendation_revision,
            snapshot=service.directory.snapshot())


@pytest.mark.parametrize("decision", ["clarify_group_formation", "not_group_formation"])
def test_legacy_initial_decision_cannot_be_overruled_by_explicit_entry(tmp_path, decision):
    import asyncio
    from test_group_formation_stage6_safety import make_service
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
    class Interpreter:
        async def interpret_request(self, **kwargs):
            return LLMGroupFormationAnalysis(decision=decision, confidence=1), {}
    service, _ = make_service(tmp_path, Interpreter())
    with pytest.raises(ValueError, match="llm_initial_decision_not_start"):
        asyncio.run(service.recommend_async(dict(purpose="创建一个数据分析群")))


def test_legacy_rule_coverage_does_not_override_model_clarification(tmp_path):
    import asyncio
    from test_group_formation_stage6_safety import make_service, request
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
    from gmagent.group_formation.service import FormationFeedbackAmbiguousError
    service, session = make_service(tmp_path)
    original = session.model_dump()
    with pytest.raises(FormationFeedbackAmbiguousError):
        asyncio.run(service.apply_feedback_async(session.id, request(session, "预算改成30元"),
            _analysis_result=(LLMGroupFormationAnalysis(decision="clarify_group_formation", confidence=1), {})))
    assert service._load_session(session.id).model_dump() == original


@pytest.mark.parametrize("code", ["llm_decision_conflict", "missing_model_numeric_slot"])
def test_decision_rejection_reason_survives_public_sanitization(code):
    from gmagent.group_formation.service import FormationFeedbackAmbiguousError
    from gmagent.group_formation.schema import FormationFeedbackPatch
    patch = FormationFeedbackPatch(operations=[dict(operation="clear_selection", evidence="fixture")])
    assert FormationFeedbackAmbiguousError([], patch, reason_code=code).reason_code == code


def test_authorized_network_tightening_keeps_the_model_value(tmp_path):
    from test_group_formation_stage6_safety import make_service
    from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis, enrich_brief_with_llm
    service, session = make_service(tmp_path)
    brief = session.brief.model_copy(deep=True)
    brief.constraints.network_access = "allowed"
    proposal = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=1,
                                        constraints=dict(networkAccess="forbidden"))
    result = enrich_brief_with_llm(brief, proposal, {}, service.directory.snapshot())
    assert result.constraints.network_access == "forbidden"
    assert brief.constraints.network_access == "allowed"
    assert proposal.constraints.network_access == "forbidden"
