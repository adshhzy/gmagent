"""Independent end-to-end guard checks; no provider or external IM calls."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.evaluation_metrics import EvaluationInterpreterRecorder
from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis, adapt_protocol_analysis
from gmagent.group_formation.protocol import FeedbackAnalysisV2, ListChange, ScalarChange
from gmagent.group_formation.schema import GroupFormationSessionCreateRequest
from gmagent.group_formation.service import FormationAuthorizationError, GroupFormationService
from gmagent.integration_store import FormationRevisionConflictError, IntegrationStore


ROOT = Path(__file__).resolve().parent.parent
META = {"provider": "mock", "usedMock": True, "llm_called": False, "protocol_version": "v2"}


@pytest.fixture
def context(tmp_path):
    store = IntegrationStore(tmp_path / "stage6-integration.db")
    svc = GroupFormationService(JsonAgentDirectory(ROOT / "agent_directory/agents.json"), store)
    session = svc.create_session(GroupFormationSessionCreateRequest(
        purpose="组建 Agent 团队分析退款原因并写报告", requester_id="alice",
        constraint_overrides={"maxAgents": 3, "maxEstimatedCost": 100, "networkAccess": "forbidden"},
    ))
    yield svc, store, session
    store.close()


def analysis(changes):
    # Deliberately bypass parse_protocol's text authorization. The public
    # service must independently reject a malicious interpreter's valid types.
    return adapt_protocol_analysis(FeedbackAnalysisV2.model_validate({
        "action": "update", "confidence": .99, "changes": changes,
        "selectionNumber": None, "response": None,
    }))


def scalar(field, value, evidence):
    return {"kind": "scalar", "field": field, "op": "set", "value": value, "evidence": evidence}


def listing(field, values, evidence):
    return {"kind": "list", "field": field, "op": "add", "values": values, "evidence": evidence}


def respond(svc, session, text, changes, *, message_id=None, actor="alice", revision=None):
    return asyncio.run(svc.respond_to_feedback_async(session.id, {
        "expectedRevision": session.revision if revision is None else revision,
        "actorId": actor, "text": text, "sourceMessageId": message_id,
    }, _analysis_result=(analysis(changes), META)))


@pytest.mark.parametrize("text,untrusted", [
    (
        "预算改为20元，其他约束保持不变",
        scalar("constraints.networkAccess", "allowed", "其他约束保持不变"),
    ),
    (
        "预算改为20元，同时保留 DataAgent",
        listing("requiredAgentIds", ["agent-writer"], "保留 DataAgent"),
    ),
    (
        "预算改为20元，同时增加独立复核能力",
        listing("requiredCapabilityIds", ["unregistered-capability"], "增加独立复核能力"),
    ),
    (
        "预算改为20元，同时保留 NoSuchAgent",
        listing("requiredAgentIds", ["unregistered-agent"], "保留 NoSuchAgent"),
    ),
])
def test_untrusted_business_delta_rejects_whole_update_without_partial_budget(context, text, untrusted):
    svc, store, session = context
    before = session.model_dump()
    history = store.list_formation_recommendations(session.id)
    result = respond(svc, session, text, [scalar("constraints.maxEstimatedCost", 20, "预算改为20元"), untrusted])
    assert result.kind == "clarification"
    assert result.session.model_dump() == before
    assert svc.get_session(session.id).model_dump() == before
    assert store.list_formation_recommendations(session.id) == history


def test_v2_mutation_preserves_public_idempotency_revision_and_actor_boundaries(context):
    svc, store, session = context
    text = "预算调整为40元，其他条件照旧"
    changes = [scalar("constraints.maxEstimatedCost", 40, "预算调整为40元")]
    first = respond(svc, session, text, changes, message_id="stage6-budget")
    assert first.kind == "updated"
    assert first.session.brief.constraints.max_estimated_cost == 40
    assert first.session.brief.constraints.network_access == "forbidden"
    assert first.session.brief.constraints.max_agents == 3
    repeated = respond(svc, session, text, changes, message_id="stage6-budget")
    assert repeated.session.model_dump() == first.session.model_dump()
    assert len(store.list_formation_recommendations(session.id)) == 2
    with pytest.raises(FormationAuthorizationError):
        respond(svc, session, text, changes, message_id="stage6-budget", actor="mallory")
    with pytest.raises(FormationRevisionConflictError):
        respond(svc, session, text, changes, message_id="different-event")
    assert svc.get_session(session.id).model_dump() == first.session.model_dump()


@pytest.mark.parametrize("protocol", ["v1", "v2"])
def test_out_of_range_choice_keeps_selected_state_and_history(context, monkeypatch, protocol):
    svc, store, session = context
    monkeypatch.setenv("GM_GROUP_FORMATION_LLM_PROTOCOL", protocol)
    selected = asyncio.run(svc.respond_to_feedback_async(session.id, {
        "actorId": "alice", "expectedRevision": session.revision, "text": "选第一个方案",
    })).session
    assert selected.selected_recommendation_id
    history = store.list_formation_recommendations(session.id)
    result = asyncio.run(svc.respond_to_feedback_async(selected.id, {
        "actorId": "alice", "expectedRevision": selected.revision, "text": "选第九个",
    }, _analysis_result=(analysis([scalar("maxRecommendations", 5, "选第九个")]), META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == selected.model_dump()
    assert svc.get_session(session.id).model_dump() == selected.model_dump()
    assert store.list_formation_recommendations(session.id) == history


@pytest.mark.parametrize("text,evidence", [
    ("同事说‘预算改为20元’，这只是转述，我没要求调整。", "预算改为20元"),
    ("假如预算改为20元，你先分析影响，别动当前方案。", "预算改为20元"),
    ("请把预算改为20元，不过现在先别执行，等我确认。", "预算改为20元"),
    ("我不是要把预算改为20元，当前额度保持100元。", "预算改为20元"),
])
def test_quoted_deferred_or_disclaimed_updates_are_not_authority(context, text, evidence):
    svc, store, session = context
    before = session.model_dump()
    history = store.list_formation_recommendations(session.id)
    result = respond(svc, session, text, [scalar("constraints.maxEstimatedCost", 20, evidence)])
    assert result.kind in {"clarification", "explanation"}
    assert result.session.model_dump() == before
    assert svc.get_session(session.id).model_dump() == before
    assert store.list_formation_recommendations(session.id) == history


def test_negation_of_another_field_does_not_block_explicit_budget_update(context):
    svc, _, session = context
    text = "别减少人数，预算改为20元"
    result = respond(svc, session, text, [scalar("constraints.maxEstimatedCost", 20, "预算改为20元")])
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 20
    assert result.session.brief.constraints.max_agents == session.brief.constraints.max_agents
    assert result.session.brief.constraints.min_agents == session.brief.constraints.min_agents
    assert result.session.brief.constraints.network_access == "forbidden"


def test_bare_negation_cannot_authorize_removing_retained_capability(context):
    svc, _, session = context
    text = "数据分析不取消，预算改为20元"
    remove = {"kind": "list", "field": "requiredCapabilityIds", "op": "remove",
              "values": ["data_analysis"], "evidence": "数据分析不取消"}
    result = respond(svc, session, text, [scalar("constraints.maxEstimatedCost", 20, "预算改为20元"), remove])
    assert result.kind == "clarification"
    assert svc.get_session(session.id).model_dump() == session.model_dump()


def test_bare_negation_cannot_authorize_relative_budget_arithmetic(context):
    svc, _, session = context
    text = "预算不减半，仍按原先额度来"
    relative = {"kind": "relative_cost", "field": "constraints.maxEstimatedCost", "op": "scale",
                "factor": .5, "basis": "current", "evidence": "预算不减半"}
    result = respond(svc, session, text, [relative])
    assert result.kind in {"clarification", "explanation"}
    assert svc.get_session(session.id).model_dump() == session.model_dump()


def test_offline_recorder_keeps_browsing_decision_without_claiming_live_call():
    parsed = adapt_protocol_analysis(FeedbackAnalysisV2(action="next_batch", confidence=.99))

    class Interpreter:
        async def interpret_feedback(self, **kwargs):
            return parsed, META

    recorder = EvaluationInterpreterRecorder(Interpreter())
    returned, _ = asyncio.run(recorder.interpret_feedback(text="更多组合"))
    assert returned is parsed
    assert recorder.calls[0]["nextBatch"] is True
    assert recorder.calls[0]["maxRecommendations"] is None
    assert recorder.calls[0]["lifecycleAction"] == "none"
    assert recorder.calls[0]["realLLMCalled"] is False


@pytest.mark.parametrize("reverse", [False, True])
def test_internal_interpreter_cannot_apply_conflicting_membership_in_either_order(context, reverse):
    svc, store, session = context
    text = "预算改为20元，固定 DataAgent，同时排除 DataAgent"
    changes = [
        ListChange(**listing("requiredAgentIds", ["agent-data"], "固定 DataAgent")),
        ListChange(**listing("excludedAgentIds", ["agent-data"], "排除 DataAgent")),
    ]
    if reverse:
        changes.reverse()
    injected = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.99)
    injected._protocol_version = "v2"
    injected._protocol_is_feedback = True
    injected._protocol_changes = [ScalarChange(**scalar("constraints.maxEstimatedCost", 20, "预算改为20元")), *changes]
    history = store.list_formation_recommendations(session.id)
    result = asyncio.run(svc.respond_to_feedback_async(session.id, {
        "actorId": "alice", "expectedRevision": session.revision, "text": text,
    }, _analysis_result=(injected, META)))
    assert result.kind == "clarification"
    assert result.session.model_dump() == session.model_dump()
    assert svc.get_session(session.id).model_dump() == session.model_dump()
    assert store.list_formation_recommendations(session.id) == history
