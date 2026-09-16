from __future__ import annotations

import asyncio
import copy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.agent_task_revision import agent_task_revision
from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.dispatch_safety import DispatchSafetyError
from gmagent.integration_schema import AgentTaskPlanEvent

from test_dispatch_safety import Harness, _snapshot


def _core(tmp_path):
    core = GMAgentCoreService(db_path=tmp_path / "core.db")
    runtime = core.get_runtime()
    runtime.engine.store.restore(_snapshot())
    core._persist(runtime)
    event = AgentTaskPlanEvent.model_validate({
        "eventId": "p1", "groupKey": runtime.group_key, "agentTaskId": "a1",
        "status": "planned", "graphId": "graph1", "graphSha256": "digest",
        "dispatchReady": True,
        "metadata": {"sourceRevision": agent_task_revision(runtime.engine.store.agent_tasks[0])},
    })
    return core, runtime, event


@pytest.mark.parametrize("race", ["snapshot", "pending", "state_version"])
def test_plan_commit_cas_rolls_back_state_outbox_idempotency_and_cache(tmp_path, monkeypatch, race):
    core, runtime, event = _core(tmp_path)
    original = core.store.commit_processing_result
    expected = core.store.load_group(runtime.group_key)

    def competing_commit(**kwargs):
        if race == "pending":
            core.store.submit_im_event(group_key=runtime.group_key, debounce_ms=0,
                payload={"eventId": "new", "messageId": "new-message"})
        else:
            competing = copy.deepcopy(expected)
            if race == "snapshot":
                competing["snapshot"]["tasks"][0]["status"] = "blocked"
            else:
                # Same business snapshot but a new committed state version
                # (updated_at), e.g. changed group/profile metadata.
                competing["metadata"] = {"version": "new"}
            core.store.save_group(competing)
        return original(**kwargs)

    monkeypatch.setattr(core.store, "commit_processing_result", competing_commit)
    with pytest.raises(DispatchSafetyError, match="dispatch_"):
        asyncio.run(core.apply_agent_task_plan_event(event))
    stored = core.store.load_group(runtime.group_key)
    envelope = stored["snapshot"]["agentTasks"][0]
    assert "planning" not in envelope and "graph_id" not in envelope
    assert "planning" not in runtime.engine.store.agent_tasks[0]
    assert core.store.get_idempotent_response("agent-task-plan:p1") is None
    assert core.store.list_outbox(group_key=runtime.group_key) == []
    if race == "snapshot":
        assert stored["snapshot"]["tasks"][0]["status"] == "blocked"
    if race == "pending":
        assert core.store.processing_overview(runtime.group_key)["pendingTotal"] == 1


def test_plan_event_reads_durable_parent_not_stale_api_cache(tmp_path):
    core, runtime, event = _core(tmp_path)
    stored = core.store.load_group(runtime.group_key)
    stored["snapshot"]["tasks"][0]["status"] = "blocked"
    core.store.save_group(stored)
    assert runtime.engine.store.tasks["t1"]["status"] == "active"
    with pytest.raises(DispatchSafetyError, match="source_blocked"):
        asyncio.run(core.apply_agent_task_plan_event(event))
    assert core.store.load_group(runtime.group_key)["snapshot"]["tasks"][0]["status"] == "blocked"
    assert core.store.list_outbox(group_key=runtime.group_key) == []


def test_plan_event_api_returns_typed_conflict_without_outbound_effect(tmp_path):
    core, runtime, event = _core(tmp_path)
    core.store.submit_im_event(group_key=runtime.group_key, debounce_ms=0,
                              payload={"eventId": "new", "messageId": "m"})
    app = FastAPI()
    app.include_router(create_integration_router(core))
    response = TestClient(app).post(
        f"/api/v1/groups/{runtime.group_key}/agent-tasks/a1/plan-events",
        json=event.model_dump(by_alias=True),
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "dispatch_safety_rejected", "reason": "dispatch_group_messages_pending",
        "superseded": False, "terminal": False,
    }
    assert core.store.list_outbox(group_key=runtime.group_key) == []


def test_dispatcher_typed_commit_conflict_preserves_plan_for_retry(tmp_path):
    import httpx

    async def exercise():
        harness = Harness(tmp_path / "conflict.db", stage="plan_ready")
        original = harness.handler
        count = 0

        def reply(request):
            nonlocal count
            count += 1
            if count == 1:
                return httpx.Response(409, json={"detail": {
                    "code": "dispatch_safety_rejected", "reason": "dispatch_snapshot_changed",
                    "superseded": False, "terminal": False,
                }})
            return original(request)

        await harness.client.aclose()
        harness.client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        harness.dispatcher = harness.new_dispatcher()
        held = await harness.process()
        assert held["status"] == "plan_ready" and held["attempts"] == 0
        assert held["last_error"] == "dispatch_snapshot_changed"
        assert held["plan"]["graph"] == harness.graph
        assert (await harness.process())["status"] == "ready_to_submit"
        await harness.client.aclose()
    asyncio.run(exercise())


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed"])
def test_terminal_parent_retires_only_dispatch_ledger_without_infinite_poll(tmp_path, status):
    async def exercise():
        harness = Harness(tmp_path / "terminal.db", stage="ready_to_submit")
        harness.snapshot["tasks"][0]["status"] = status
        harness.save()
        rejected = await harness.process()
        assert rejected["status"] == "blocked" and rejected["attempts"] == 0
        assert rejected["completed_at"] and rejected["plan"]["graph"] == harness.graph
        assert not await harness.dispatcher.process_once()
        assert harness.integration.load_group("g")["snapshot"] == harness.snapshot
        assert harness.calls == []
        await harness.client.aclose()
    asyncio.run(exercise())
