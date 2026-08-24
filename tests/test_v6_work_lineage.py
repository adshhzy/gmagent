from __future__ import annotations

from types import SimpleNamespace

import pytest

from gmagent.domain_contracts.work_lineage import (
    canonical_work_ref,
    inherit_work_lineage,
)
from gmagent.legacy.intent_v64.action_idempotency import validate_action_idempotency
from gmagent.runtime.agent_task_revision import reconcile_agent_task_revisions
from gmagent.runtime.decision_projection import _plan_source_delta_indexes
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.runtime.work_ref_projection import agent_task_work_refs
from gmagent.legacy.intent_v64.execution_idempotency import (
    validate_execution_idempotency,
)


def test_candidate_promotion_preserves_canonical_work_lineage() -> None:
    candidate = {
        "id": "candidate-a",
        "work_intent_id": "work-intent-a",
        "canonical_work_id": "work-intent-a",
    }
    task = {"id": "task-a", "canonical_work_id": "work-intent-task-a"}

    inherit_work_lineage(task, candidate)

    assert task["canonical_work_id"] == "work-intent-a"
    assert canonical_work_ref(
        [{"type": "task", **task}],
        link_type="task",
        link_id="task-a",
    ) == "work:work-intent-a"


def test_duplicate_intervention_survives_candidate_to_task_promotion() -> None:
    interaction = SimpleNamespace(
        action="notify_coordination",
        source_delta_indexes=(0,),
    )
    decision = SimpleNamespace(
        proposals=SimpleNamespace(interaction=interaction),
        participation=SimpleNamespace(basis="cross_role_blocker"),
    )
    delta = SimpleNamespace(
        link_type="task",
        link_id="task-a",
        intent_key="incident-a",
    )
    observation = SimpleNamespace(task_deltas=[delta])
    recent = [{
        "external_action": "group_message",
        "interaction_action": "notify_coordination",
        "participation_basis": "cross_role_blocker",
        "source_work_refs": ["work:work-intent-a"],
    }]
    work_items = [{
        "type": "task",
        "id": "task-a",
        "canonical_work_id": "work-intent-a",
    }]

    with pytest.raises(ValueError, match="duplicate group intervention"):
        validate_action_idempotency(
            decision, observation, recent, work_items,
        )


def test_quiet_execution_decision_keeps_source_work_lineage() -> None:
    plan = SimpleNamespace(
        interaction=None,
        state_actions=(SimpleNamespace(source_delta_indexes=(0,)),),
        execution_actions=(SimpleNamespace(source_delta_indexes=(0,)),),
    )

    assert _plan_source_delta_indexes(plan) == (0,)


def test_new_intent_dispatch_projects_promoted_task_lineage() -> None:
    store = RuntimeStateStore()
    store.tasks["task-a"] = {
        "id": "task-a", "canonical_work_id": "work-a",
    }

    assert agent_task_work_refs(store, [{"source_task_id": "task-a"}]) == [
        "work:work-a",
    ]


def test_repeated_dispatch_is_rejected_on_stable_work_lineage() -> None:
    execution = SimpleNamespace(
        action="dispatch_agent", source_delta_indexes=(0,),
    )
    decision = SimpleNamespace(
        proposals=SimpleNamespace(execution=(execution,)),
    )
    observation = SimpleNamespace(task_deltas=[SimpleNamespace(
        link_type="task", link_id="task-a", intent_key="work-a",
    )])
    work_items = [{
        "type": "task", "id": "task-a", "canonical_work_id": "work-a",
    }]

    with pytest.raises(ValueError, match="duplicate Agent execution"):
        validate_execution_idempotency(
            decision,
            observation,
            [{
                "external_action": "dispatch_agent",
                "source_work_refs": ["work:work-a"],
            }],
            work_items,
        )


def test_pending_agent_envelope_refreshes_instead_of_disappearing() -> None:
    agent_tasks = [{
        "id": "agent-task-a",
        "status": "ready_to_dispatch",
        "dispatch_ready": True,
        "source_task_id": "task-a",
        "source_task_revision": 2,
        "deadline": None,
    }]
    source = {
        "id": "task-a",
        "revision": 3,
        "title": "洞察报告",
        "deadline": "周五 15:00",
        "scope": [],
        "inputs": [],
        "execution_steps": [],
        "acceptance_criteria": ["事实附来源"],
        "constraints": [],
        "dependencies": [],
        "risks": [],
        "required_capabilities": ["research"],
    }

    reconcile_agent_task_revisions(
        agent_tasks,
        source_kind="task",
        source_id="task-a",
        source=source,
        message_id="m3",
        updated_at="2026-08-21T02:00:00Z",
    )

    assert agent_tasks[0]["status"] == "ready_to_dispatch"
    assert agent_tasks[0]["dispatch_ready"] is True
    assert agent_tasks[0]["source_task_revision"] == 3
    assert agent_tasks[0]["deadline"] == "周五 15:00"


def test_dependency_waiting_envelope_becomes_dispatchable_after_unblock() -> None:
    agent_tasks = [{
        "id": "agent-task-a",
        "status": "waiting_dependency",
        "dispatch_ready": False,
        "waiting_for_dependency": True,
        "source_task_id": "task-a",
        "source_task_revision": 2,
    }]
    source = {
        "id": "task-a",
        "revision": 3,
        "status": "active",
        "title": "增长周报",
        "dependencies": [],
    }

    reconcile_agent_task_revisions(
        agent_tasks,
        source_kind="task",
        source_id="task-a",
        source=source,
        message_id="m3",
        updated_at="2026-08-21T02:00:00Z",
    )

    assert agent_tasks[0]["status"] == "ready_to_dispatch"
    assert agent_tasks[0]["dispatch_ready"] is True
    assert agent_tasks[0]["waiting_for_dependency"] is False
