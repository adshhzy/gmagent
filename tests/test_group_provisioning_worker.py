from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
import threading
import time

import pytest

from gmagent.core_service import GMAgentCoreService
from gmagent.group_formation.provisioning import (
    GroupProvisioningService,
    MockGroupProvisioningAdapter,
    ProvisioningAdapterError,
    ProvisioningOperationLookup,
    ProvisioningStateError,
)
from gmagent.group_formation.provisioning_worker import GroupProvisioningWorker
from gmagent.integration_store import (
    IntegrationStore, ProvisioningLeaseConflictError, ProvisioningRevisionConflictError,
)


class SimulatedCrash(BaseException):
    pass


def _queued(core: GMAgentCoreService, *, enqueue: bool = True):
    formation = core.group_formation_service
    session = formation.create_session({
        "tenantId": "tenant-a", "platform": "test-im", "requesterId": "alice",
        "purpose": "分析退款上涨原因并写报告", "originGroupKey": "control-room-key",
    })
    team = next(item for item in session.current_recommendation.recommendations
                if not item.missing_required_capabilities)
    session = formation.select_recommendation(session.id, {
        "expectedRevision": session.revision, "recommendationId": team.id, "actorId": "alice",
    })
    return core.group_provisioning_service.confirm_session(
        session, actor_id="alice", actor_permissions=[], source_message_id="confirm-1", enqueue=enqueue,
    )


def _expire(store: IntegrationStore, plan_id: str):
    with store._connection() as connection:
        connection.execute("UPDATE group_provisioning_job SET leased_until=? WHERE plan_id=?", (
            (datetime.now(UTC) - timedelta(seconds=1)).isoformat(), plan_id,
        ))


@pytest.mark.parametrize("step", [
    "create_external_group", "add_agents", "send_welcome", "register_runtime_group",
])
@pytest.mark.parametrize("after_checkpoint", [False, True])
def test_every_step_recovers_across_process_restart_without_duplicate_effects(
    tmp_path: Path, step: str, after_checkpoint: bool,
):
    path = tmp_path / "restart.db"
    core = GMAgentCoreService(db_path=path)
    queued = _queued(core)

    class CrashingWorker(GroupProvisioningWorker):
        async def _record_result(self, plan, step_name, result, job, lost):
            if step_name == step and not after_checkpoint:
                raise SimulatedCrash()
            saved = await super()._record_result(plan, step_name, result, job, lost)
            if step_name == step:
                raise SimulatedCrash()
            return saved

    with pytest.raises(SimulatedCrash):
        asyncio.run(CrashingWorker(core.group_provisioning_service).run_once())
    _expire(core.store, queued.id)
    # New core, directory, adapter and SQLite connection: no in-memory mock state survives.
    restarted = GMAgentCoreService(db_path=path)
    assert asyncio.run(GroupProvisioningWorker(restarted.group_provisioning_service).run_once())
    active = restarted.group_provisioning_service.get_plan(queued.id)
    assert active.status == "active"
    external = restarted.group_provisioning_service.adapter.inspect_group(active.external_group_id)
    assert external["agents"] == queued.selected_agent_ids
    assert len(external["messages"]) == 1
    assert active.group_key
    with restarted.store._connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM group_provisioning_mock_group").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM group_provisioning_mock_receipt").fetchone()[0] == 3
    assert restarted.store.load_group_provisioning_job(queued.id)["status"] == "completed"


def test_queue_claim_is_atomic_and_expired_owner_cannot_write_or_finish(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "leases.db")
    queued = _queued(core)
    stores = [IntegrationStore(core.store.path), IntegrationStore(core.store.path)]
    with ThreadPoolExecutor(2) as executor:
        claims = list(executor.map(lambda index: stores[index].claim_group_provisioning_job(
            worker_id=f"worker-{index}", lease_seconds=30), range(2)))
    old = next(item for item in claims if item is not None)
    assert sum(item is not None for item in claims) == 1
    duplicate = core.group_provisioning_service.enqueue_plan(queued.id, {
        "expectedRevision": 1, "actorId": "alice",
    })
    assert duplicate.revision == queued.revision
    _expire(core.store, queued.id)
    current = stores[1].claim_group_provisioning_job(worker_id="replacement")
    assert current["lease_token"] > old["lease_token"]
    with pytest.raises(ProvisioningLeaseConflictError):
        core.store.update_group_provisioning_plan(
            plan=core.group_provisioning_service._plan_record(queued), expected_revision=queued.revision,
            event={}, execution_lease=old,
        )
    with pytest.raises(ProvisioningLeaseConflictError):
        core.store.finish_group_provisioning_job(queued.id, worker_id=old["worker_id"],
            lease_token=old["lease_token"])
    assert core.group_provisioning_service.get_plan(queued.id).revision == queued.revision


def test_terminal_notification_is_recovered_without_reexecuting_steps(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "notify.db")
    queued = _queued(core)
    notices = []

    def notify(plan):
        notices.append(plan.revision)
        if len(notices) == 1:
            raise ConnectionError("outbox temporarily unavailable")

    worker = GroupProvisioningWorker(core.group_provisioning_service,
        retry_delay_seconds=0, on_plan_update=notify)
    assert asyncio.run(worker.run_once())
    active = core.group_provisioning_service.get_plan(queued.id)
    assert active.status == "active"
    assert core.store.load_group_provisioning_job(queued.id)["status"] == "queued"
    restarted = GroupProvisioningWorker(core.group_provisioning_service, on_plan_update=notify)
    assert asyncio.run(restarted.run_once())
    assert notices == [active.revision, active.revision]
    assert core.store.load_group_provisioning_job(queued.id)["status"] == "completed"
    assert core.group_provisioning_service.get_plan(queued.id).attempts == 1


def test_unknown_external_success_is_not_blindly_retried_or_compensated(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "unknown.db")

    class UncertainAdapter(MockGroupProvisioningAdapter):
        idempotent_steps = frozenset()

        def add_agents(self, *args, **kwargs):
            super().add_agents(*args, **kwargs)
            raise TimeoutError("response lost after platform accepted invitation")

        def lookup_operation(self, *args, **kwargs):
            return ProvisioningOperationLookup("unknown")

    adapter = UncertainAdapter(store=core.store)
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, adapter,
    )
    queued = _queued(core)
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    plan = core.group_provisioning_service.get_plan(queued.id)
    assert plan.status == "needs_reconciliation"
    assert plan.adapter_payload["execution"]["failureKind"] == "unknown_outcome"
    external = adapter.inspect_group(plan.external_group_id)
    assert external["agents"] == queued.selected_agent_ids
    assert external["deleted"] is False
    assert not external["messages"]
    with pytest.raises(ProvisioningStateError):
        core.group_provisioning_service.enqueue_plan(plan.id, {
            "actorId": "alice", "expectedRevision": plan.revision,
        })


def test_compensation_failure_is_truthful_and_cannot_be_blindly_retried(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "compensate.db")

    class FailingAdapter(MockGroupProvisioningAdapter):
        def _maybe_fail(self, step):
            if step in {"add_agents", "compensate_external_group"}:
                raise ProvisioningAdapterError(f"platform_rejected:{step}")

    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, FailingAdapter(store=core.store),
    )
    queued = _queued(core)
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    plan = core.group_provisioning_service.get_plan(queued.id)
    assert plan.status == "failed"
    assert plan.adapter_payload["execution"]["failureKind"] == "compensation_failed"
    message = GroupProvisioningService.render_plan_message(plan)
    assert "撤销失败" in message
    assert "已成功撤销" not in message
    with pytest.raises(ProvisioningStateError):
        core.group_provisioning_service.enqueue_plan(plan.id, {
            "actorId": "alice", "expectedRevision": plan.revision,
        })


def test_transient_failure_resumes_without_resetting_successful_steps(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "retry.db")

    class TransientAdapter(MockGroupProvisioningAdapter):
        calls = 0

        def send_welcome(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise ProvisioningAdapterError("rate limited", retryable=True)
            return super().send_welcome(*args, **kwargs)

    adapter = TransientAdapter(store=core.store)
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, adapter,
    )
    queued = _queued(core)
    worker = GroupProvisioningWorker(core.group_provisioning_service, retry_delay_seconds=0)
    asyncio.run(worker.run_once())
    retrying = core.group_provisioning_service.get_plan(queued.id)
    assert retrying.status == "queued"
    assert retrying.steps[0].attempt == 1 and retrying.steps[1].attempt == 1
    asyncio.run(worker.run_once())
    active = core.group_provisioning_service.get_plan(queued.id)
    assert active.status == "active"
    assert [item.attempt for item in active.steps[:3]] == [1, 1, 2]
    assert len(adapter.inspect_group(active.external_group_id)["messages"]) == 1


def test_sync_adapter_does_not_block_event_loop_or_lease_heartbeat(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "threaded.db")

    class SlowAdapter(MockGroupProvisioningAdapter):
        def create_group(self, *args, **kwargs):
            time.sleep(1.2)
            return super().create_group(*args, **kwargs)

    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, SlowAdapter(store=core.store),
    )
    queued = _queued(core)

    async def run():
        task = asyncio.create_task(GroupProvisioningWorker(
            core.group_provisioning_service, lease_seconds=0.8).run_once())
        ticks = 0
        while not task.done():
            ticks += 1
            await asyncio.sleep(0.015)
        await task
        return ticks

    assert asyncio.run(run()) > 10
    assert core.group_provisioning_service.get_plan(queued.id).status == "active"


def test_expired_inflight_owner_cannot_launch_next_effect_or_write_back(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "inflight.db")
    started, release = threading.Event(), threading.Event()

    class BlockingAdapter(MockGroupProvisioningAdapter):
        idempotent_steps = frozenset()
        add_calls = 0

        def create_group(self, *args, **kwargs):
            started.set()
            assert release.wait(5)
            return super().create_group(*args, **kwargs)

        def lookup_operation(self, *args, **kwargs):
            return ProvisioningOperationLookup("unknown")

        def add_agents(self, *args, **kwargs):
            self.add_calls += 1
            return super().add_agents(*args, **kwargs)

    adapter = BlockingAdapter(store=core.store)
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, adapter,
    )
    queued = _queued(core)

    async def run():
        old = asyncio.create_task(GroupProvisioningWorker(
            core.group_provisioning_service, lease_seconds=30).run_once())
        assert await asyncio.to_thread(started.wait, 3)
        _expire(core.store, queued.id)
        await GroupProvisioningWorker(core.group_provisioning_service).run_once()
        reconciled = core.group_provisioning_service.get_plan(queued.id)
        assert reconciled.status == "needs_reconciliation"
        release.set()
        await old
        return reconciled.revision

    revision = asyncio.run(run())
    assert core.group_provisioning_service.get_plan(queued.id).revision == revision
    assert adapter.add_calls == 0


def test_call_deadline_releases_worker_and_reconciliation_recovers_late_success(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "deadline.db")
    release, completed = threading.Event(), threading.Event()

    class SlowAdapter(MockGroupProvisioningAdapter):
        create_calls = 0

        def create_group(self, *args, **kwargs):
            self.create_calls += 1
            assert release.wait(5)
            result = super().create_group(*args, **kwargs)
            completed.set()
            return result

    adapter = SlowAdapter(store=core.store)
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, adapter,
    )
    queued = _queued(core)

    async def run():
        worker = GroupProvisioningWorker(core.group_provisioning_service,
            step_timeout_seconds=0.04, max_attempts=1)
        try:
            # Prove the worker returns while the external call is still blocked.
            # Its adapter deadline excludes database/checkpoint/scheduling time;
            # the harness bound must not mistake that overhead for a late call.
            await asyncio.wait_for(worker.run_once(), timeout=2)
            assert adapter.create_calls == 1
            assert not release.is_set()
            assert not completed.is_set()
            paused = core.group_provisioning_service.get_plan(queued.id)
            assert paused.status == "needs_reconciliation"
            assert core.store.load_group_provisioning_job(queued.id)["status"] == "completed"
            # Manual reconciliation of a still in-flight request must not invoke it
            # again, even though the adapter declares concurrent idempotency.
            core.group_provisioning_service.reconcile_plan(queued.id, {
                "expectedRevision": paused.revision, "actorId": "alice",
            })
            await worker.run_once()
            assert core.group_provisioning_service.get_plan(queued.id).status == "needs_reconciliation"
            assert adapter.create_calls == 1
            release.set()
            assert await asyncio.to_thread(completed.wait, 3)
            paused = core.group_provisioning_service.get_plan(queued.id)
            core.group_provisioning_service.reconcile_plan(queued.id, {
                "expectedRevision": paused.revision, "actorId": "alice",
            })
            await worker.run_once()
        finally:
            # Failed assertions must also release the executor thread before
            # asyncio.run waits for its default executor to shut down.
            release.set()

    asyncio.run(run())
    assert core.group_provisioning_service.get_plan(queued.id).status == "active"
    assert adapter.create_calls == 1


def test_unknown_compensation_reconciliation_never_resumes_forward_creation(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "compensation-reconcile.db")

    class UncertainDeleteAdapter(MockGroupProvisioningAdapter):
        hide_receipt = True
        create_calls = 0

        def create_group(self, *args, **kwargs):
            self.create_calls += 1
            return super().create_group(*args, **kwargs)

        def add_agents(self, *args, **kwargs):
            raise ProvisioningAdapterError("invite rejected")

        def delete_group(self, *args, **kwargs):
            super().delete_group(*args, **kwargs)
            raise TimeoutError("delete response lost")

        def lookup_operation(self, *args, **kwargs):
            if self.hide_receipt:
                return ProvisioningOperationLookup("unknown")
            return super().lookup_operation(*args, **kwargs)

    adapter = UncertainDeleteAdapter(store=core.store)
    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, adapter,
    )
    queued = _queued(core)
    worker = GroupProvisioningWorker(core.group_provisioning_service)
    asyncio.run(worker.run_once())
    paused = core.group_provisioning_service.get_plan(queued.id)
    assert paused.status == "needs_reconciliation"
    assert paused.adapter_payload["execution"]["resumePhase"] == "compensating"
    adapter.hide_receipt = False
    core.group_provisioning_service.reconcile_plan(paused.id, {
        "expectedRevision": paused.revision, "actorId": "alice",
    })
    asyncio.run(worker.run_once())
    failed = core.group_provisioning_service.get_plan(queued.id)
    assert failed.status == "failed"
    assert failed.steps[-1].status == "succeeded"
    assert adapter.create_calls == 1
    assert adapter.inspect_group(failed.external_group_id)["deleted"] is True
    assert "已成功撤销" in GroupProvisioningService.render_plan_message(failed)


def test_worker_restarts_on_another_asgi_lifespan_loop(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "lifespan.db")
    worker = GroupProvisioningWorker(core.group_provisioning_service, poll_interval_seconds=0.01)

    async def lifespan():
        await worker.start()
        await asyncio.sleep(0.04)
        assert worker._task and not worker._task.done()
        await worker.stop()

    asyncio.run(lifespan())
    asyncio.run(lifespan())


def test_approval_replay_recovers_crash_before_queue_admission(tmp_path: Path, monkeypatch):
    core = GMAgentCoreService(db_path=tmp_path / "approval-crash.db")
    service = core.group_provisioning_service
    enqueue = service.enqueue_plan

    def crash(*args, **kwargs):
        raise SimulatedCrash()

    monkeypatch.setattr(service, "enqueue_plan", crash)
    with pytest.raises(SimulatedCrash):
        _queued(core)
    with core.store._connection() as connection:
        row = connection.execute("SELECT id, status FROM group_provisioning_plan").fetchone()
    assert row["status"] == "approved"
    monkeypatch.setattr(service, "enqueue_plan", enqueue)
    recovered = service.approve_plan(row["id"], {
        "expectedRevision": 1, "actorId": "alice", "sourceMessageId": "confirm-1:approve",
        "executeAsync": True,
    })
    assert recovered.status == "queued"
    assert core.store.load_group_provisioning_job(recovered.id)["status"] == "queued"


def test_directory_read_failure_during_recovery_keeps_unknown_effect_pending(tmp_path: Path, monkeypatch):
    core = GMAgentCoreService(db_path=tmp_path / "directory-failure.db")
    queued = _queued(core)

    class CrashingWorker(GroupProvisioningWorker):
        async def _record_result(self, *args, **kwargs):
            raise SimulatedCrash()

    with pytest.raises(SimulatedCrash):
        asyncio.run(CrashingWorker(core.group_provisioning_service).run_once())
    _expire(core.store, queued.id)

    def unavailable(*args, **kwargs):
        raise OSError("directory temporarily unreadable")

    monkeypatch.setattr(core.group_provisioning_service, "_selected_agents_for_plan", unavailable)
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    paused = core.group_provisioning_service.get_plan(queued.id)
    assert paused.status == "needs_reconciliation"
    assert paused.steps[0].status == "running"
    assert paused.steps[-1].status == "pending"
    assert paused.external_group_id is None


def test_notification_timeout_does_not_starve_other_queued_groups(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "notification-timeout.db")
    first = _queued(core)
    second = _queued(core)

    async def notify(plan):
        if plan.id == first.id:
            await asyncio.Event().wait()

    async def run():
        worker = GroupProvisioningWorker(core.group_provisioning_service,
            notification_timeout_seconds=0.03, retry_delay_seconds=10, on_plan_update=notify)
        await worker.run_once()
        assert core.store.load_group_provisioning_job(first.id)["status"] == "queued"
        await worker.run_once()
        assert core.store.load_group_provisioning_job(second.id)["status"] == "completed"

    asyncio.run(run())
    assert core.group_provisioning_service.get_plan(first.id).status == "active"
    assert core.group_provisioning_service.get_plan(second.id).status == "active"


@pytest.mark.parametrize("uncertain_stage", ["add_agents", "compensate_external_group"])
def test_compatibility_sync_api_can_reconcile_unknown_results_without_blind_retries(
    tmp_path: Path, uncertain_stage: str,
):
    core = GMAgentCoreService(db_path=tmp_path / "sync-unknown.db")

    class Adapter(MockGroupProvisioningAdapter):
        def add_agents(self, *args, **kwargs):
            if uncertain_stage == "compensate_external_group":
                raise ProvisioningAdapterError("invitation rejected")
            super().add_agents(*args, **kwargs)
            raise TimeoutError("invite response lost")

        def delete_group(self, *args, **kwargs):
            super().delete_group(*args, **kwargs)
            raise TimeoutError("delete response lost")

    core.group_provisioning_service = GroupProvisioningService(
        core.group_formation_service, core.store, Adapter(store=core.store),
    )
    paused = _queued(core, enqueue=False)
    assert paused.status == "needs_reconciliation"
    assert core.store.load_group_provisioning_job(paused.id) is None
    core.group_provisioning_service.reconcile_plan(paused.id, {
        "expectedRevision": paused.revision, "actorId": "alice",
    })
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    plan = core.group_provisioning_service.get_plan(paused.id)
    assert plan.status == ("active" if uncertain_stage == "add_agents" else "failed")


@pytest.mark.parametrize("job_state", ["running", "completed"])
def test_storage_duplicate_enqueue_does_not_mutate_job_or_lease(
    tmp_path: Path, job_state: str, monkeypatch,
):
    core = GMAgentCoreService(db_path=tmp_path / "duplicate-enqueue.db")
    queued = _queued(core)
    claim = core.store.claim_group_provisioning_job(worker_id="owner")
    if job_state == "completed":
        core.store.finish_group_provisioning_job(queued.id,
            worker_id="owner", lease_token=claim["lease_token"])
    before = core.store.load_group_provisioning_job(queued.id)

    def unexpected_admission(*args, **kwargs):
        raise AssertionError("duplicate message attempted queue admission")

    monkeypatch.setattr(core.store, "_enqueue_provisioning_job", unexpected_admission)
    persisted = core.store.update_group_provisioning_plan(
        plan=core.group_provisioning_service._plan_record(queued), expected_revision=1,
        event={"source_message_id": "confirm-1:approve"}, enqueue_job=True,
    )
    assert persisted["revision"] == queued.revision
    assert core.store.load_group_provisioning_job(queued.id) == before


def test_storage_stale_enqueue_cas_does_not_touch_queue(tmp_path: Path, monkeypatch):
    core = GMAgentCoreService(db_path=tmp_path / "stale-enqueue.db")
    queued = _queued(core)
    before = core.store.load_group_provisioning_job(queued.id)

    def unexpected_admission(*args, **kwargs):
        raise AssertionError("failed plan CAS attempted queue admission")

    monkeypatch.setattr(core.store, "_enqueue_provisioning_job", unexpected_admission)
    with pytest.raises(ProvisioningRevisionConflictError):
        core.store.update_group_provisioning_plan(
            plan=core.group_provisioning_service._plan_record(queued), expected_revision=1,
            event={"source_message_id": "new-stale-message"}, enqueue_job=True,
        )
    assert core.store.load_group_provisioning_job(queued.id) == before


def test_concurrent_storage_enqueue_replays_mutate_plan_and_admit_only_once(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "concurrent-enqueue.db")
    queued = _queued(core)
    claim = core.store.claim_group_provisioning_job(worker_id="owner")
    core.store.finish_group_provisioning_job(queued.id,
        worker_id="owner", lease_token=claim["lease_token"])
    stores = [IntegrationStore(core.store.path), IntegrationStore(core.store.path)]
    barrier = threading.Barrier(2)
    admissions = []
    admission_lock = threading.Lock()
    for store in stores:
        original = store._enqueue_provisioning_job

        def counted(connection, plan_id, original=original):
            with admission_lock:
                admissions.append(plan_id)
            return original(connection, plan_id)

        store._enqueue_provisioning_job = counted
    updated = queued.model_copy(deep=True)
    updated.revision += 1
    event = core.group_provisioning_service._event_record(updated,
        event_type="provisioning_queued", actor_id="alice",
        source_message_id="same-queue-message", payload={})

    def admit(index):
        barrier.wait()
        return stores[index].update_group_provisioning_plan(
            plan=core.group_provisioning_service._plan_record(updated),
            expected_revision=queued.revision, event=event, enqueue_job=True,
        )

    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(admit, range(2)))
    assert [item["revision"] for item in results] == [updated.revision, updated.revision]
    assert admissions == [queued.id]
    assert core.store.load_group_provisioning_job(queued.id)["lease_token"] == claim["lease_token"]


def _queued_budget_team(core):
    directory = core.group_formation_service.directory
    snapshot = directory.snapshot()
    agents = [item.model_copy(update={
        "pricing": item.pricing.model_copy(update={"estimated_cost_per_run": 1}),
    }) for item in snapshot.agents if item.id in {"agent-data", "agent-writer"}]
    directory._snapshot = snapshot.model_copy(update={"agents": agents})
    formation = core.group_formation_service
    session = formation.create_session({
        "tenantId": "tenant-a", "platform": "test-im", "requesterId": "alice",
        "requesterPermissions": ["payments.read"],
        "purpose": "分析退款数据并编写报告", "requiredCapabilityIds": ["data_analysis", "content_writing"],
        "constraintOverrides": {"minAgents": 2, "maxAgents": 2, "maxEstimatedCost": 6},
    })
    team = next(item for item in session.current_recommendation.recommendations
                if not item.missing_required_capabilities)
    session = formation.select_recommendation(session.id, {
        "expectedRevision": session.revision, "recommendationId": team.id, "actorId": "alice",
    })
    plan = core.group_provisioning_service.confirm_session(session, actor_id="alice",
        actor_permissions=[], source_message_id="budget-confirm", enqueue=True)
    return plan, session


@pytest.mark.parametrize("change, expected_error", [
    ("price", "selected_team_exceeds_total_budget"),
    ("currency", "currency_mismatch"),
    ("capability", "selected_team_missing_required_capabilities"),
    ("network", "agent_risk_increased_requires_new_plan"),
    ("permissions", "agent_permissions_increased_requires_new_plan"),
])
def test_queued_plan_rechecks_complete_team_and_new_agent_risks(
    tmp_path: Path, change: str, expected_error: str,
):
    core = GMAgentCoreService(db_path=tmp_path / "frozen-policy.db")
    queued, session = _queued_budget_team(core)
    directory = core.group_formation_service.directory
    snapshot = directory.snapshot()
    changed = []
    for agent in snapshot.agents:
        agent = agent.model_copy(deep=True)
        if change == "price":
            agent.pricing.estimated_cost_per_run = 4 if agent.id == "agent-data" else 3
        elif agent.id == "agent-data":
            if change == "currency":
                agent.pricing.currency = "USD"
            elif change == "capability":
                agent.capabilities = [item for item in agent.capabilities if item.id != "data_analysis"]
            elif change == "network":
                agent.security.requires_network_access = True
            elif change == "permissions":
                # Even an already-held permission newly requested by the Agent
                # expands this plan's reviewed policy and requires a new plan.
                agent.required_permissions = ["payments.read"]
        changed.append(agent)
    directory._snapshot = snapshot.model_copy(update={"agents": changed})
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    failed = core.group_provisioning_service.get_plan(queued.id)
    assert failed.status == "failed"
    assert expected_error in failed.last_error
    assert failed.external_group_id is None
    assert failed.steps[-1].status == "skipped"


def test_queued_plan_goal_budget_welcome_and_registered_context_are_frozen(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "frozen-goal.db")
    queued, selected = _queued_budget_team(core)
    revised_brief = selected.brief.model_copy(deep=True)
    revised_brief.goal = "改为设计新的营销海报"
    revised_brief.constraints.max_estimated_cost = 0
    latest = core.group_formation_service.apply_feedback(selected.id, {
        "expectedRevision": selected.revision, "actorId": "alice", "text": "预算改为0元",
    }, brief_override=revised_brief)
    assert latest.brief.goal != selected.brief.goal
    assert latest.brief.constraints.max_estimated_cost == 0
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    active = core.group_provisioning_service.get_plan(queued.id)
    assert active.status == "active"
    frozen = core.group_provisioning_service.get_plan_session_snapshot(active)
    assert frozen.revision == selected.revision
    assert frozen.brief.goal == selected.brief.goal
    assert frozen.brief.constraints.max_estimated_cost == 6
    group = core.group_provisioning_service.adapter.inspect_group(active.external_group_id)
    assert selected.brief.goal in group["messages"][0]["content"]
    assert revised_brief.goal not in group["messages"][0]["content"]
    metadata = core.get_runtime(active.group_key).metadata["formationInput"]
    assert metadata["goal"] == selected.brief.goal
    assert metadata["sessionRevision"] == selected.revision
    assert metadata["constraints"]["maxEstimatedCost"] == 6


def test_team_required_agent_ids_are_enforced_before_plan_creation(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "required-ids.db")
    queued, selected = _queued_budget_team(core)
    selected.brief.required_agent_ids = ["agent-reviewer"]
    with pytest.raises(ProvisioningStateError, match="required_agent_missing"):
        core.group_provisioning_service._selected_agents(selected)


def test_legacy_queued_plan_without_provable_snapshot_does_not_use_latest_session(tmp_path: Path):
    core = GMAgentCoreService(db_path=tmp_path / "legacy-snapshot.db")
    queued = _queued(core)
    with core.store._connection() as connection:
        connection.execute("UPDATE group_provisioning_plan SET adapter_payload_json='{}' WHERE id=?", (queued.id,))
    asyncio.run(GroupProvisioningWorker(core.group_provisioning_service).run_once())
    failed = core.group_provisioning_service.get_plan(queued.id)
    assert failed.status == "failed"
    assert "approved_input_snapshot_missing_requires_new_plan" in failed.last_error
    assert failed.external_group_id is None
