from gmagent.native_effect_executor import (
    _reconcile_current_agent_task_source_revisions,
)
from gmagent.state_merger import TaskStateStore


def test_reconciles_only_agent_task_created_by_current_effect() -> None:
    store = TaskStateStore()
    store.candidates = [
        {"id": "candidate-1", "revision": 6},
    ]
    store.agent_tasks = [
        {
            "id": "agent-task-current",
            "source_track_id": "candidate-1",
            "source_track_revision": 7,
            "created_from_message_id": "message-current",
        },
        {
            "id": "agent-task-old",
            "source_track_id": "candidate-1",
            "source_track_revision": 5,
            "created_from_message_id": "message-old",
        },
    ]

    reconciliations = _reconcile_current_agent_task_source_revisions(
        store,
        message_id="message-current",
    )

    assert store.agent_tasks[0]["source_track_revision"] == 6
    assert store.agent_tasks[1]["source_track_revision"] == 5
    assert reconciliations == [
        {
            "agent_task_id": "agent-task-current",
            "source_track_id": "candidate-1",
            "prior_revision": 7,
            "committed_revision": 6,
            "reason": "same_effect_canonical_projection",
        }
    ]


def test_refresh_message_also_belongs_to_current_atomic_effect() -> None:
    store = TaskStateStore()
    store.candidates = [{"id": "candidate-1", "revision": 3}]
    store.agent_tasks = [
        {
            "id": "agent-task-refreshed",
            "source_track_id": "candidate-1",
            "source_track_revision": 4,
            "created_from_message_id": "message-old",
            "refresh_message_id": "message-current",
        }
    ]

    reconciliations = _reconcile_current_agent_task_source_revisions(
        store,
        message_id="message-current",
    )

    assert store.agent_tasks[0]["source_track_revision"] == 3
    assert len(reconciliations) == 1
