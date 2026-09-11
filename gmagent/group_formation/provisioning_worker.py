from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from typing import Any, Callable

from ..integration_store import ProvisioningLeaseConflictError
from .provisioning import (
    ExternalGroup,
    GroupProvisioningService,
    ProvisioningAdapterError,
    ProvisioningOperationLookup,
    ProvisioningStateError,
    _now,
)
from .schema import GroupProvisioningPlan


logger = logging.getLogger(__name__)
_STEPS = (
    "create_external_group", "add_agents", "send_welcome", "register_runtime_group",
)
_TERMINAL = {"active", "failed", "needs_reconciliation", "cancelled"}


class _UnknownOutcome(RuntimeError):
    pass


class GroupProvisioningWorker:
    """Recoverable execution using the dedicated storage queue, never an IM queue.

    A synchronously implemented adapter runs in a thread. Lease renewal and
    fencing prohibit a stale owner from starting another operation or recording
    a result. An already dispatched remote call cannot be cancelled by a local
    lease: its adapter must reconcile it or guarantee concurrent same-key
    idempotency. Otherwise recovery stops at needs_reconciliation.

    on_plan_update must durably enqueue its delivery with a stable deduplication
    key (for example plan ID + revision). A terminal job is only completed after
    this callback succeeds, so a crash between plan persistence and notification
    is recovered without repeating external effects.
    """

    def __init__(
        self,
        service: GroupProvisioningService,
        *,
        poll_interval_seconds: float = 0.5,
        lease_seconds: float = 30,
        max_attempts: int = 3,
        retry_delay_seconds: float = 1,
        step_timeout_seconds: float = 30,
        notification_timeout_seconds: float = 10,
        on_plan_update: Callable[[GroupProvisioningPlan], Any] | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.service = service
        self.store = service.store
        self.poll_interval_seconds = max(0.01, poll_interval_seconds)
        self.lease_seconds = max(0.1, lease_seconds)
        self.max_attempts = max(1, max_attempts)
        self.retry_delay_seconds = max(0, retry_delay_seconds)
        self.step_timeout_seconds = max(0.01, step_timeout_seconds)
        self.notification_timeout_seconds = max(0.01, notification_timeout_seconds)
        self.on_plan_update = on_plan_update
        self.worker_id = worker_id or f"provisioner_{uuid.uuid4().hex}"
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._run_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            # A core may be reused by successive ASGI lifespan loops.
            self._stop = asyncio.Event()
            self._run_lock = asyncio.Lock()
            self._task = asyncio.create_task(self._run(), name=self.worker_id)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                processed = await self.run_once()
            except Exception:
                logger.exception("Provisioning worker iteration failed")
                processed = False
            if not processed:
                try:
                    await asyncio.wait_for(self._stop.wait(), self.poll_interval_seconds)
                except TimeoutError:
                    pass

    async def run_once(self) -> bool:
        async with self._run_lock:
            job = await asyncio.to_thread(
                self.store.claim_group_provisioning_job,
                worker_id=self.worker_id, lease_seconds=self.lease_seconds,
            )
            if job is None:
                return False
            lost = asyncio.Event()
            heartbeat = asyncio.create_task(self._heartbeat(job, lost))
            try:
                plan = await asyncio.to_thread(self.service._load_plan, job["plan_id"])
                if plan.status not in _TERMINAL:
                    plan = await self._execute(plan, job, lost)
                if plan.status in _TERMINAL:
                    await self._renew(job, lost)
                    await self._notify(plan)
                    await self._finish_job(job, lost)
            except ProvisioningLeaseConflictError:
                # In-flight results belong to the new owner; never compensate
                # or overwrite them from this expired owner.
                logger.info("Provisioning lease lost for %s", job["plan_id"])
            except Exception as exc:
                # Includes notification failures: the persisted terminal plan is
                # replayed on the next claim; no provisioning steps are repeated.
                try:
                    await self._finish_job(job, lost, retry=True, error=str(exc)[:2000])
                except ProvisioningLeaseConflictError:
                    pass
                logger.warning("Provisioning job deferred for %s: %s", job["plan_id"], exc)
            finally:
                lost.set()
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            return True

    async def _heartbeat(self, job: dict, lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(self.lease_seconds / 3)
            try:
                await self._renew(job, lost)
            except Exception:
                lost.set()
                return

    async def _renew(self, job: dict, lost: asyncio.Event) -> None:
        if lost.is_set():
            raise ProvisioningLeaseConflictError(job["plan_id"])
        try:
            await asyncio.to_thread(
                self.store.renew_group_provisioning_job, job["plan_id"],
                worker_id=self.worker_id, lease_token=job["lease_token"],
                lease_seconds=self.lease_seconds,
            )
        except Exception:
            lost.set()
            raise

    async def _finish_job(
        self, job: dict, lost: asyncio.Event, *, retry: bool = False, error: str | None = None,
    ) -> None:
        await self._renew(job, lost)
        await asyncio.to_thread(
            self.store.finish_group_provisioning_job, job["plan_id"],
            worker_id=self.worker_id, lease_token=job["lease_token"],
            retry_after_seconds=self.retry_delay_seconds if retry else None, error=error,
        )

    async def _checkpoint(
        self, plan: GroupProvisioningPlan, job: dict, lost: asyncio.Event, event_type: str,
    ) -> GroupProvisioningPlan:
        await self._renew(job, lost)
        prior_revision = plan.revision
        updated = plan.model_copy(deep=True)
        updated.revision += 1
        updated.updated_at = _now()
        record = await asyncio.to_thread(
            self.store.update_group_provisioning_plan,
            plan=self.service._plan_record(updated), expected_revision=prior_revision,
            execution_lease={"worker_id": self.worker_id, "lease_token": job["lease_token"]},
            event=self.service._event_record(updated, event_type=event_type,
                actor_id="system", source_message_id=None,
                payload={"workerId": self.worker_id, "leaseToken": job["lease_token"]}),
        )
        return GroupProvisioningPlan.model_validate(record)

    async def _notify(self, plan: GroupProvisioningPlan) -> None:
        if self.on_plan_update is None:
            return
        async def deliver():
            if inspect.iscoroutinefunction(self.on_plan_update):
                await self.on_plan_update(plan)
            else:
                result = await asyncio.to_thread(self.on_plan_update, plan)
                if inspect.isawaitable(result):
                    await result
        await asyncio.wait_for(deliver(), timeout=self.notification_timeout_seconds)

    async def _call(
        self, function: Callable, *args, job: dict, lost: asyncio.Event, **kwargs,
    ) -> Any:
        await self._renew(job, lost)
        def invoke_owned():
            if lost.is_set():
                raise ProvisioningLeaseConflictError(job["plan_id"])
            self.store.renew_group_provisioning_job(
                job["plan_id"], worker_id=self.worker_id, lease_token=job["lease_token"],
                lease_seconds=self.lease_seconds,
            )
            return function(*args, **kwargs)
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(invoke_owned), timeout=self.step_timeout_seconds,
            )
        except TimeoutError as exc:
            raise ProvisioningAdapterError(
                "adapter_step_deadline_exceeded", outcome_unknown=True,
            ) from exc
        # Calling thread cancellation does not cancel remote work. Ownership is
        # checked again before interpreting its result or starting the next step.
        await self._renew(job, lost)
        return result

    async def _execute(
        self, plan: GroupProvisioningPlan, job: dict, lost: asyncio.Event,
    ) -> GroupProvisioningPlan:
        if plan.adapter_name != self.service.adapter.name or plan.adapter_mode != self.service.adapter.mode:
            return await self._uncertain(plan, job, lost, "adapter_identity_changed")
        if plan.adapter_payload.get("execution", {}).get("phase") == "compensating":
            return await self._compensate(plan, job, lost)
        plan.status = "provisioning"
        plan.attempts += 1
        plan = await self._checkpoint(plan, job, lost, "provisioning_started")
        for step_name in _STEPS:
            step = self.service._step(plan, step_name)
            if step.status == "succeeded":
                continue
            try:
                # A directory change while queued or between steps is checked
                # before any new effect. It cannot silently invite stale agents.
                agents = await asyncio.to_thread(self.service._selected_agents_for_plan, plan)
            except Exception as exc:
                if step.status == "running":
                    return await self._uncertain(plan, job, lost,
                        f"validation_failed_while_previous_outcome_unknown:{exc}")
                return await self._known_failure(plan, step_name, job, lost,
                    ProvisioningAdapterError(str(exc), retryable=not isinstance(exc, ProvisioningStateError)))
            was_running = step.status == "running"
            try:
                if was_running:
                    lookup = await self._lookup(plan, step_name, job, lost)
                    if lookup.status == "applied":
                        plan = await self._record_result(plan, step_name, lookup.result, job, lost)
                        continue
                    if lookup.status != "not_applied" and (
                            plan.adapter_payload.get("execution", {}).get("reconcileOnly")
                            or not self._idempotent(step_name)):
                        raise _UnknownOutcome(f"unconfirmed_previous_attempt:{step_name}")
                    plan.adapter_payload.setdefault("execution", {}).pop("reconcileOnly", None)
                self.service._start_step(plan, step_name)
                plan = await self._checkpoint(plan, job, lost, "provisioning_step_started")
                result = await self._invoke(plan, step_name, agents, job, lost)
                plan = await self._record_result(plan, step_name, result, job, lost)
            except ProvisioningLeaseConflictError:
                raise
            except Exception as exc:
                if isinstance(exc, ProvisioningAdapterError) and not exc.outcome_unknown:
                    return await self._known_failure(plan, step_name, job, lost, exc)
                # Timeouts and generic exceptions do not prove absence of the
                # external effect. Reconcile before either retrying or deleting.
                try:
                    lookup = await self._lookup(plan, step_name, job, lost)
                except ProvisioningLeaseConflictError:
                    raise
                except Exception:
                    lookup = ProvisioningOperationLookup("unknown")
                if lookup.status == "applied":
                    plan = await self._record_result(plan, step_name, lookup.result, job, lost)
                    continue
                allow_idempotent_retry = (self._idempotent(step_name)
                    and not plan.adapter_payload.get("execution", {}).get("reconcileOnly"))
                if (lookup.status == "not_applied" or allow_idempotent_retry) and job["attempts"] < self.max_attempts:
                    # Keep running: next owner must reconcile, or use the same
                    # key under the adapter's concurrent-idempotency guarantee.
                    plan.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                    plan.status = "queued"
                    plan = await self._checkpoint(plan, job, lost, "provisioning_retry_scheduled")
                    await self._finish_job(job, lost, retry=True, error=plan.last_error)
                    return plan
                return await self._uncertain(plan, job, lost, str(exc))
        plan.status = "active"
        plan.last_error = None
        plan.completed_at = _now()
        plan.adapter_payload.setdefault("execution", {}).update({"phase": "completed", "failureKind": None})
        return await self._checkpoint(plan, job, lost, "provisioning_completed")

    def _idempotent(self, step_name: str) -> bool:
        if step_name == "register_runtime_group":
            return bool(getattr(self.service, "registrar_idempotent", False)) or self.service.group_registrar is None
        return step_name in getattr(self.service.adapter, "idempotent_steps", ())

    async def _lookup(self, plan: GroupProvisioningPlan, step_name: str, job: dict, lost: asyncio.Event):
        if step_name == "register_runtime_group":
            return ProvisioningOperationLookup("unknown")
        lookup = getattr(self.service.adapter, "lookup_operation", None)
        if lookup is None:
            return ProvisioningOperationLookup("unknown")
        result = await self._call(lookup, plan, step_name,
            idempotency_key=self.service._step_key(plan, step_name), job=job, lost=lost)
        if not isinstance(result, ProvisioningOperationLookup) or result.status not in {"applied", "not_applied", "unknown"}:
            raise ValueError("invalid_provisioning_lookup_result")
        if result.status == "applied":
            valid = (isinstance(result.result, ExternalGroup) and bool(result.result.external_group_id)
                     if step_name == "create_external_group" else isinstance(result.result, dict))
            if not valid:
                return ProvisioningOperationLookup("unknown")
        return result

    async def _invoke(self, plan: GroupProvisioningPlan, step_name: str, agents: list, job: dict, lost: asyncio.Event):
        key = self.service._step_key(plan, step_name)
        adapter = self.service.adapter
        if step_name == "create_external_group":
            return await self._call(adapter.create_group, plan, idempotency_key=key, job=job, lost=lost)
        if not plan.external_group_id:
            raise _UnknownOutcome("missing_external_group_id")
        if step_name == "add_agents":
            return await self._call(adapter.add_agents, plan.external_group_id, agents,
                idempotency_key=key, job=job, lost=lost)
        if step_name == "send_welcome":
            return await self._call(adapter.send_welcome, plan.external_group_id,
                self.service._welcome_message(plan, agents), idempotency_key=key, job=job, lost=lost)
        if self.service.group_registrar is not None:
            return await self._call(self.service.group_registrar, plan, agents,
                plan.external_group_id, job=job, lost=lost)
        return {}

    async def _record_result(self, plan: GroupProvisioningPlan, step_name: str, result: Any, job: dict, lost: asyncio.Event):
        if step_name == "create_external_group":
            if not isinstance(result, ExternalGroup) or not result.external_group_id:
                raise _UnknownOutcome("invalid_external_group_result")
            plan.external_group_id = result.external_group_id
            # Adapter metadata is untrusted and cannot overwrite execution state.
            plan.adapter_payload["external"] = result.metadata
            detail = {"externalGroupId": result.external_group_id}
        else:
            if not isinstance(result, dict):
                raise _UnknownOutcome(f"invalid_step_result:{step_name}")
            detail = result
        if step_name == "register_runtime_group":
            plan.group_key = str(detail["groupKey"]) if detail.get("groupKey") else None
            plan.adapter_payload["registration"] = detail
        self.service._finish_step(plan, step_name, detail=detail)
        plan.adapter_payload.setdefault("execution", {}).pop("reconcileOnly", None)
        return await self._checkpoint(plan, job, lost, "provisioning_step_completed")

    async def _known_failure(self, plan: GroupProvisioningPlan, step_name: str, job: dict, lost: asyncio.Event, exc: ProvisioningAdapterError):
        step = self.service._step(plan, step_name)
        step.status = "failed"
        step.error = str(exc)[:1000]
        step.completed_at = _now()
        plan.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        execution = plan.adapter_payload.setdefault("execution", {})
        execution["failureKind"] = "retryable" if exc.retryable else "permanent"
        if exc.retryable and job["attempts"] < self.max_attempts:
            plan.status = "queued"
            plan = await self._checkpoint(plan, job, lost, "provisioning_retry_scheduled")
            await self._finish_job(job, lost, retry=True, error=plan.last_error)
            return plan
        execution["phase"] = "compensating"
        plan = await self._checkpoint(plan, job, lost, "provisioning_failed")
        return await self._compensate(plan, job, lost)

    async def _uncertain(self, plan: GroupProvisioningPlan, job: dict, lost: asyncio.Event, error: str):
        plan.status = "needs_reconciliation"
        plan.last_error = error[:2000]
        execution = plan.adapter_payload.setdefault("execution", {})
        resume_phase = "compensating" if execution.get("phase") == "compensating" else execution.get("resumePhase", "executing")
        execution.update({"phase": "paused", "resumePhase": resume_phase,
                          "failureKind": "unknown_outcome"})
        return await self._checkpoint(plan, job, lost, "provisioning_reconciliation_required")

    async def _compensate(self, plan: GroupProvisioningPlan, job: dict, lost: asyncio.Event):
        name = "compensate_external_group"
        step = self.service._step(plan, name)
        if not plan.external_group_id:
            step.status = "skipped"
            step.completed_at = _now()
        elif step.status != "succeeded":
            try:
                result = None
                if step.status == "running":
                    lookup = await self._lookup(plan, name, job, lost)
                    if lookup.status == "applied":
                        result = lookup.result
                    elif lookup.status != "not_applied" and (
                            plan.adapter_payload.get("execution", {}).get("reconcileOnly")
                            or not self._idempotent(name)):
                        return await self._uncertain(plan, job, lost, "unconfirmed_compensation")
                if result is None:
                    self.service._start_step(plan, name)
                    plan = await self._checkpoint(plan, job, lost, "compensation_started")
                    result = await self._call(self.service.adapter.delete_group, plan.external_group_id,
                        idempotency_key=self.service._step_key(plan, name), job=job, lost=lost)
                if not isinstance(result, dict):
                    raise _UnknownOutcome("invalid_compensation_result")
                self.service._finish_step(plan, name, detail=result)
            except ProvisioningLeaseConflictError:
                raise
            except Exception as exc:
                if not isinstance(exc, ProvisioningAdapterError) or exc.outcome_unknown:
                    return await self._uncertain(plan, job, lost, f"compensation_outcome_unknown:{exc}")
                step = self.service._step(plan, name)
                step.status = "failed"
                step.error = str(exc)[:1000]
                step.completed_at = _now()
                plan.adapter_payload.setdefault("execution", {})["failureKind"] = "compensation_failed"
                plan.last_error = f"{plan.last_error}; compensation={exc}"[:2000]
        plan.status = "failed"
        plan.completed_at = _now()
        execution = plan.adapter_payload.setdefault("execution", {})
        execution["phase"] = "completed"
        execution.pop("reconcileOnly", None)
        if self.service._step(plan, name).status in {"succeeded", "skipped"}:
            execution["failureKind"] = "permanent"
        return await self._checkpoint(plan, job, lost, "compensation_completed")
