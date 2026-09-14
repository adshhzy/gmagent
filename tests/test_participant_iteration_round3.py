import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from gmagent.group_formation.preparation_errors import FormationPreparationError, preparation_failure
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.openai_compatible_chat import OpenAICompatibleAPIError
from tests.test_group_formation_llm import FakeFormationInterpreter, FailingFormationInterpreter, _analysis
from tests.test_group_formation_dialogue_deadline import service, create
from tests.test_participant_identity_question_protocol import action_for, proposal, pending
from tests.test_participant_followup_semantics import EXTRA
from tests.test_group_formation_participants import setup


@pytest.mark.parametrize("error,code,retryable", [
    (TimeoutError("private-text"), "semantic_timeout", True),
    (OpenAICompatibleAPIError("private-provider", 401, "private-secret"), "semantic_provider_error", False),
    (OpenAICompatibleAPIError("private-provider", 429, "private-secret"), "semantic_provider_error", True),
    (OpenAICompatibleAPIError("private-provider", 503, "private-secret"), "semantic_provider_error", True),
    (ValueError("private-model-output"), "invalid_model_proposal", False),
    (ValueError("unknown_model_reference"), "unknown_model_reference", False),
])
def test_preparation_error_is_safe_and_explicit(error, code, retryable):
    result = preparation_failure(error)
    assert result.reason_code == code and result.retryable is retryable
    assert result.public_detail()["stateChanged"] is False
    assert "private" not in json.dumps(result.public_detail())
    assert preparation_failure(result) is result


def test_initial_timeout_never_invokes_recommender_or_changes_prior_session(tmp_path, monkeypatch):
    initial = _analysis(goal="分析退款", required=["data_analysis"], assessments=[], team=["agent-data"])
    svc = service(tmp_path)
    original = create(svc)
    svc.language_interpreter = FailingFormationInterpreter(initial)
    monkeypatch.setattr(svc, "recommend_brief", lambda *a, **k: pytest.fail("no substitute recommendation"))
    with pytest.raises(FormationPreparationError) as error:
        asyncio.run(svc.recommend_async({"purpose": "建群分析退款"}))
    assert error.value.reason_code == "semantic_timeout"
    assert svc.get_session(original.id).model_dump() == original.model_dump()


def test_invalid_initial_model_decision_stays_rejected(tmp_path, monkeypatch):
    initial = _analysis(goal="分析退款", required=["data_analysis"], assessments=[], team=["agent-data"])
    initial.decision = "not_group_formation"
    svc = service(tmp_path, FakeFormationInterpreter(initial))
    monkeypatch.setattr(svc, "recommend_brief", lambda *a, **k: pytest.fail("no invented start"))
    with pytest.raises(FormationPreparationError, match="llm_initial_decision_not_start"):
        asyncio.run(svc.recommend_async({"purpose": "建群分析退款"}))
    assert initial.decision == "not_group_formation"


def test_schema_rejects_standalone_defer_not_rewrites_it_to_pause():
    action = {"kind": "control", "mode": "defer", "evidence": "暂时别建群"}
    with pytest.raises(ValueError, match="defer_requires_parallel_action"):
        proposal([action])
    assert action["mode"] == "defer"
    pause = proposal([{**action, "mode": "pause"}])
    assert pause.ops[0].mode == "pause"
    selected = proposal([{"kind": "select", "index": 2, "create": False, "evidence": "选第二套"}, action])
    assert selected.ops[-1].mode == "defer"


def test_multiple_identity_questions_preserve_unanswered_requirement(setup):
    svc, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA,
        {"id": "ye-sales", "displayName": "叶衡-销售", "actorType": "human"},
        {"id": "ye-qa", "displayName": "叶衡-测试", "actorType": "human"}))
    prior = pending(svc, context)
    prior = svc.apply(replace(context, text="也拉上叶衡", message_id="second-pending"),
        ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "identity"}), draft_id=prior.id)
    current = replace(context, text="测试那个", message_id="two-questions")
    # Explicit question IDs never confer permission to choose between questions.
    # Select the Ji question from the current projected list for this negative pair.
    from gmagent.group_formation.participant_operations import build_operation_context
    payload = build_operation_context(current, [prior], svc.resolver)
    q = next(q for q in payload["drafts"][0]["identityQuestions"] if q["reference"] == "季晨")
    action = {"kind": "answer_identity", "question": q["id"],
              "candidate": next(c["ref"] for c in q["choices"] if c["name"] == "季晨-测试"),
              "evidence": current.text}
    rejected, _ = compile_operations(proposal([action]), current, [prior], svc.resolver)
    assert rejected.action == "clarify" and not rejected.add_references
    current = replace(current, text="季晨要测试的", message_id="explicit-question")
    action["evidence"] = current.text
    # Per-turn refs can reorder; rebuild the candidate in this actual new request.
    payload = build_operation_context(current, [prior], svc.resolver)
    q = next(q for q in payload["drafts"][0]["identityQuestions"] if q["reference"] == "季晨")
    action["candidate"] = next(c["ref"] for c in q["choices"] if c["name"] == "季晨-测试")
    edit, mode = compile_operations(proposal([action]), current, [prior], svc.resolver)
    assert edit.action == "edit"
    saved = svc.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert "ji-qa" in {p.directory_id for p in saved.participants}
    assert any("叶衡" in item.get("references", []) for item in saved.pending_requirements)
    assert not groups


def test_first_output_schema_success_is_not_execution_or_language_success():
    from scripts.evaluate_participant_conversations import summarize_execution_validation
    def row(attempts, called=True):
        return {"llmCalled": called, "actual": {"semanticMetrics": {"semanticAttempts": attempts}}}
    def attempt(outcome):
        return {"rawSchemaValid": True, "decisionAudit": {"outcome": outcome}}
    result = summarize_execution_validation([
        row([attempt("rejected"), attempt("validated")]),
        row([{"rawSchemaValid": False}, attempt("validated")]),
        row([attempt("unrelated")]), row([]), row([], called=False)])
    assert result == {"measuredTurns": 3, "unknownCalledTurns": 1, "firstPassValidatedTurns": 1,
        "firstPassRejectedTurns": 2, "finalValidatedTurns": 3, "rereadRecoveredToValidatedTurns": 2}
