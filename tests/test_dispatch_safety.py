from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from gmagent.agent_task_revision import agent_task_revision
from gmagent.dispatch_safety import DispatchSafetyError, validate_dispatch_context
from gmagent.integration_store import IntegrationStore
from gmagent.task_dispatch_store import TaskDispatchStore
from gmagent.task_dispatcher import TaskDispatcherConfig, TaskExecutionDispatcher


def _snapshot():
    return {"tasks": [{"id": "t1", "revision": 3, "status": "active",
                       "is_runnable": True, "dispatch_ready": True}],
            "agentTasks": [{"id": "a1", "revision": 1, "source_task_id": "t1",
                            "source_task_revision": 3, "status": "ready_to_dispatch",
                            "dispatch_ready": True, "formal_task_required": True,
                            "execution_kind": "durable", "constraints": ["只读"]}]}


def _record(snapshot):
    return {"group_key": "g", "tenant_id": "test", "platform": "test",
            "group_id": "g", "snapshot": snapshot}


def _outbox(snapshot, ident="o1"):
    return {"id": ident, "groupKey": "g", "eventType": "gm.agent-task.dispatch-requested",
            "payload": {"group": {"groupKey": "g"}, "agentTask": snapshot["agentTasks"][0]}}


def _context(snapshot):
    return {"snapshot": snapshot, "pending_total": 0}


def _item(snapshot):
    return {"agent_task_id": "a1", "source_revision": agent_task_revision(snapshot["agentTasks"][0])}


@pytest.mark.parametrize("phase", [False, True])
@pytest.mark.parametrize("target", ["tasks", "agentTasks"])
@pytest.mark.parametrize("status", ["blocked", "cancelled", "failed", "completed"])
def test_terminal_or_blocked_source_and_envelope_never_dispatch(phase, target, status):
    snapshot = _snapshot()
    item = _item(snapshot)
    snapshot[target][0]["status"] = status
    before = copy.deepcopy(snapshot)
    with pytest.raises(DispatchSafetyError, match=status):
        validate_dispatch_context(_context(snapshot), item, submitting=phase)
    assert snapshot == before


@pytest.mark.parametrize("change", ["missing", "revision", "not_ready"])
def test_formal_source_is_required_current_and_runnable(change):
    snapshot = _snapshot()
    item = _item(snapshot)
    if change == "missing":
        snapshot["tasks"].clear()
    elif change == "revision":
        snapshot["tasks"][0]["revision"] = 4
    else:
        snapshot["tasks"][0]["is_runnable"] = False
    with pytest.raises(DispatchSafetyError):
        validate_dispatch_context(_context(snapshot), item, submitting=True)


def test_only_explicit_ephemeral_may_omit_parent():
    envelope = {"id": "a1", "status": "ready_to_dispatch"}
    snapshot = {"agentTasks": [envelope]}
    with pytest.raises(DispatchSafetyError, match="formal_source_missing"):
        validate_dispatch_context(_context(snapshot), _item(snapshot), submitting=True)
    envelope.update(execution_kind="ephemeral", formal_task_required=False)
    assert validate_dispatch_context(_context(snapshot), _item(snapshot), submitting=True) == envelope
    envelope["persistence"] = "durable"
    with pytest.raises(DispatchSafetyError, match="formal_source_missing"):
        validate_dispatch_context(_context(snapshot), _item(snapshot), submitting=True)


class Harness:
    def __init__(self, path, *, stage="received", on_request=None):
        self.path = path
        self.integration = IntegrationStore(path)
        self.store = TaskDispatchStore(sqlite_path=path)
        self.snapshot = _snapshot()
        self.integration.save_group(_record(self.snapshot))
        self.item = self.store.record_outbox(_outbox(self.snapshot))
        self.graph = {"id": "test-graph"}
        self.digest = hashlib.sha256(json.dumps(self.graph, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.calls = []
        self.on_request = on_request
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        self.dispatcher = self.new_dispatcher()
        if stage != "received":
            self.store.claim(consumer="setup", lease_seconds=30)
            self.store.update(self.item["id"], consumer="setup", status=stage,
                              plan={"graph": self.graph, "graph_sha256": self.digest},
                              graph_sha256=self.digest)

    def new_dispatcher(self):
        return TaskExecutionDispatcher(integration_store=self.integration, dispatch_store=self.store,
            config=TaskDispatcherConfig(planning_idle_retry_seconds=0, retry_base_seconds=0),
            http_client=self.client, instance_id="safety")

    def save(self):
        self.integration.save_group(_record(self.snapshot))

    def pending_message(self):
        self.integration.submit_im_event(group_key="g", debounce_ms=0, payload={
            "eventId": "event", "messageId": "message", "eventType": "message.created"})

    def handler(self, request):
        self.calls.append(request.url.path)
        if self.on_request:
            self.on_request(self, request)
        if request.url.path.endswith("/task-decompositions"):
            body = json.loads(request.content)
            assert body["task"]["source_task_revision"] == 3
            assert body["task"]["constraints"] == ["只读"]
            return httpx.Response(200, json={"graph": self.graph, "graph_sha256": self.digest})
        if request.url.path.endswith("/plan-events"):
            return httpx.Response(200, json={})
        if request.url.path == "/api/tasks":
            return httpx.Response(201, json={"task_ids": ["execution1"]})
        if request.url.path == "/api/v1/task-events":
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    async def process(self):
        assert await self.dispatcher.process_once()
        return self.store.get(self.item["id"])


@pytest.mark.parametrize("stage", ["received", "plan_ready", "ready_to_submit"])
def test_pending_messages_pause_each_stage_and_resume_without_failure(tmp_path, stage):
    async def exercise():
        harness = Harness(tmp_path / "safety.db", stage=stage)
        harness.pending_message()
        saved_plan = harness.store.get(harness.item["id"])["plan"]
        held = await harness.process()
        assert held["status"] == stage and held["attempts"] == 0
        assert held["plan"] == saved_plan and held["last_error"] == "dispatch_group_messages_pending"
        assert harness.calls == []
        job = harness.integration.claim_processing_job(worker_id="im", lease_seconds=30)
        assert job
        # Processing as well as queued must hold; completing the durable job releases it.
        assert (await harness.process())["last_error"] == "dispatch_group_messages_pending"
        harness.integration.complete_processing_job(job["id"], worker_id="im", result={})
        assert (await harness.process())["last_error"] is None
        assert harness.calls
        await harness.client.aclose()
    asyncio.run(exercise())


def test_blocked_source_survives_restart_and_unblocking_uses_saved_plan(tmp_path):
    async def exercise():
        harness = Harness(tmp_path / "recovery.db", stage="ready_to_submit")
        harness.snapshot["tasks"][0]["status"] = "blocked"
        harness.save()
        held = await harness.process()
        assert held["status"] == "ready_to_submit" and held["attempts"] == 0
        assert harness.calls == []
        # Reopen both durable stores; do not rebuild a task from a gold fixture.
        harness.integration = IntegrationStore(harness.path)
        harness.store = TaskDispatchStore(sqlite_path=harness.path)
        harness.dispatcher = harness.new_dispatcher()
        assert (await harness.process())["plan"] == held["plan"]
        record = harness.integration.load_group("g")
        record["snapshot"]["tasks"][0]["status"] = "active"
        harness.integration.save_group(record)
        assert (await harness.process())["status"] == "queued"
        assert harness.calls.count("/api/tasks") == 1
        await harness.client.aclose()
    asyncio.run(exercise())


@pytest.mark.parametrize("phase", ["planning", "publication"])
def test_source_changes_during_remote_phase_prevent_next_side_effect(tmp_path, phase):
    async def exercise():
        endpoint = "/task-decompositions" if phase == "planning" else "/plan-events"
        def mutate(harness, request):
            if request.url.path.endswith(endpoint):
                harness.snapshot["tasks"][0]["status"] = "cancelled"
                harness.save()
        harness = Harness(tmp_path / "race.db", on_request=mutate)
        await harness.process()
        if phase == "publication":
            await harness.process()
        held = await harness.process()
        assert "source_cancelled" in held["last_error"] and held["attempts"] == 0
        assert "/api/tasks" not in harness.calls
        if phase == "planning":
            assert not any(path.endswith("/plan-events") for path in harness.calls)
        await harness.client.aclose()
    asyncio.run(exercise())


def test_changed_envelope_retires_old_plan_and_requires_new_versioned_command(tmp_path):
    async def exercise():
        harness = Harness(tmp_path / "stale.db", stage="ready_to_submit")
        harness.snapshot["tasks"][0]["revision"] = 4
        # Parent changed first, old envelope must not execute or exhaust retries.
        harness.save()
        assert (await harness.process())["last_error"] == "dispatch_tasks_source_revision_mismatch"
        harness.snapshot["agentTasks"][0].update(source_task_revision=4, constraints=["只读", "新版"])
        harness.save()
        retired = await harness.process()
        assert retired["status"] == "cancelled" and retired["plan"]["graph"] == harness.graph
        assert harness.calls == []
        new = harness.store.record_outbox(_outbox(harness.snapshot, "new-version"))
        assert new["id"] != retired["id"] and new["status"] == "received" and new["plan"] is None
        assert new["source_revision"] != retired["source_revision"]
        await harness.client.aclose()
    asyncio.run(exercise())


def test_commit_snapshot_and_pending_jobs_are_read_together(tmp_path):
    harness = Harness(tmp_path / "atomic-read.db")
    harness.pending_message()
    job = harness.integration.claim_processing_job(worker_id="im", lease_seconds=30)
    harness.integration.complete_processing_job(job["id"], worker_id="im", result={})
    changed = copy.deepcopy(harness.snapshot)
    changed["tasks"][0]["status"] = "blocked"
    with harness.integration._connection() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE group_state SET snapshot_json=? WHERE group_key='g'", (json.dumps(changed),))
        writer.execute("UPDATE processing_job SET status='queued' WHERE id=?", (job["id"],))
        with ThreadPoolExecutor(max_workers=1) as executor:
            prior = executor.submit(harness.integration.read_dispatch_context, "g").result()
        assert prior["pending_total"] == 0 and prior["snapshot"]["tasks"][0]["status"] == "active"
    committed = harness.integration.read_dispatch_context("g")
    assert committed["pending_total"] == 1 and committed["snapshot"]["tasks"][0]["status"] == "blocked"
    asyncio.run(harness.client.aclose())


def test_remote_post_window_is_not_claimed_as_cross_service_atomicity(tmp_path):
    async def exercise():
        def mutate(harness, request):
            if request.url.path == "/api/tasks":
                harness.snapshot["tasks"][0]["status"] = "blocked"
                harness.save()
        harness = Harness(tmp_path / "http-window.db", stage="ready_to_submit", on_request=mutate)
        result = await harness.process()
        # The remote call already began before the source change. This explicit
        # limitation needs a remote fence/reservation protocol, not a fake lock.
        assert result["status"] == "queued" and harness.calls.count("/api/tasks") == 1
        assert harness.integration.load_group("g")["snapshot"]["tasks"][0]["status"] == "blocked"
        await harness.client.aclose()
    asyncio.run(exercise())
