"""Offline safety regressions for a model ACK coupled to lifecycle effects.

No LLM, dispatcher or remote executor is called. Fixtures represent proposals,
not evidence that the model would choose them in a real conversation.
"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from gmagent.action_protocol import compile_action_plan
from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.domain_contracts import ActionDecision, ActionProposalSet, InteractionProposal, StateProposal
from gmagent.intent_v65 import action_pipeline
from gmagent.intent_v65.action_revision_v65 import needs_action_revision
from gmagent.lifecycle_contract.atomicity import ATOMIC_REJECTION
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.schema import IntentResult
from gmagent.task_delta_contract import TaskFieldOperation
from test_runtime_execution_consistency import _retry_fixture


def _fixture(monkeypatch, failure=None, *, indexes=(0,)):
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "i12")
    store, message, observation, _ = _retry_fixture()
    members = deepcopy(store.group_members)
    state_action = "resolve_blocker"
    executions = observation.proposals.execution
    if failure == "missing_agent":
        members = members[:1]
    elif failure == "permission":
        members[0]["metadata"] = {"execution_authority": "denied"}
    elif failure == "not_ready":
        store.tasks["task-1"].update(title="", scope=[], acceptance_criteria=[])
        observation = observation.model_copy(update={"execution_followup": "reassign"})
    elif failure == "state_permission":
        members[0]["decisionAuthority"] = False
        store.tasks["task-1"]["owner"] = "另一位负责人"
        delta = observation.task_deltas[0].model_copy(update={
            "event_type": "update",
            "field_ops": [TaskFieldOperation(field="deadline", operation="set", value="明天")],
        })
        observation = observation.model_copy(update={"task_deltas": [delta]})
        state_action, executions = "update_task", ()
    state = StateProposal(
        proposal_id="state-1", action=state_action, source_delta_indexes=(0,),
        evidence_message_ids=("m1",), reason_code="requested_change", confidence=1,
    )
    interaction = InteractionProposal(
        action="direct_answer", purpose="answer_request", timing_basis="explicit_user_question",
        target_scope="group", source_delta_indexes=indexes,
        message_draft="已重新排队，等待执行。", evidence_message_ids=("m1",),
        reason_code="retry_ack", confidence=1,
    )
    decision = ActionDecision(message_id="m1", proposals=ActionProposalSet(
        interaction=interaction, state=(state,), execution=executions,
    ))
    context = build_validation_context(
        store=store, message=message, batch_work_refs={}, group_members=members,
        formation_policy="auto_authorized", work_items=build_work_items(store),
    )
    return store, message, observation, decision, context


def _execute(store, message, observation, decision, plan):
    return execute_action_plan(
        store, message, observation, IntentResult(), plan,
        {"provider": "offline", "provider_call_count": 0}, decision=decision,
    )


def _assert_rejected_no_effects(store, message, observation, decision, plan):
    before_tasks, before_agents = deepcopy(store.tasks), deepcopy(store.agent_tasks)
    original = decision.model_dump(mode="json")
    assert plan.status == "REJECT"
    assert plan.interaction is None and not plan.state_actions and not plan.execution_actions
    assert needs_action_revision(plan)
    assert all(any(issue.code == ATOMIC_REJECTION for issue in verdict.violations)
               for verdict in plan.verdicts)
    result = _execute(store, message, observation, decision, plan)
    assert result["decision"]["should_speak"] is False
    assert result["decision"]["message_draft"] is None
    assert result["agent_tasks"] == [] and result["merge_actions"] == []
    assert store.tasks == before_tasks and store.agent_tasks == before_agents
    assert decision.model_dump(mode="json") == original
    assert result["llm_proposal"] == original["proposals"]
    return result


@pytest.mark.parametrize("failure,expected", [
    ("missing_agent", "TARGET_AGENT_NOT_FOUND"),
    ("permission", "AGENT_EXECUTION_REQUIRES_AUTHORITY"),
    ("not_ready", "EXECUTION_NOT_READY"),
    ("state_permission", "WORK_MUTATION_REQUIRES_AUTHORITY"),
])
def test_failed_ack_dependency_rejects_whole_plan_without_semantic_rewrite(monkeypatch, failure, expected):
    store, message, observation, decision, context = _fixture(monkeypatch, failure)
    plan = compile_action_plan(observation, context, decision=decision)
    assert expected in {issue.code for verdict in plan.verdicts for issue in verdict.violations}
    _assert_rejected_no_effects(store, message, observation, decision, plan)


def test_message_level_ack_cannot_evade_rejected_lifecycle_effect(monkeypatch):
    store, message, observation, decision, context = _fixture(monkeypatch, "missing_agent", indexes=())
    plan = compile_action_plan(observation, context, decision=decision)
    _assert_rejected_no_effects(store, message, observation, decision, plan)


def test_successful_retry_preserves_model_ack_and_creates_one_real_queue_attempt(monkeypatch):
    store, message, observation, decision, context = _fixture(monkeypatch)
    old_attempt = deepcopy(store.agent_tasks[0])
    plan = compile_action_plan(observation, context, decision=decision)
    assert plan.status == "ACCEPT"
    result = _execute(store, message, observation, decision, plan)
    assert result["decision"]["message_draft"] == decision.proposals.interaction.message_draft
    assert result["decision"]["should_speak"] is True
    assert len(result["agent_tasks"]) == 1
    assert result["agent_tasks"][0]["status"] == "ready_to_dispatch"
    assert "execution_id" not in result["agent_tasks"][0]
    assert store.agent_tasks[0] == old_attempt
    assert store.tasks["task-1"]["status"] == "active"


def test_legacy_feature_off_does_not_silently_expand_new_atomicity_contract(monkeypatch):
    store, message, observation, decision, context = _fixture(monkeypatch, "missing_agent")
    monkeypatch.setenv("GM_AGENT_LIFECYCLE_CONTRACT_VERSION", "legacy")
    plan = compile_action_plan(observation, context, decision=decision)
    assert plan.status == "NEEDS_REVISION"
    assert plan.interaction == decision.proposals.interaction
    assert not needs_action_revision(plan)
    assert ATOMIC_REJECTION not in {issue.code for verdict in plan.verdicts for issue in verdict.violations}


def test_revision_network_failure_cannot_resurrect_rejected_ack_or_partial_effects(monkeypatch):
    store, message, observation, decision, context = _fixture(monkeypatch, "missing_agent")
    original = decision.model_dump(mode="json")
    revision_calls = []

    async def fake_deliberation(**kwargs):
        return SimpleNamespace(decision=decision, decision_count=1)

    async def failed_revision(payload, supplied_observation, **kwargs):
        revision_calls.append(payload)
        assert supplied_observation is observation
        assert payload["current_action_decision"] == original
        raise TimeoutError("offline simulated revision transport failure")

    monkeypatch.setattr(action_pipeline, "deliberate_actions", fake_deliberation)
    monkeypatch.setattr(action_pipeline, "revise_action_decision", failed_revision)
    meta = {}
    phase = asyncio.run(action_pipeline.resolve_action_phase(
        message=message, observation=observation, context=context, provider_required=True,
        call_meta=meta, recent_messages=[], recent_interventions=[],
        group_members=list(context.group_members), work_items=list(context.work_items),
        open_obligations=[], formation_policy="auto_authorized", model="offline-never-called",
    ))
    assert len(revision_calls) == 1
    assert "TimeoutError" in meta["action_revision_error"]
    assert phase.revision_applied is False and phase.decision.model_dump(mode="json") == original
    _assert_rejected_no_effects(store, message, observation, phase.decision, phase.plan)
