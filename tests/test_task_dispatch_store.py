from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from gmagent.agent_task_revision import agent_task_revision
from gmagent.task_dispatch_store import TaskDispatchStore


def _outbox(
    *,
    item_id: str = "outbox-1",
    event_type: str = "gm.agent-task.planning-requested",
) -> dict:
    return {
        "id": item_id,
        "groupKey": "group-a",
        "eventType": event_type,
        "payload": {
            "group": {"groupKey": "group-a"},
            "agentTask": {
                "id": "agent-task-1",
                "status": "ready_to_plan",
            },
        },
    }


def test_outbox_recording_is_idempotent_and_dispatch_unblocks_saved_plan(
    tmp_path: Path,
) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    first = store.record_outbox(_outbox())
    duplicate = store.record_outbox(_outbox())
    assert duplicate["id"] == first["id"]
    assert duplicate["status"] == "received"

    claimed = store.claim(consumer="worker-a", lease_seconds=30)
    assert claimed and claimed["id"] == first["id"]
    store.update(
        first["id"],
        consumer="worker-a",
        status="awaiting_dispatch",
        plan={"graph": {"id": "graph-1"}},
        graph_sha256="abc",
    )
    store.record_outbox(
        _outbox(
            item_id="outbox-2",
            event_type="gm.agent-task.dispatch-requested",
        )
    )

    ready = store.get(first["id"])
    assert ready and ready["status"] == "ready_to_submit"
    assert ready["plan"]["graph"]["id"] == "graph-1"


def test_goal_execution_command_uses_stable_goal_revision_key(tmp_path: Path) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    item = store.record_outbox({
        "id": "goal-outbox-1",
        "groupKey": "group-a",
        "eventType": "gm.goal-execution.requested",
        "payload": {
            "group": {"groupKey": "group-a"},
            "goalId": "goal-1",
            "command": {
                "id": "command-1",
                "command_type": "invoke_agent",
                "goal_id": "goal-1",
                "based_on_revision": 3,
                "execution_generation": 2,
            },
        },
    })

    assert item["agent_task_id"] == "goal_goal-1_command-1"
    assert item["source_revision"] == "goal-r3-g2"
    assert item["dispatch_key"].endswith(":goal-r3-g2")


def test_multiple_workers_cannot_claim_the_same_dispatch(
    tmp_path: Path,
) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    expected = store.record_outbox(_outbox())["id"]

    def claim(consumer: str) -> dict | None:
        return store.claim(consumer=consumer, lease_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed = list(executor.map(claim, ("worker-a", "worker-b")))
    claimed_ids = [item["id"] for item in claimed if item]
    assert claimed_ids == [expected]


def test_expired_dispatch_lease_is_reclaimed(tmp_path: Path) -> None:
    path = tmp_path / "dispatcher.db"
    store = TaskDispatchStore(sqlite_path=path)
    expected = store.record_outbox(_outbox())["id"]
    assert store.claim(consumer="worker-a", lease_seconds=30)

    expired = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with store._backend._connection() as connection:
        connection.execute(
            "UPDATE task_dispatches SET lease_until=? WHERE id=?",
            (expired, expected),
        )

    reclaimed = store.claim(consumer="worker-b", lease_seconds=30)
    assert reclaimed and reclaimed["id"] == expected
    assert reclaimed["lease_owner"] == "worker-b"


def test_retry_limit_transitions_to_failed(tmp_path: Path) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    item = store.record_outbox(_outbox())
    claimed = store.claim(consumer="worker-a", lease_seconds=30)
    assert claimed
    retried = store.retry(
        item["id"],
        consumer="worker-a",
        error="temporary",
        retry_after_seconds=0,
        max_attempts=2,
    )
    assert retried["status"] == "received"
    claimed = store.claim(consumer="worker-b", lease_seconds=30)
    assert claimed
    failed = store.retry(
        item["id"],
        consumer="worker-b",
        error="still broken",
        retry_after_seconds=0,
        max_attempts=2,
    )
    assert failed["status"] == "failed"
    assert failed["completed_at"]


def test_new_source_revision_creates_a_separate_dispatch(
    tmp_path: Path,
) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    first = _outbox(item_id="revision-1")
    first["payload"]["agentTask"]["source_track_revision"] = 1
    second = _outbox(item_id="revision-2")
    second["payload"]["agentTask"]["source_track_revision"] = 2

    first_dispatch = store.record_outbox(first)
    second_dispatch = store.record_outbox(second)

    assert first_dispatch["id"] != second_dispatch["id"]
    assert first_dispatch["source_revision"].startswith("track-1-c-")
    assert second_dispatch["source_revision"].startswith("track-2-c-")


def test_same_goal_revision_with_changed_planning_input_replans(
    tmp_path: Path,
) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    first = _outbox(item_id="goal-content-1")
    first["payload"]["agentTask"].update({
        "source_goal_revision": 12,
        "title": "支付事故处置",
        "deliverable": "影响分析和止损方案",
        "evidence_message_ids": ["m1"],
    })
    second = _outbox(item_id="goal-content-2")
    second["payload"]["agentTask"].update({
        "source_goal_revision": 12,
        "title": "支付事故处置",
        "deliverable": "影响分析、止损方案和客户口径",
        "evidence_message_ids": ["m1", "m2"],
    })

    first_dispatch = store.record_outbox(first)
    second_dispatch = store.record_outbox(second)

    assert first_dispatch["id"] != second_dispatch["id"]
    assert first_dispatch["source_revision"].startswith("goal-12-c-")
    assert second_dispatch["source_revision"].startswith("goal-12-c-")
    assert first_dispatch["source_revision"] != second_dispatch["source_revision"]


def test_lifecycle_and_plan_output_do_not_change_planning_revision() -> None:
    task = {
        "id": "agent-task-1",
        "source_goal_revision": 12,
        "title": "支付事故处置",
        "scope": ["影响分析"],
        "status": "ready_to_plan",
        "planning_ready": True,
    }
    before = agent_task_revision(task)
    task.update({
        "status": "awaiting_dispatch_authorization",
        "planning_ready": False,
        "dispatch_ready": False,
        "planning": {"status": "planned", "graph_sha256": "abc"},
        "plan_id": "plan-1",
        "graph_sha256": "abc",
        "updated_at": "2026-08-01T11:00:00Z",
    })

    assert agent_task_revision(task) == before


def test_dispatch_source_revision_remains_frozen_in_dispatch_key(
    tmp_path: Path,
) -> None:
    store = TaskDispatchStore(sqlite_path=tmp_path / "dispatcher.db")
    outbox = _outbox(item_id="frozen-revision")
    outbox["payload"]["agentTask"].update({
        "source_goal_revision": 12,
        "title": "支付事故处置",
    })
    created = store.record_outbox(outbox)

    # Simulate a later reader using an evolved payload; the dispatch identity
    # remains the immutable revision encoded at record creation.
    with store._backend._connection() as connection:
        payload = outbox["payload"]
        payload["agentTask"]["title"] = "支付事故处置（扩展客户口径）"
        connection.execute(
            "UPDATE task_dispatches SET payload_json=? WHERE id=?",
            (
                json.dumps(payload, ensure_ascii=False),
                created["id"],
            ),
        )

    reread = store.get(created["id"])
    assert reread is not None
    assert reread["source_revision"] == created["source_revision"]
