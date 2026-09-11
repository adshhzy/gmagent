from __future__ import annotations

import asyncio
import copy
import json
import os
import socket
import uuid
from contextlib import suppress
from typing import Any

from .batch_intent import BatchIntentValidationError
from .core_service import GMAgentCoreService, OutOfOrderEventError
from .integration_schema import IMMessageEvent
from .integration_store import StaleProcessingJobError
from .openai_compatible_chat import StructuredOutputError
from .runtime_policy import ensure_mock_allowed
from .storage import IntegrationStorage


class AsyncIMProcessingService:
    """Durable inbox worker with per-group serialization and stale-result guards."""

    def __init__(
        self,
        core: GMAgentCoreService,
        *,
        store: IntegrationStorage | None = None,
        worker_count: int = 1,
        debounce_ms: int = 1000,
        poll_interval_ms: int = 100,
        lease_seconds: int = 45,
        max_attempts: int = 3,
        worker_prefix: str | None = None,
        batching_enabled: bool = True,
        batch_max_messages: int = 8,
        batch_quiet_window_ms: int | None = None,
        batch_max_wait_ms: int = 3000,
    ) -> None:
        self.core = core
        self.store = store or core.store
        self.worker_count = max(0, worker_count)
        self.debounce_ms = max(0, debounce_ms)
        self.poll_interval = max(0.01, poll_interval_ms / 1000)
        self.lease_seconds = max(5, lease_seconds)
        self.max_attempts = max(1, max_attempts)
        self.batching_enabled = bool(batching_enabled)
        self.batch_max_messages = max(2, min(batch_max_messages, 12))
        self.batch_quiet_window_ms = (
            self.debounce_ms
            if batch_quiet_window_ms is None
            else max(0, batch_quiet_window_ms)
        )
        self.batch_max_wait_ms = max(
            self.batch_quiet_window_ms,
            batch_max_wait_ms,
        )
        prefix = worker_prefix or f"{socket.gethostname()}-{os.getpid()}"
        self.worker_prefix = prefix
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()

    async def submit(self, event: IMMessageEvent) -> dict[str, Any]:
        ensure_mock_allowed(force_mock=event.force_mock)
        runtime = self.core.ensure_group(
            tenant_id=event.tenant_id,
            platform=event.platform,
            group_id=event.conversation.id,
            display_name=event.conversation.name,
            group_members=[
                item.model_dump(by_alias=True)
                for item in event.members
            ],
            metadata=event.conversation.metadata,
        )
        receipt = await asyncio.to_thread(
            self.store.submit_im_event,
            group_key=runtime.group_key,
            payload=event.model_dump(by_alias=True),
            debounce_ms=self.debounce_ms,
            batching_enabled=self.batching_enabled,
            batch_quiet_window_ms=self.batch_quiet_window_ms,
            batch_max_wait_ms=self.batch_max_wait_ms,
        )
        self._wake.set()
        return receipt

    async def get_receipt(self, receipt_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.store.get_processing_receipt,
            receipt_id,
        )

    async def list_receipts(
        self,
        group_key: str,
        *,
        statuses: tuple[str, ...] = ("queued", "processing"),
        scenario_type: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self.store.list_processing_receipts,
            group_key,
            statuses=statuses,
            scenario_type=scenario_type,
            limit=limit,
        )

    async def start(self) -> None:
        if self._tasks or self.worker_count <= 0:
            return
        # FastAPI test/application lifespans may start the same service on a
        # fresh event loop. asyncio primitives are loop-bound once awaited.
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        for index in range(self.worker_count):
            worker_id = f"{self.worker_prefix}-{index}-{uuid.uuid4().hex[:8]}"
            self._tasks.append(
                asyncio.create_task(
                    self._worker_loop(worker_id),
                    name=f"gmagent-im-worker-{index}",
                )
            )

    async def stop(self) -> None:
        if not self._tasks:
            return
        self._stop.set()
        self._wake.set()
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task

    async def process_once(self, worker_id: str = "inline-worker") -> bool:
        if self.batching_enabled:
            jobs = await asyncio.to_thread(
                self.store.claim_processing_batch,
                worker_id=worker_id,
                lease_seconds=self.lease_seconds,
                max_messages=self.batch_max_messages,
            )
            if not jobs:
                return False
            if len(jobs) == 1:
                await self._process_job(jobs[0], worker_id)
            else:
                await self._process_batch(jobs, worker_id)
            return True
        job = await asyncio.to_thread(
            self.store.claim_processing_job,
            worker_id=worker_id,
            lease_seconds=self.lease_seconds,
        )
        if not job:
            return False
        await self._process_job(job, worker_id)
        return True

    async def _process_batch(
        self,
        jobs: list[dict[str, Any]],
        worker_id: str,
    ) -> None:
        job_ids = [str(job["id"]) for job in jobs]
        heartbeat = asyncio.create_task(
            self._heartbeat_batch_loop(job_ids, worker_id)
        )
        try:
            events = [IMMessageEvent.model_validate(job["payload"]) for job in jobs]
            fallback_reason = self._batch_ineligibility_reason(events)
            if fallback_reason is None:
                fallback_reason = self._group_formation_followup_batch_reason(
                    events,
                    origin_group_key=str(jobs[0]["groupKey"]),
                )
            if fallback_reason:
                await self._run_serial_fallback(
                    jobs,
                    worker_id,
                    fallback_reason,
                )
                return
            current = await asyncio.gather(*[
                asyncio.to_thread(
                    self.store.processing_job_is_current,
                    job_id,
                    worker_id=worker_id,
                )
                for job_id in job_ids
            ])
            if not all(current):
                raise StaleProcessingJobError("batch_changed_before_processing")
            await self.core.refresh_runtime(str(jobs[0]["groupKey"]))
            batch_id = str(jobs[0].get("batchId") or f"batch_{uuid.uuid4().hex}")
            await self.core.ingest_im_event_batch(
                events,
                processing_job_ids=job_ids,
                processing_worker_id=worker_id,
                batch_id=batch_id,
            )
        except OutOfOrderEventError as exc:
            await self._resolve_out_of_order_batch(jobs, worker_id, exc)
        except (
            BatchIntentValidationError,
            StructuredOutputError,
            ValueError,
        ) as exc:
            await self._run_serial_fallback(
                jobs,
                worker_id,
                f"{type(exc).__name__}: {exc}",
                failure_meta=getattr(exc, "planner_meta", None),
            )
        except StaleProcessingJobError:
            for job in jobs:
                job_id = str(job["id"])
                if await asyncio.to_thread(
                    self.store.processing_job_is_current,
                    job_id,
                    worker_id=worker_id,
                ):
                    await asyncio.to_thread(
                        self.store.fail_processing_job,
                        job_id,
                        worker_id=worker_id,
                        error="batch_invalidated_while_model_call_was_inflight",
                        max_attempts=self.max_attempts,
                        retry_delay_seconds=0.1,
                    )
                else:
                    await asyncio.to_thread(
                        self.store.supersede_processing_job,
                        job_id,
                        reason="message_changed_while_batch_model_call_was_inflight",
                    )
        except Exception as exc:
            await self._fail_batch(
                jobs,
                worker_id,
                f"{type(exc).__name__}: {exc}",
                retry_base=2.0,
            )
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

    async def _run_serial_fallback(
        self,
        jobs: list[dict[str, Any]],
        worker_id: str,
        reason: str,
        failure_meta: dict[str, Any] | None = None,
    ) -> None:
        await asyncio.to_thread(
            self.store.set_processing_batch_mode,
            [str(job["id"]) for job in jobs],
            worker_id=worker_id,
            analysis_mode="strict_serial_fallback",
            fallback_reason=reason,
            failure_meta=failure_meta,
        )
        events = [IMMessageEvent.model_validate(job["payload"]) for job in jobs]
        if (
            reason not in {
                "group_formation_requires_strict_serial",
                "special_scenario_requires_strict_serial",
            }
            and all(event.event_type == "message.created" for event in events)
        ):
            await self.core.refresh_runtime(str(jobs[0]["groupKey"]))
            batch_id = str(jobs[0].get("batchId") or f"batch_{uuid.uuid4().hex}")
            await self.core.ingest_im_event_batch(
                events,
                processing_job_ids=[str(job["id"]) for job in jobs],
                processing_worker_id=worker_id,
                batch_id=batch_id,
                analysis_mode="strict_serial_fallback",
                fallback_reason=reason,
                failure_meta=failure_meta,
            )
            return
        for job in jobs:
            await self._process_job(job, worker_id)

    async def _fail_batch(
        self,
        jobs: list[dict[str, Any]],
        worker_id: str,
        error: str,
        *,
        retry_base: float,
    ) -> None:
        await asyncio.to_thread(
            self.store.fail_processing_batch,
            [str(job["id"]) for job in jobs],
            worker_id=worker_id,
            error=error,
            max_attempts=self.max_attempts,
            retry_delay_seconds=min(
                10.0,
                retry_base * max(
                    max(1, int(job["attempts"])) for job in jobs
                ),
            ),
        )

    async def _resolve_out_of_order_batch(
        self,
        jobs: list[dict[str, Any]],
        worker_id: str,
        exc: OutOfOrderEventError,
    ) -> None:
        if exc.actual < exc.expected:
            for job in jobs:
                await asyncio.to_thread(
                    self.store.supersede_processing_job,
                    str(job["id"]),
                    reason=(
                        "sequence_already_processed: "
                        f"expected={exc.expected}, actual={exc.actual}"
                    ),
                )
            return
        await self._fail_batch(jobs, worker_id, str(exc), retry_base=0.5)

    @staticmethod
    def _batch_ineligibility_reason(events: list[IMMessageEvent]) -> str | None:
        if len(events) < 2:
            return "batch_too_small"
        if any(event.event_type != "message.created" for event in events):
            return "lifecycle_event_requires_strict_serial"
        group_identity = {
            (event.tenant_id, event.platform, event.conversation.id)
            for event in events
        }
        if len(group_identity) != 1:
            return "group_identity_mismatch"
        if len({event.force_mock for event in events}) != 1:
            return "force_mock_mode_mismatch"
        member_views = {
            json.dumps(
                sorted(
                    (
                        member.model_dump(by_alias=True)
                        for member in event.members
                    ),
                    key=lambda member: str(member.get("id") or ""),
                ),
                ensure_ascii=False,
                sort_keys=True,
            )
            for event in events
        }
        if len(member_views) > 1:
            return "group_member_view_changed"
        sequences = [event.sequence for event in events]
        if any(sequence is None for sequence in sequences):
            if not all(sequence is None for sequence in sequences):
                return "mixed_sequence_availability"
        elif any(
            int(sequences[index]) != int(sequences[index - 1]) + 1
            for index in range(1, len(sequences))
        ):
            return "non_contiguous_sequence"
        if any(
            bool(event.content.metadata.get("disableIntentBatch"))
            for event in events
        ):
            return "message_explicitly_disabled_batching"
        if any(
            event.metadata.get("specialScenarioDispatch")
            for event in events
        ):
            return "special_scenario_dispatch_requires_strict_serial"
        # A possible special scenario must pass through SpecialScenarioGateway
        # one message at a time. This preflight is deliberately rule-only: it
        # prevents the generic intent micro-batch from bypassing the gateway
        # without adding another model call.
        from .group_formation.intent import detect_group_formation_intent
        from .group_formation.llm_interpreter import (
            is_llm_group_formation_candidate,
        )
        from .scenarios.status_collection_trigger import (
            STATUS_SCENARIO_TYPES,
            detect_status_trigger,
        )

        if any(
            event.sender.actor_type == "human"
            and not event.content.attachments
            and (
                detect_group_formation_intent(event.content.text).matched
                or is_llm_group_formation_candidate(event.content.text)
            )
            for event in events
        ):
            return "group_formation_requires_strict_serial"
        if any(
            event.sender.actor_type == "human"
            and not event.content.attachments
            and any(
                detect_status_trigger(
                    event.content.text,
                    scenario_type,
                ).matched
                for scenario_type in STATUS_SCENARIO_TYPES
            )
            for event in events
        ):
            return "special_scenario_requires_strict_serial"
        return None

    def _group_formation_followup_batch_reason(
        self,
        events: list[IMMessageEvent],
        *,
        origin_group_key: str,
    ) -> str | None:
        """Keep replies to a formation session out of the intent micro-batch."""
        from .group_formation.feedback import parse_feedback_patch

        for event in events:
            if event.sender.actor_type != "human" or event.content.attachments:
                continue
            text = event.content.text.strip()
            include_inactive = any(
                marker in text
                for marker in ("恢复", "继续推荐", "接着选", "重新开始")
            )
            session = self.core.group_formation_service.find_session_for_message(
                origin_group_key=origin_group_key,
                requester_id=event.sender.id,
                reply_to_message_id=event.content.reply_to_message_id,
                include_inactive=include_inactive,
            )
            if session is None:
                continue
            patch = parse_feedback_patch(
                text,
                current=session.current_recommendation,
                recommendation_revision=session.recommendation_revision,
            )
            if not patch.ambiguous_references or event.content.reply_to_message_id:
                return "group_formation_requires_strict_serial"
        return None

    async def _worker_loop(self, worker_id: str) -> None:
        while not self._stop.is_set():
            processed = False
            try:
                processed = await self.process_once(worker_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Job-specific errors are recorded inside _process_job. This
                # protects the long-lived worker from an unexpected store error.
                processed = False
            if processed:
                continue
            self._wake.clear()
            try:
                await asyncio.wait_for(
                    self._wake.wait(),
                    timeout=self.poll_interval,
                )
            except TimeoutError:
                pass

    async def _process_job(self, job: dict[str, Any], worker_id: str) -> None:
        job_id = str(job["id"])
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(job_id, worker_id)
        )
        try:
            if not await asyncio.to_thread(
                self.store.processing_job_is_current,
                job_id,
                worker_id=worker_id,
            ):
                await asyncio.to_thread(
                    self.store.supersede_processing_job,
                    job_id,
                    reason="message_version_or_lifecycle_changed_before_processing",
                )
                return
            await self.core.refresh_runtime(str(job["groupKey"]))
            event = IMMessageEvent.model_validate(job["payload"])
            event_type = event.event_type
            if event_type == "message.recalled":
                result = await self.core.apply_message_recall(
                    event,
                    processing_job_id=job_id,
                    processing_worker_id=worker_id,
                )
            elif event_type == "message.edited":
                result = await self._process_edit(event, job_id, worker_id)
            else:
                special_dispatch = event.metadata.get(
                    "specialScenarioDispatch"
                )
                if (
                    isinstance(special_dispatch, dict)
                    and special_dispatch.get("scenarioType")
                    == "collaboration.group_formation"
                ):
                    result = await self.core.ingest_group_formation_event(
                        event,
                        fallback_to_core=bool(
                            special_dispatch.get("fallbackToCore")
                        ),
                        processing_job_id=job_id,
                        processing_worker_id=worker_id,
                    )
                else:
                    result = await self.core.ingest_im_event(
                        event,
                        processing_job_id=job_id,
                        processing_worker_id=worker_id,
                    )
            await asyncio.to_thread(
                self.store.complete_processing_job,
                job_id,
                worker_id=worker_id,
                result=result,
            )
        except StaleProcessingJobError:
            await asyncio.to_thread(
                self.store.supersede_processing_job,
                job_id,
                reason="message_changed_while_model_call_was_inflight",
            )
        except OutOfOrderEventError as exc:
            if exc.actual < exc.expected:
                await asyncio.to_thread(
                    self.store.supersede_processing_job,
                    job_id,
                    reason=(
                        "sequence_already_processed: "
                        f"expected={exc.expected}, actual={exc.actual}"
                    ),
                )
            else:
                await asyncio.to_thread(
                    self.store.fail_processing_job,
                    job_id,
                    worker_id=worker_id,
                    error=str(exc),
                    max_attempts=self.max_attempts,
                    retry_delay_seconds=min(
                        5.0,
                        0.5 * max(1, int(job["attempts"])),
                    ),
                )
        except Exception as exc:
            await asyncio.to_thread(
                self.store.fail_processing_job,
                job_id,
                worker_id=worker_id,
                error=f"{type(exc).__name__}: {exc}",
                max_attempts=self.max_attempts,
                retry_delay_seconds=min(10.0, 2 ** max(0, int(job["attempts"]) - 1)),
            )
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

    async def _process_edit(
        self,
        event: IMMessageEvent,
        job_id: str,
        worker_id: str,
    ) -> dict[str, Any]:
        previous_version = (
            event.previous_message_version
            or max(1, event.message_version - 1)
        )
        recall_payload = event.model_dump(by_alias=True)
        recall_payload.update({
            "eventId": f"edit-invalidate:{event.event_id}",
            "eventType": "message.recalled",
            "messageVersion": previous_version,
            "previousMessageVersion": None,
            "sequence": None,
            "content": {
                "contentType": "text",
                "text": "",
                "mentions": [],
                "attachments": [],
                "metadata": {"syntheticForEdit": event.event_id},
            },
        })
        recall_event = IMMessageEvent.model_validate(recall_payload)
        invalidation = await self.core.apply_message_recall(
            recall_event,
            processing_job_id=job_id,
            processing_worker_id=worker_id,
        )
        if not await asyncio.to_thread(
            self.store.processing_job_is_current,
            job_id,
            worker_id=worker_id,
        ):
            raise StaleProcessingJobError(job_id)
        create_payload = copy.deepcopy(event.model_dump(by_alias=True))
        create_payload["eventType"] = "message.created"
        create_event = IMMessageEvent.model_validate(create_payload)
        result = await self.core.ingest_im_event(
            create_event,
            processing_job_id=job_id,
            processing_worker_id=worker_id,
        )
        result["eventType"] = "message.edited"
        result["editInvalidation"] = invalidation.get("affected", {})
        return result

    async def _heartbeat_loop(self, job_id: str, worker_id: str) -> None:
        interval = max(2.0, self.lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            alive = await asyncio.to_thread(
                self.store.heartbeat_processing_job,
                job_id,
                worker_id=worker_id,
                lease_seconds=self.lease_seconds,
            )
            if not alive:
                return

    async def _heartbeat_batch_loop(
        self,
        job_ids: list[str],
        worker_id: str,
    ) -> None:
        interval = max(2.0, self.lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            alive = await asyncio.gather(*[
                asyncio.to_thread(
                    self.store.heartbeat_processing_job,
                    job_id,
                    worker_id=worker_id,
                    lease_seconds=self.lease_seconds,
                )
                for job_id in job_ids
            ])
            if not all(alive):
                return


__all__ = ["AsyncIMProcessingService"]
