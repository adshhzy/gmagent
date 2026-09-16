"""Offline effects: committed retry identity and truthful in-flight snapshots.

No model, dispatcher or executor is called. Typed decisions and execution
contracts are fixtures; these tests do not establish language-model accuracy.
"""

from copy import deepcopy

import pytest

from gmagent.action_protocol import compile_action_plan
from gmagent.application.action_orchestrator import build_validation_context, build_work_items
from gmagent.application.execution_envelope import execution_envelopes
from gmagent.domain_contracts import ActionProposalSet, ExecutionProposal, ObservedTaskDelta, UnifiedMessageObservation
from gmagent.runtime.agent_task_revision import reconcile_agent_task_revisions
from gmagent.runtime.effect_executor import execute_action_plan
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage, IntentResult


def _reconcile(envelopes, revision=4):
    reconcile_agent_task_revisions(
        envelopes, source_kind="task", source_id="task-1",
        source={"id": "task-1", "revision": revision, "constraints": ["新增英文摘要"]},
        message_id=f"m{revision}", updated_at=f"2026-09-16T10:00:0{revision}Z",
    )


@pytest.mark.parametrize("status", ["running", "dispatched", "dispatching"])
def test_inflight_revision_preserves_execution_contract_and_marks_unapplied_change(status):
    original = {
        "id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "revision": 3, "status": status, "execution_status": "running",
        "execution_id": "real-execution-1", "dispatch_ready": False,
        "constraints": ["仅使用已授权数据"], "updated_at": "2026-09-16T09:00:00Z",
    }
    envelopes = [deepcopy(original)]
    _reconcile(envelopes)
    assert {key: envelopes[0][key] for key in original} == original
    assert envelopes[0]["source_update_sync"] == "not_applied"
    assert envelopes[0]["pending_source_revision"] == 4
    assert envelopes[0]["pending_source_message_id"] == "m4"
    assert "superseded_reason" not in envelopes[0]
    assert "source_revision_changed" not in envelopes[0].values()
    _reconcile(envelopes, revision=5)
    assert envelopes[0]["pending_source_revision"] == 5
    assert {key: envelopes[0][key] for key in original} == original


def test_pending_label_with_real_execution_identity_is_not_silently_refreshed():
    envelopes = [{
        "id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "status": "ready_to_dispatch", "execution_id": "already-claimed-execution",
        "constraints": ["执行器实际收到的旧约束"],
    }]
    _reconcile(envelopes)
    assert envelopes[0]["source_task_revision"] == 3
    assert envelopes[0]["constraints"] == ["执行器实际收到的旧约束"]
    assert envelopes[0]["source_update_sync"] == "not_applied"


@pytest.mark.parametrize("status", ["failed", "completed", "cancelled"])
def test_terminal_attempt_remains_historical_snapshot(status):
    envelopes = [{"id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
                  "status": status, "execution_id": "old-execution"}]
    before = deepcopy(envelopes)
    _reconcile(envelopes)
    assert envelopes == before


def test_query_facts_distinguish_running_revision_from_unapplied_source_revision():
    store = RuntimeStateStore()
    store.agent_tasks = [{
        "id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "revision": 3, "status": "running", "execution_status": "running",
        "execution_id": "execution-1", "execution_progress": 0.62,
    }]
    _reconcile(store.agent_tasks)
    facts = execution_envelopes(store)[0]
    assert facts["status"] == "running" and facts["progress"] == 0.62
    assert facts["revision"] == facts["source_revision"] == 3
    assert facts["pending_source_revision"] == 4
    assert facts["source_update_sync"] == "not_applied"
    assert facts["pending_source_message_id"] == "m4"


def _retry_fixture():
    members = [
        {"id": "owner", "name": "负责人", "actorType": "human", "decisionAuthority": True},
        {"id": "agent", "name": "诊断助手", "actorType": "agent",
         "metadata": {"capabilities": [{"id": "diagnosis"}]}},
    ]
    store = RuntimeStateStore(group_members=members, formation_policy="auto_authorized")
    store.tasks["task-1"] = {
        "id": "task-1", "title": "站点巡检", "status": "failed", "revision": 3,
        "owner": "负责人", "deadline": "周五18:00", "scope": ["海外站点"],
        "constraints": ["只读访问"], "acceptance_criteria": ["输出巡检结果"],
        "evidence_message_ids": ["m0"], "is_runnable": False, "dispatch_ready": False,
        "history": [], "required_capabilities": ["diagnosis"],
    }
    store.agent_tasks.append({
        "id": "failed-attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "revision": 3, "status": "failed", "execution_status": "failed",
        "execution_id": "old-failed-execution", "execution_error": "缺少只读权限",
        "target_agent": "诊断助手", "dispatch_ready": False,
    })
    message = ChatMessage(id="m1", groupId="g1", author="负责人", authorId="owner",
                          text="权限已补，重试。", timestamp="2026-09-16T10:00:00Z")
    store.add_message(message)
    delta = ObservedTaskDelta(
        intent_key="task-1", event_type="unblock", operation="propose_update",
        link_type="task", link_id="task-1", work_relation="same_work",
        formation_signal="task_confirmed", execution_commitment="approver_confirmation",
        commitment_evidence=("explicit_start_request",), field_ops=[],
        evidence_message_ids=["m1", "m0"], confidence=1,
    )
    execution = ExecutionProposal(
        proposal_id="retry-1", action="dispatch_agent", source_delta_indexes=(0,),
        target_agent_refs=("agent",), effect_level="internal_reversible",
        evidence_message_ids=("m1",), reason_code="explicit_retry", confidence=1,
    )
    observation = UnifiedMessageObservation(
        message_id="m1", execution_followup="retry", task_deltas=[delta],
        proposals=ActionProposalSet(execution=(execution,)),
    )
    context = build_validation_context(
        store=store, message=message, batch_work_refs={}, group_members=members,
        formation_policy="auto_authorized", work_items=build_work_items(store),
    )
    plan = compile_action_plan(observation, context)
    assert plan.status == "ACCEPT", plan.model_dump()
    return store, message, observation, plan


def _execute(store, message, observation, plan):
    return execute_action_plan(store, message, observation, IntentResult(), plan,
                               {"provider": "offline", "provider_call_count": 0})


def test_validated_retry_reactivates_source_with_one_new_queue_attempt_and_no_fake_reply():
    store, message, observation, plan = _retry_fixture()
    old_attempt = deepcopy(store.agent_tasks[0])
    original_proposal = observation.proposals.model_dump(mode="json")
    result = _execute(store, message, observation, plan)
    task = store.tasks["task-1"]
    new_attempt = result["agent_tasks"][0]
    assert len(store.tasks) == 1 and len(store.agent_tasks) == 2
    assert task["revision"] == new_attempt["source_task_revision"] == 4
    assert task["status"] == "active" and task["is_runnable"] is True
    assert task["dispatch_ready"] is new_attempt["dispatch_ready"] is True
    assert new_attempt["source_task_id"] == "task-1"
    assert new_attempt["status"] == "ready_to_dispatch"
    assert new_attempt["retry_of_agent_task_ids"] == ["failed-attempt-1"]
    assert task["retry_agent_task_id"] == new_attempt["id"]
    assert task["readiness_basis"] == "validated_retry_execution_contract"
    assert store.agent_tasks[0] == old_attempt
    assert "execution_id" not in new_attempt and "execution_status" not in new_attempt
    assert result["decision"]["should_speak"] is False
    assert result["decision"]["message_draft"] is None
    assert result["llm_proposal"] == observation.proposals.model_dump(mode="json") == original_proposal
    snapshot = deepcopy(store.snapshot())
    repeated = _execute(store, message, observation, plan)
    assert repeated["duplicate"] is True and store.snapshot() == snapshot


def test_rejected_retry_does_not_reactivate_or_enqueue():
    store, message, observation, plan = _retry_fixture()
    task, attempts = deepcopy(store.tasks), deepcopy(store.agent_tasks)
    rejected = plan.model_copy(update={"status": "REJECT", "state_actions": (), "execution_actions": ()})
    result = _execute(store, message, observation, rejected)
    assert store.tasks == task and store.agent_tasks == attempts
    assert result["agent_tasks"] == []


def test_retry_without_failed_attempt_rolls_back_whole_effect_transaction():
    store, message, observation, plan = _retry_fixture()
    store.agent_tasks.clear()  # Simulate lost state after validation, not a valid model decision.
    before = deepcopy(store.snapshot())
    with pytest.raises(RuntimeError, match="validated_retry_requires_failed_source_attempt"):
        _execute(store, message, observation, plan)
    assert store.snapshot() == before


def test_retry_persistence_survives_snapshot_rebuild_with_source_and_attempt_linkage():
    store, message, observation, plan = _retry_fixture()
    _execute(store, message, observation, plan)
    restored = RuntimeStateStore()
    restored.restore(store.snapshot())
    assert restored.tasks == store.tasks and restored.agent_tasks == store.agent_tasks
    facts = execution_envelopes(restored)
    assert {item["status"] for item in facts} == {"failed", "ready_to_dispatch"}
    assert all(item["source_work_refs"] == ["task:task-1"] for item in facts)


@pytest.mark.parametrize("status", ["running", "dispatched"])
def test_core_outbox_does_not_turn_unapplied_metadata_into_dispatch_or_approval(tmp_path, status):
    from gmagent.core_service import GMAgentCoreService

    core = GMAgentCoreService(db_path=tmp_path / "sync-facts.sqlite3")
    before = {"tasks": [{"id": "task-1", "revision": 3}], "agentTasks": [{
        "id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "status": status, "execution_id": "execution-1", "dispatch_ready": False,
    }]}
    after = deepcopy(before)
    after["tasks"][0]["revision"] = 4
    _reconcile(after["agentTasks"])
    outbox = core._task_change_outbox(core.get_runtime(), None, before, after)
    assert [item["event_type"] for item in outbox] == ["gm.task.upserted"]
    assert outbox[0]["payload"]["task"]["revision"] == 4


@pytest.mark.parametrize("change", [
    {"objective": "真实的新业务内容"}, {"revision": 4}, {"source_task_revision": 4},
    {"status": "ready_to_dispatch"}, {"dispatch_ready": True},
    {"future_business_field": "must_not_be_ignored"},
])
def test_sync_metadata_filter_cannot_swallow_any_business_change(tmp_path, change):
    from gmagent.core_service import GMAgentCoreService
    from gmagent.runtime.agent_task_revision import is_unapplied_source_metadata_only_change

    core = GMAgentCoreService(db_path=tmp_path / "no-swallow.sqlite3")
    before = {"tasks": [], "agentTasks": [{
        "id": "attempt-1", "source_task_id": "task-1", "source_task_revision": 3,
        "revision": 3, "status": "running", "execution_id": "execution-1",
        "dispatch_ready": False,
    }]}
    after = deepcopy(before)
    _reconcile(after["agentTasks"])
    after["agentTasks"][0].update(change)
    assert not is_unapplied_source_metadata_only_change(before["agentTasks"][0], after["agentTasks"][0])
    outbox = core._task_change_outbox(core.get_runtime(), None, before, after)
    assert len(outbox) == 1 and outbox[0]["payload"]["agentTask"] == after["agentTasks"][0]


def test_committed_retry_uses_existing_task_and_dispatch_outbox_contract(tmp_path):
    from gmagent.core_service import GMAgentCoreService

    core = GMAgentCoreService(db_path=tmp_path / "retry-outbox.sqlite3")
    store, message, observation, plan = _retry_fixture()
    before = deepcopy(store.snapshot())
    result = _execute(store, message, observation, plan)
    after = store.snapshot()
    outbox = core._task_change_outbox(core.get_runtime(), None, before, after)
    assert [item["event_type"] for item in outbox] == [
        "gm.task.upserted", "gm.agent-task.dispatch-requested",
    ]
    assert outbox[0]["payload"]["task"]["status"] == "active"
    assert outbox[1]["payload"]["agentTask"]["id"] == result["agent_tasks"][0]["id"]
    assert outbox[1]["payload"]["requiresHumanConfirmation"] is False
