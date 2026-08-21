from __future__ import annotations

from gmagent.state_merger import TaskStateStore


def test_conflicted_candidate_cannot_remain_suggestible_or_dispatchable() -> None:
    store = TaskStateStore()
    store.candidates = [{
        "id": "candidate-1",
        "status": "pending",
        "work_intent_id": "work-1",
        "has_unresolved_conflicts": True,
        "is_runnable": True,
        "suggestion_ready": True,
        "dispatch_ready": True,
        "missing_fields": [],
    }]

    result = store.enforce_execution_safety_invariants(reason="test")

    candidate = store.candidates[0]
    assert candidate["is_runnable"] is False
    assert candidate["suggestion_ready"] is False
    assert candidate["dispatch_ready"] is False
    assert "unresolved_conflicts" in candidate["missing_fields"]
    assert result["changed_record_ids"] == ["candidate:candidate-1"]


def test_conflicted_task_blocks_its_pre_dispatch_agent_task() -> None:
    store = TaskStateStore()
    store.tasks = {
        "task-1": {
            "id": "task-1",
            "work_intent_id": "work-1",
            "has_unresolved_conflicts": True,
            "is_runnable": True,
            "suggestion_ready": True,
            "dispatch_ready": True,
        },
    }
    store.agent_tasks = [{
        "id": "agent-task-1",
        "status": "ready_to_plan",
        "source_task_id": "task-1",
        "work_intent_id": "work-1",
        "planning_ready": True,
        "suggestion_ready": True,
        "dispatch_ready": True,
    }]

    store.enforce_execution_safety_invariants(reason="test")

    task = store.tasks["task-1"]
    agent_task = store.agent_tasks[0]
    assert task["is_runnable"] is False
    assert agent_task["status"] == "planning_blocked"
    assert agent_task["blocked_by_conflict"] is True
    assert agent_task["blocking_reason"] == "source_has_unresolved_conflicts"
    assert agent_task["planning_ready"] is False
    assert agent_task["dispatch_ready"] is False


def test_conflict_resolution_restores_saved_pre_dispatch_status() -> None:
    store = TaskStateStore()
    store.tasks = {
        "task-1": {
            "id": "task-1",
            "work_intent_id": "work-1",
            "has_unresolved_conflicts": True,
        },
    }
    store.agent_tasks = [{
        "id": "agent-task-1",
        "status": "ready_to_plan",
        "source_task_id": "task-1",
        "work_intent_id": "work-1",
    }]
    store.enforce_execution_safety_invariants(reason="conflict")
    store.tasks["task-1"]["has_unresolved_conflicts"] = False

    result = store.enforce_execution_safety_invariants(reason="resolved")

    agent_task = store.agent_tasks[0]
    assert agent_task["status"] == "ready_to_plan"
    assert agent_task["blocked_by_conflict"] is False
    assert "blocking_reason" not in agent_task
    assert result["changed_record_ids"] == ["agent_task:agent-task-1"]
