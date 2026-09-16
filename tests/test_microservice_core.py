from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService, OutOfOrderEventError, group_key_for
from gmagent.engine import GMAgentEngine, _author_has_decision_authority
from gmagent.integration_schema import (
    AgentTaskPlanEvent,
    ContextBundle,
    IMMessageEvent,
    TaskExecutionEvent,
)
from gmagent.message_act_skill import MessageActBatchResult, MessageActItem
from gmagent.schema import IntentResult, MessageAct
from gmagent.state_merger import TaskStateStore


def im_event(event_id: str, group_id: str, message_id: str, text: str = "收到") -> IMMessageEvent:
    return IMMessageEvent.model_validate({
        "eventId": event_id,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": group_id, "name": f"群 {group_id}"},
        "messageId": message_id,
        "sender": {"id": "alice", "displayName": "Alice", "roles": ["member"]},
        "content": {"text": text},
        "timestamp": "2026-07-15T10:00:00Z",
        "forceMock": True,
    })


class MicroserviceCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "gmagent.db"
        self.core = GMAgentCoreService(db_path=self.db_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_goal_command_projected_to_agent_task_has_no_duplicate_outbox(
        self,
    ) -> None:
        runtime = self.core._runtimes[self.core.default_group_key]
        event = im_event(
            "evt-projected-goal",
            "default",
            "m-projected-goal",
        )
        plan = {
            "effective_execution_commands": [{
                "id": "command-projected",
                "command_type": "invoke_agent",
                "goal_id": "goal-projected",
                "status": "requested",
                "effect_authority": "agent_task",
                "projected_agent_task_id": "agent-task-projected",
            }],
            "effective_interaction_commands": [],
        }

        self.assertEqual(
            [],
            self.core._goal_action_outbox(runtime, event, plan),
        )

    def test_im_event_is_idempotent_and_groups_are_isolated(self) -> None:
        first = asyncio.run(self.core.ingest_im_event(im_event("evt-1", "group-a", "m-1")))
        duplicate = asyncio.run(self.core.ingest_im_event(im_event("evt-1", "group-a", "m-1")))
        second_group = asyncio.run(self.core.ingest_im_event(im_event("evt-2", "group-b", "m-2")))

        group_a = first["group"]["groupKey"]
        group_b = second_group["group"]["groupKey"]
        self.assertFalse(first["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        self.assertNotEqual(group_a, group_b)
        self.assertEqual([item["id"] for item in self.core.state(group_a)["messages"]], ["m-1"])
        self.assertEqual([item["id"] for item in self.core.state(group_b)["messages"]], ["m-2"])
        self.assertEqual(
            len(self.core.store.list_outbox(group_key=group_a, channel="memory")),
            1,
        )

    def test_state_and_context_survive_service_recreation(self) -> None:
        response = asyncio.run(self.core.ingest_im_event(im_event("evt-1", "group-a", "m-1")))
        group_key = response["group"]["groupKey"]
        context = ContextBundle.model_validate({
            "contextVersion": "ctx-7",
            "conversationSummary": "发布工作正在收敛",
            "longTermMemories": [{"id": "mem-1", "text": "Alice 有最终决策权"}],
        })
        asyncio.run(self.core.update_context(group_key, context))

        restored = GMAgentCoreService(db_path=self.db_path)
        snapshot = restored.state(group_key)
        self.assertEqual(snapshot["messages"][0]["id"], "m-1")
        self.assertEqual(snapshot["integration"]["contextVersion"], "ctx-7")

    def test_per_group_sequence_rejects_gaps_and_old_events(self) -> None:
        first_event = im_event("evt-10", "group-seq", "m-10")
        first_event.sequence = 10
        asyncio.run(self.core.ingest_im_event(first_event))

        gap_event = im_event("evt-12", "group-seq", "m-12")
        gap_event.sequence = 12
        with self.assertRaises(OutOfOrderEventError) as captured:
            asyncio.run(self.core.ingest_im_event(gap_event))
        self.assertEqual(captured.exception.expected, 11)

        next_event = im_event("evt-11", "group-seq", "m-11")
        next_event.sequence = 11
        asyncio.run(self.core.ingest_im_event(next_event))
        group_key = group_key_for("tenant-a", "test-im", "group-seq")
        self.assertEqual(
            [item["id"] for item in self.core.state(group_key)["messages"]],
            ["m-10", "m-11"],
        )

        asyncio.run(self.core.reset_group(group_key))
        replay_from_start = im_event("evt-reset-1", "group-seq", "m-reset-1")
        replay_from_start.sequence = 1
        asyncio.run(self.core.ingest_im_event(replay_from_start))
        self.assertEqual(self.core.state(group_key)["messages"][0]["id"], "m-reset-1")

    def test_task_execution_receipt_updates_state_and_emits_failure_notice(self) -> None:
        runtime = self.core.ensure_group(
            tenant_id="tenant-a",
            platform="test-im",
            group_id="group-a",
        )
        runtime.engine.store.tasks["task-1"] = {
            "id": "task-1",
            "title": "生成发布报告",
            "status": "active",
            "history": [],
        }
        self.core._persist(runtime)
        event = TaskExecutionEvent.model_validate({
            "eventId": "exec-event-1",
            "groupKey": runtime.group_key,
            "taskId": "task-1",
            "executionId": "exec-1",
            "status": "failed",
            "error": "数据源不可用",
        })

        response = asyncio.run(self.core.apply_task_execution_event(event))
        duplicate = asyncio.run(self.core.apply_task_execution_event(event))
        task = self.core.get_runtime(runtime.group_key).engine.store.tasks["task-1"]
        self.assertEqual(task["execution_status"], "failed")
        self.assertEqual(task["status"], "failed")
        self.assertFalse(response["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        notices = self.core.store.list_outbox(group_key=runtime.group_key, channel="im")
        self.assertEqual(len(notices), 1)
        self.assertIn("数据源不可用", notices[0]["payload"]["content"])

    def test_versioned_api_contract(self) -> None:
        app = FastAPI()
        app.include_router(create_integration_router(self.core))
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/im/events",
                json=im_event("evt-api", "group-api", "m-api").model_dump(by_alias=True),
            )
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            group_key = payload["group"]["groupKey"]
            state_response = client.get(f"/api/v1/groups/{group_key}/state")
            self.assertEqual(state_response.status_code, 200)
            self.assertEqual(state_response.json()["messages"][0]["id"], "m-api")
            outbox = client.get(
                "/api/v1/outbox",
                params={"groupKey": group_key, "channel": "memory"},
            ).json()["items"]
            self.assertEqual(len(outbox), 1)

    def test_ready_agent_task_uses_dispatch_event_type(self) -> None:
        runtime = self.core.get_runtime()
        items = self.core._task_change_outbox(
            runtime,
            None,
            {"tasks": [], "agentTasks": []},
            {
                "tasks": [],
                "agentTasks": [{"id": "agent-1", "status": "ready_to_dispatch"}],
            },
        )
        self.assertEqual(items[0]["event_type"], "gm.agent-task.dispatch-requested")
        self.assertFalse(items[0]["payload"]["requiresHumanConfirmation"])

    def test_planning_ready_agent_task_requests_planning_without_confirmation(self) -> None:
        runtime = self.core.get_runtime()
        items = self.core._task_change_outbox(
            runtime,
            None,
            {"tasks": [], "agentTasks": []},
            {
                "tasks": [],
                "agentTasks": [{
                    "id": "agent-plan-1",
                    "status": "ready_to_plan",
                    "planning_ready": True,
                }],
            },
        )
        self.assertEqual(
            items[0]["event_type"],
            "gm.agent-task.planning-requested",
        )
        self.assertFalse(items[0]["payload"]["requiresHumanConfirmation"])

    def test_plan_event_is_idempotent_and_requests_dispatch(self) -> None:
        runtime = self.core.get_runtime()
        runtime.engine.store.agent_tasks.append({
            "id": "agent-plan-event",
            "execution_kind": "ephemeral", "formal_task_required": False,
            "status": "planning_blocked",
            "planning_ready": True,
            "planning_error": "stale planner validation error",
        })
        self.core._persist(runtime)
        event = AgentTaskPlanEvent.model_validate({
            "eventId": "plan-event-1",
            "groupKey": runtime.group_key,
            "agentTaskId": "agent-plan-event",
            "status": "planned",
            "graphId": "graph-1",
            "graphSha256": "abc123",
            "graphUri": "s3://plans/graph-1.json",
            "dispatchReady": True,
        })

        response = asyncio.run(
            self.core.apply_agent_task_plan_event(event)
        )
        duplicate = asyncio.run(
            self.core.apply_agent_task_plan_event(event)
        )

        self.assertFalse(response["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        task = response["agentTask"]
        self.assertEqual(task["status"], "ready_to_dispatch")
        self.assertEqual(task["graph_sha256"], "abc123")
        self.assertNotIn("planning_error", task)
        task_outbox = self.core.store.list_outbox(
            group_key=runtime.group_key,
            channel="task",
            status="pending",
        )
        self.assertEqual(len(task_outbox), 1)
        self.assertEqual(
            task_outbox[0]["eventType"],
            "gm.agent-task.dispatch-requested",
        )

    def test_plan_can_wait_for_separate_manual_dispatch_confirmation(
        self,
    ) -> None:
        runtime = self.core.get_runtime()
        runtime.engine.store.agent_tasks.append({
            "id": "agent-manual-dispatch",
            "execution_kind": "ephemeral", "formal_task_required": False,
            "status": "ready_to_plan",
            "planning_ready": True,
        })
        self.core._persist(runtime)
        event = AgentTaskPlanEvent.model_validate({
            "eventId": "plan-event-manual",
            "groupKey": runtime.group_key,
            "agentTaskId": "agent-manual-dispatch",
            "status": "planned",
            "graphId": "graph-manual",
            "graphSha256": "manual-sha",
            "dispatchReady": False,
        })
        planned = asyncio.run(
            self.core.apply_agent_task_plan_event(event)
        )
        self.assertEqual(
            planned["agentTask"]["status"],
            "awaiting_dispatch_authorization",
        )

        confirmed = asyncio.run(
            self.core.confirm_agent_task(
                runtime.group_key,
                "agent-manual-dispatch",
                actor="operator",
                reason="approved graph",
            )
        )

        self.assertEqual(
            confirmed["agentTask"]["status"],
            "ready_to_dispatch",
        )
        task_outbox = self.core.store.list_outbox(
            group_key=runtime.group_key,
            channel="task",
            status="pending",
        )
        self.assertEqual(len(task_outbox), 1)
        self.assertEqual(
            task_outbox[0]["eventType"],
            "gm.agent-task.dispatch-requested",
        )

    def test_stale_execution_event_does_not_overwrite_new_agent_task_revision(
        self,
    ) -> None:
        runtime = self.core.get_runtime()
        runtime.engine.store.agent_tasks.append({
            "id": "agent-revisioned",
            "status": "ready_to_plan",
            "source_track_revision": 2,
        })
        self.core._persist(runtime)
        event = TaskExecutionEvent.model_validate({
            "eventId": "stale-execution-event",
            "groupKey": runtime.group_key,
            "agentTaskId": "agent-revisioned",
            "executionId": "old-execution",
            "status": "completed",
            "metadata": {"sourceRevision": "track-1"},
        })

        response = asyncio.run(
            self.core.apply_task_execution_event(event)
        )

        self.assertTrue(response["changed"]["stale"])
        current = next(
            item
            for item in self.core.state(runtime.group_key)["agentTasks"]
            if item["id"] == "agent-revisioned"
        )
        self.assertEqual(current["status"], "ready_to_plan")
        self.assertNotIn("execution_id", current)


class StateRestoreTest(unittest.TestCase):
    def test_restore_accepts_alias_snapshot_fields(self) -> None:
        store = TaskStateStore()
        store.restore({
            "metrics": {"totalMessages": 2},
            "messages": [{
                "id": "m1",
                "groupId": "g1",
                "author": "Alice",
                "text": "hello",
                "timestamp": "2026-07-15T10:00:00Z",
            }],
            "tasks": [{"id": "task-1", "title": "Task"}],
            "llm_calls": [{"id": "call-1"}],
            "agent_tasks": [{"id": "agent-task-1"}],
        })
        self.assertEqual(store.metrics["totalMessages"], 2)
        self.assertIn("task-1", store.tasks)
        self.assertEqual(store.llm_calls[0]["id"], "call-1")
        self.assertEqual(store.agent_tasks[0]["id"], "agent-task-1")


class GroupIdentityTest(unittest.TestCase):
    def test_group_key_is_stable_and_tenant_scoped(self) -> None:
        self.assertEqual(
            group_key_for("tenant", "im", "group"),
            group_key_for("tenant", "im", "group"),
        )
        self.assertNotEqual(
            group_key_for("tenant-a", "im", "group"),
            group_key_for("tenant-b", "im", "group"),
        )

    def test_stable_actor_id_survives_display_name_change(self) -> None:
        self.assertTrue(_author_has_decision_authority(
            "Alice（新显示名）",
            [{"id": "user-1", "name": "Alice", "role": "decision_maker"}],
            "user-1",
        ))


class ContextInjectionTest(unittest.TestCase):
    def test_external_context_and_recent_messages_reach_skill_payload(self) -> None:
        captured: dict = {}

        async def fake_message_act(_payload, **_kwargs):
            return MessageActBatchResult(
                schema_version="1.0",
                message_results=[MessageActItem(
                    message_id="m-current",
                    message_acts=[MessageAct(
                        act_type="request",
                        semantic_kind="durable_work",
                        operation="open",
                        link_type="new_goal",
                        goal_key="release_report",
                        goal="整理发布报告",
                        requested_effect="reversible",
                        durability="durable",
                        evidence_message_ids=["m-current"],
                        confidence=0.98,
                    )],
                )],
            ), {
                "provider": "test",
                "model": "message-act-fixture",
                "used_mock": True,
                "usage": {},
            }

        async def fake_skill(payload, **_kwargs):
            captured.update(payload)
            return IntentResult(), {
                "provider": "test",
                "model": "test-model",
                "used_mock": True,
                "latency_ms": 1,
                "usage": {},
            }

        engine = GMAgentEngine()
        context = {
            "contextVersion": "ctx-9",
            "recentMessages": [{
                "id": "m-old",
                "groupId": "group",
                "author": "Renamed Bob",
                "authorId": "user-bob",
                "text": "报告还要覆盖优惠券。",
                "timestamp": "2026-07-15T09:00:00Z",
            }],
            "longTermMemories": [{"id": "mem-1", "text": "Bob 负责数据口径"}],
        }
        with (
            patch("gmagent.engine.run_message_act_skill", fake_message_act),
            patch("gmagent.engine.run_intent_skill", fake_skill),
        ):
            asyncio.run(engine.ingest_message(
                {
                    "id": "m-current",
                    "groupId": "group",
                    "author": "Alice",
                    "authorId": "user-alice",
                    "text": "@ReleaseAgent 请整理一份发布报告",
                    "mentions": ["agent-release"],
                    "timestamp": "2026-07-15T10:00:00Z",
                },
                external_context=context,
            ))

        self.assertEqual(captured["context_engine"]["contextVersion"], "ctx-9")
        self.assertEqual(captured["recent_messages"][0]["authorId"], "user-bob")
        self.assertEqual(captured["current_message"]["mentions"], ["agent-release"])
        self.assertEqual(engine.snapshot()["messages"][-1]["mentions"], ["agent-release"])


if __name__ == "__main__":
    unittest.main()
