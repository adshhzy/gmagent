"""Simulator reset admission/publication races, using only temporary SQLite.

No live model, service process, or persistent simulator conversation is used.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import StaleProcessingJobError
from gmagent.scenarios.group_formation_module import GROUP_FORMATION_SCENARIO_TYPE
from test_group_formation_participants_core import core_fixture
from test_participant_continuation_integration import message, stored


def current_message(index, text, *, live_parse=False):
    payload = message(index, text, live_parse=live_parse).model_dump(by_alias=True)
    payload["timestamp"] = datetime.now(UTC).isoformat()
    return IMMessageEvent.model_validate(payload)


def ensure_runtime(core, event):
    return core.ensure_group(
        tenant_id=event.tenant_id,
        platform=event.platform,
        group_id=event.conversation.id,
        group_members=[member.model_dump(by_alias=True) for member in event.members],
    )


def claim_event(core, runtime, event, worker):
    core.store.submit_im_event(
        group_key=runtime.group_key,
        payload=event.model_dump(by_alias=True),
        debounce_ms=0,
    )
    job = core.store.claim_processing_job(worker_id=worker)
    assert job is not None
    return job


def test_claimed_job_deleted_by_reset_is_rejected_before_dispatch(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = current_message(1, "拉韩舟建一个销售复盘群")
        runtime = ensure_runtime(core, origin)
        job = claim_event(core, runtime, origin, "stale-worker")
        assert core.store.processing_job_is_current(job["id"], worker_id="stale-worker")
        await core.reset_group(runtime.group_key)
        dispatch = AsyncMock(side_effect=AssertionError("deleted job reached formation"))
        generic = AsyncMock(side_effect=AssertionError("deleted job reached generic intent"))
        with patch.object(core.special_scenario_gateway, "dispatch_module_async", dispatch), \
                patch.object(core, "ingest_im_event", generic):
            with pytest.raises(StaleProcessingJobError):
                await core.ingest_group_formation_event(
                    origin, fallback_to_core=True,
                    processing_job_id=job["id"], processing_worker_id="stale-worker",
                )
        dispatch.assert_not_awaited()
        generic.assert_not_awaited()
        context = core._scenario_dispatch_context(runtime, origin)
        assert core.participant_formation_service.repository.load(context) is None
        assert core.store.list_outbox(group_key=runtime.group_key, status=None) == []
        assert runtime.engine.store.messages == []

        # Admission fencing must not prevent genuinely new jobs after reset.
        fresh = current_message(2, "拉韩舟建一个成本复盘群")
        fresh_job = claim_event(core, runtime, fresh, "fresh-worker")
        result = await core.ingest_group_formation_event(
            fresh, processing_job_id=fresh_job["id"], processing_worker_id="fresh-worker",
        )
        assert result["handled"] is True
        assert result["analysis"]["groupDraft"]["revision"] == 1
        assert result["emittedOutboxIds"]

    asyncio.run(run())


@pytest.mark.parametrize("queued", [False, True])
def test_reset_fences_first_inflight_request_without_any_existing_draft(tmp_path, monkeypatch, queued):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = current_message(1, "拉韩舟建一个销售复盘群")
        runtime = ensure_runtime(core, origin)
        context = core._scenario_dispatch_context(runtime, origin)
        repository = core.participant_formation_service.repository
        assert repository.load(context) is None
        kwargs = {}
        if queued:
            job = claim_event(core, runtime, origin, "first-worker")
            kwargs = {"processing_job_id": job["id"], "processing_worker_id": "first-worker"}
        entered, release = asyncio.Event(), asyncio.Event()

        async def preparing(*args, **kwargs):
            entered.set()
            await release.wait()
            return None

        monkeypatch.setattr(core.participant_formation_service, "prepare_agent_recommendation", preparing)
        with patch.object(core, "ingest_im_event", side_effect=AssertionError("stale first request fell through")):
            pending = asyncio.create_task(core.ingest_group_formation_event(
                origin, fallback_to_core=True, **kwargs,
            ))
            await asyncio.wait_for(entered.wait(), 2)
            await core.reset_group(runtime.group_key)
            release.set()
            result = await asyncio.wait_for(pending, 2)
        assert result["discarded"] is True
        assert result["reason"] == "participant_group_reset"
        assert result["emittedOutboxIds"] == []
        assert repository.group_generation(runtime.group_key) == 1
        current_context = core._scenario_dispatch_context(runtime, origin)
        assert repository.load(current_context) is None
        assert repository.load_receipt(current_context, origin.message_id) is None
        assert core.store.list_outbox(group_key=runtime.group_key, status=None) == []
        assert runtime.engine.store.messages == []

    asyncio.run(run())


def test_weak_unrelated_chat_still_falls_through_once_without_refreshing_draft(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        origin = current_message(1, "拉韩舟建一个销售复盘群")
        first = await core.ingest_group_formation_event(origin)
        before = stored(core, first, origin).model_dump()
        parser = AsyncMock(return_value=(OperationResult(route="unrelated"), {}))
        monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", parser)
        generic = AsyncMock(return_value={"ordinary": True})
        with patch.object(core, "ingest_im_event", generic):
            result = await core.ingest_group_formation_event(
                current_message(2, "周末想去海边散散心", live_parse=True), fallback_to_core=True,
            )
        assert result == {"ordinary": True}
        parser.assert_awaited_once()
        generic.assert_awaited_once()
        assert GROUP_FORMATION_SCENARIO_TYPE in generic.await_args.kwargs["excluded_special_scenario_types"]
        assert stored(core, first, origin).model_dump() == before

    asyncio.run(run())


def test_reset_queued_before_generic_fallback_invalidates_old_direct_request(tmp_path, monkeypatch):
    """The generation must be rechecked after waiting for generic's group lock."""
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        event = current_message(1, "周末想去海边散散心")
        runtime = ensure_runtime(core, event)
        entered, release, fallback_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original_ingest = core.ingest_im_event

        async def dispatch(*args, **kwargs):
            entered.set()
            await release.wait()
            return None

        async def generic(*args, **kwargs):
            fallback_started.set()
            return await original_ingest(*args, **kwargs)

        engine = AsyncMock(return_value={})
        with patch.object(core.special_scenario_gateway, "dispatch_module_async", dispatch), \
                patch.object(core, "ingest_im_event", generic), \
                patch.object(core, "_special_scenario_analysis_async", AsyncMock(return_value=None)), \
                patch.object(runtime.engine, "ingest_message", engine):
            pending = asyncio.create_task(core.ingest_group_formation_event(event, fallback_to_core=True))
            await asyncio.wait_for(entered.wait(), 2)
            # Represent another ordinary request holding the group lock. Reset
            # enters the lock queue first; fallback queues behind it after its
            # optimistic generation check outside that lock.
            await runtime.lock.acquire()
            reset = asyncio.create_task(core.reset_group(runtime.group_key))
            await asyncio.sleep(0)
            release.set()
            try:
                await asyncio.wait_for(fallback_started.wait(), 2)
            finally:
                runtime.lock.release()
            await asyncio.wait_for(reset, 2)
            result = await asyncio.wait_for(pending, 2)
        assert result.get("discarded") is True
        assert result["reason"] == "participant_group_reset"
        assert result["emittedOutboxIds"] == []
        engine.assert_not_awaited()
        assert core.store.list_outbox(group_key=runtime.group_key, status=None) == []
        assert runtime.metadata.get("lastEventId") is None

    asyncio.run(run())


def test_reset_queued_before_card_publication_discards_already_computed_result(tmp_path, monkeypatch):
    """Even a completed draft mutation must not publish after reset wins lock."""
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        event = current_message(1, "拉韩舟建一个销售复盘群")
        runtime = ensure_runtime(core, event)
        computed, release = asyncio.Event(), asyncio.Event()
        original_dispatch = core.special_scenario_gateway.dispatch_module_async

        async def dispatch(*args, **kwargs):
            result = await original_dispatch(*args, **kwargs)
            assert result is not None
            computed.set()
            await release.wait()
            return result

        with patch.object(core.special_scenario_gateway, "dispatch_module_async", dispatch), \
                patch.object(core, "ingest_im_event", side_effect=AssertionError("old card fell through")):
            pending = asyncio.create_task(core.ingest_group_formation_event(event, fallback_to_core=True))
            await asyncio.wait_for(computed.wait(), 2)
            context = core._scenario_dispatch_context(runtime, event)
            assert core.participant_formation_service.repository.load(context) is not None
            await runtime.lock.acquire()
            reset = asyncio.create_task(core.reset_group(runtime.group_key))
            await asyncio.sleep(0)
            release.set()
            # Give publication its turn to observe generation 0 and queue
            # behind reset, while this test still owns the group lock.
            await asyncio.sleep(0)
            runtime.lock.release()
            await asyncio.wait_for(reset, 2)
            result = await asyncio.wait_for(pending, 2)
        assert result["discarded"] is True
        assert result["emittedOutboxIds"] == []
        context = core._scenario_dispatch_context(runtime, event)
        assert core.participant_formation_service.repository.load(context) is None
        assert core.store.list_outbox(group_key=runtime.group_key, status=None) == []
        assert runtime.engine.store.messages == []

    asyncio.run(run())


@pytest.mark.parametrize("via_formation", [False, True])
def test_new_ordinary_request_after_reset_still_reaches_generic_engine(tmp_path, monkeypatch, via_formation):
    core = core_fixture(tmp_path, monkeypatch)

    async def run():
        event = current_message(1, "周末想去海边散散心")
        runtime = ensure_runtime(core, event)
        await core.reset_group(runtime.group_key)
        engine = AsyncMock(return_value={})
        with patch.object(core, "_special_scenario_analysis_async", AsyncMock(return_value=None)), \
                patch.object(runtime.engine, "ingest_message", engine):
            if via_formation:
                result = await core.ingest_group_formation_event(event, fallback_to_core=True)
            else:
                result = await core.ingest_im_event(event)
        assert not result.get("discarded")
        engine.assert_awaited_once()
        assert runtime.metadata["lastEventId"] == event.event_id
        context = core._scenario_dispatch_context(runtime, event)
        assert core.participant_formation_service.repository.load(context) is None

    asyncio.run(run())
