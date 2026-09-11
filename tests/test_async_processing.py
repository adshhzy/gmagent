from __future__ import annotations

import asyncio
import copy
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.async_processing import AsyncIMProcessingService
from gmagent.batch_intent import BatchIntentValidationError
from gmagent.core_service import GMAgentCoreService, group_key_for
from gmagent.integration_schema import IMMessageEvent
from gmagent.integration_store import StaleProcessingJobError


def _event(
    event_id: str,
    message_id: str,
    *,
    event_type: str = "message.created",
    version: int = 1,
    previous_version: int | None = None,
    text: str = "请整理本周项目风险并形成报告",
    group_id: str = "group-async",
    sequence: int | None = None,
) -> IMMessageEvent:
    payload = {
        "eventId": event_id,
        "eventType": event_type,
        "tenantId": "tenant-a",
        "platform": "test-im",
        "conversation": {"id": group_id, "name": "异步测试群"},
        "messageId": message_id,
        "messageVersion": version,
        "sender": {
            "id": "alice",
            "displayName": "Alice",
            "actorType": "human",
            "roles": ["member"],
        },
        "content": {"text": text},
        "timestamp": "2026-07-25T10:00:00Z",
        "forceMock": True,
    }
    if previous_version is not None:
        payload["previousMessageVersion"] = previous_version
    if sequence is not None:
        payload["sequence"] = sequence
    return IMMessageEvent.model_validate(payload)


@pytest.fixture
def async_components():
    with tempfile.TemporaryDirectory() as temp_dir:
        core = GMAgentCoreService(db_path=Path(temp_dir) / "gmagent.db")
        service = AsyncIMProcessingService(
            core,
            worker_count=0,
            debounce_ms=0,
            poll_interval_ms=10,
        )
        yield core, service


def test_submit_is_durable_idempotent_and_completes_in_worker(async_components) -> None:
    core, service = async_components
    event = _event("evt-1", "msg-1")

    first = asyncio.run(service.submit(event))
    duplicate = asyncio.run(service.submit(event))

    assert first["status"] == "queued"
    assert duplicate["receiptId"] == first["receiptId"]
    assert duplicate["duplicate"] is True
    assert core.state(first["groupKey"])["messages"] == []

    assert asyncio.run(service.process_once("worker-a")) is True
    receipt = asyncio.run(service.get_receipt(first["receiptId"]))
    assert receipt["status"] == "completed"
    assert receipt["attempts"] == 1
    assert receipt["jobId"]
    assert receipt["workerId"] == "worker-a"
    assert receipt["startedAt"]
    assert receipt["completedAt"]
    assert [item["id"] for item in core.state(first["groupKey"])["messages"]] == [
        "msg-1"
    ]


def test_processing_overview_can_be_scoped_to_one_group(async_components) -> None:
    core, service = async_components
    first = asyncio.run(service.submit(_event("evt-a", "msg-a")))
    second = asyncio.run(service.submit(_event(
        "evt-b",
        "msg-b",
        group_id="group-b",
    )))

    assert core.store.processing_overview()["pendingTotal"] == 2
    assert core.store.processing_overview(first["groupKey"])["pendingTotal"] == 1
    assert core.store.processing_overview(second["groupKey"])["pendingTotal"] == 1


def test_consistent_state_waits_for_inflight_group_transaction(async_components) -> None:
    core, _service = async_components
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="group-consistent-read",
        display_name="一致性读取测试群",
    )

    async def exercise() -> None:
        before = copy.deepcopy(runtime.engine.snapshot())
        async with runtime.lock:
            runtime.engine.store.messages.append({
                "id": "speculative-message",
                "groupId": runtime.group_id,
                "author": "Alice",
                "text": "尚未提交的批内消息",
                "timestamp": "2026-07-25T10:00:00Z",
            })
            reader = asyncio.create_task(core.state_consistent(runtime.group_key))
            await asyncio.sleep(0)
            assert not reader.done()
            runtime.engine.store.restore(before)
        state = await reader
        assert state["messages"] == []

    asyncio.run(exercise())


def test_same_message_version_with_new_transport_event_id_is_idempotent(
    async_components,
) -> None:
    _core, service = async_components
    first = asyncio.run(service.submit(_event("evt-original", "msg-logical")))
    duplicate = asyncio.run(
        service.submit(_event("evt-connector-retry", "msg-logical"))
    )

    assert duplicate["receiptId"] == first["receiptId"]
    assert duplicate["duplicate"] is True
    assert duplicate["duplicateBy"] == "message_version"


def test_same_message_version_with_changed_content_is_rejected(
    async_components,
) -> None:
    _core, service = async_components
    asyncio.run(service.submit(_event("evt-original", "msg-conflict")))

    with pytest.raises(ValueError, match="message_version_payload_conflict"):
        asyncio.run(service.submit(_event(
            "evt-conflicting-retry",
            "msg-conflict",
            text="同一版本却变更了正文",
        )))


def test_production_api_rejects_force_mock_before_enqueue(
    async_components,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core, service = async_components
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "production")
    monkeypatch.delenv("GM_AGENT_MOCK_LLM", raising=False)
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/im/events",
            json=_event("evt-prod-mock", "msg-prod-mock").model_dump(
                by_alias=True
            ),
        )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "production_mock_disabled"
    assert core.store.processing_overview()["pendingTotal"] == 0


def test_only_one_job_per_group_can_be_leased(async_components) -> None:
    core, service = async_components
    first = asyncio.run(service.submit(_event("evt-1", "msg-1")))
    asyncio.run(service.submit(_event("evt-2", "msg-2")))

    job = core.store.claim_processing_job(worker_id="worker-a")
    assert job is not None
    assert core.store.claim_processing_job(worker_id="worker-b") is None

    core.store.complete_processing_job(
        job["id"],
        worker_id="worker-a",
        result={"ok": True},
    )
    second_job = core.store.claim_processing_job(worker_id="worker-b")
    assert second_job is not None
    assert second_job["receiptId"] != first["receiptId"]


def test_retry_backoff_blocks_later_same_group_sequence(async_components) -> None:
    core, service = async_components
    first = asyncio.run(
        service.submit(_event("evt-retry-head", "msg-retry-head", sequence=1))
    )
    asyncio.run(
        service.submit(_event("evt-retry-later", "msg-retry-later", sequence=2))
    )

    claimed = core.store.claim_processing_job(worker_id="worker-failing")
    assert claimed is not None
    assert claimed["receiptId"] == first["receiptId"]
    core.store.fail_processing_job(
        claimed["id"],
        worker_id="worker-failing",
        error="transient provider failure",
        retry_delay_seconds=60,
    )
    failed_receipt = asyncio.run(service.get_receipt(first["receiptId"]))
    assert failed_receipt["error"] == "transient provider failure"

    # A later ready message must not leap over the earlier retrying message.
    assert core.store.claim_processing_job(worker_id="worker-other") is None

    with core.store._connection() as connection:
        connection.execute(
            "UPDATE processing_job SET available_at=? WHERE id=?",
            ("2000-01-01T00:00:00+00:00", claimed["id"]),
        )
    retried = core.store.claim_processing_job(worker_id="worker-retry")
    assert retried is not None
    assert retried["id"] == claimed["id"]
    completed = core.store.complete_processing_job(
        retried["id"],
        worker_id="worker-retry",
        result={"ok": True},
    )
    assert completed["status"] == "completed"
    assert completed["error"] is None


def test_failed_micro_batch_is_requeued_atomically_and_blocks_later_messages(
    async_components,
) -> None:
    core, service = async_components
    receipts = [
        asyncio.run(
            service.submit(
                _event(
                    f"evt-batch-retry-{sequence}",
                    f"msg-batch-retry-{sequence}",
                    sequence=sequence,
                )
            )
        )
        for sequence in range(1, 11)
    ]

    claimed = core.store.claim_processing_batch(
        worker_id="worker-batch-failing",
        max_messages=8,
    )
    assert [job["sequence"] for job in claimed] == list(range(1, 9))
    failed = core.store.fail_processing_batch(
        [job["id"] for job in claimed],
        worker_id="worker-batch-failing",
        error="transient provider failure",
        retry_delay_seconds=60,
    )

    assert all(item["status"] == "queued" for item in failed)
    assert len({item["availableAt"] for item in failed}) == 1
    assert core.store.claim_processing_batch(
        worker_id="worker-other",
        max_messages=8,
    ) == []
    assert all(
        asyncio.run(service.get_receipt(item["receiptId"]))["status"] == "queued"
        for item in receipts[8:]
    )


def test_different_groups_can_be_leased_in_parallel(async_components) -> None:
    core, service = async_components
    asyncio.run(
        service.submit(
            _event("evt-group-a", "msg-a", group_id="parallel-group-a")
        )
    )
    asyncio.run(
        service.submit(
            _event("evt-group-b", "msg-b", group_id="parallel-group-b")
        )
    )

    first = core.store.claim_processing_job(worker_id="worker-a")
    second = core.store.claim_processing_job(worker_id="worker-b")

    assert first is not None
    assert second is not None
    assert first["groupKey"] != second["groupKey"]


def test_two_workers_actually_process_different_groups_concurrently(
    async_components,
) -> None:
    core, _service = async_components
    service = AsyncIMProcessingService(
        core,
        worker_count=2,
        debounce_ms=0,
        poll_interval_ms=5,
    )
    original_ingest = core.ingest_im_event
    active = 0
    peak = 0

    async def slow_ingest(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.08)
            return await original_ingest(*args, **kwargs)
        finally:
            active -= 1

    core.ingest_im_event = slow_ingest

    async def run_scenario() -> list[dict]:
        await service.start()
        try:
            receipts = await asyncio.gather(
                service.submit(
                    _event("evt-parallel-a", "msg-a", group_id="worker-group-a")
                ),
                service.submit(
                    _event("evt-parallel-b", "msg-b", group_id="worker-group-b")
                ),
            )
            for _ in range(100):
                current = await asyncio.gather(
                    *(service.get_receipt(item["receiptId"]) for item in receipts)
                )
                if all(item["status"] == "completed" for item in current):
                    return current
                await asyncio.sleep(0.01)
            raise AssertionError("parallel jobs did not complete")
        finally:
            await service.stop()

    completed = asyncio.run(run_scenario())

    assert peak == 2
    assert len({item["workerId"] for item in completed}) == 2


def test_recall_supersedes_queued_create_without_model_processing(async_components) -> None:
    core, service = async_components
    created = asyncio.run(service.submit(_event("evt-create", "msg-1")))
    recalled = asyncio.run(
        service.submit(
            _event(
                "evt-recall",
                "msg-1",
                event_type="message.recalled",
                text="",
            )
        )
    )

    assert asyncio.run(service.get_receipt(created["receiptId"]))["status"] == "superseded"
    assert recalled["status"] == "queued"
    assert asyncio.run(service.process_once("worker-recall")) is True
    assert asyncio.run(service.get_receipt(recalled["receiptId"]))["status"] == "completed"
    assert core.state(recalled["groupKey"])["messages"] == []


def test_recall_during_inflight_work_blocks_stale_state_commit(async_components) -> None:
    core, service = async_components
    created_event = _event("evt-create", "msg-1")
    created = asyncio.run(service.submit(created_event))
    job = core.store.claim_processing_job(worker_id="worker-slow")
    assert job is not None

    asyncio.run(
        service.submit(
            _event(
                "evt-recall",
                "msg-1",
                event_type="message.recalled",
                text="",
            )
        )
    )
    with pytest.raises(StaleProcessingJobError):
        asyncio.run(
            core.ingest_im_event(
                created_event,
                processing_job_id=job["id"],
            )
        )

    assert asyncio.run(service.get_receipt(created["receiptId"]))["status"] == "superseded"
    assert core.state(created["groupKey"])["messages"] == []


def test_expired_worker_cannot_commit_after_lease_is_reassigned(async_components) -> None:
    core, service = async_components
    event = _event("evt-lease", "msg-lease")
    receipt = asyncio.run(service.submit(event))
    old_job = core.store.claim_processing_job(worker_id="worker-old")
    assert old_job is not None

    with core.store._connection() as connection:
        connection.execute(
            "UPDATE processing_job SET lease_until=? WHERE id=?",
            ("2000-01-01T00:00:00+00:00", old_job["id"]),
        )
    new_job = core.store.claim_processing_job(worker_id="worker-new")
    assert new_job is not None
    assert new_job["id"] == old_job["id"]

    with pytest.raises(StaleProcessingJobError):
        asyncio.run(
            core.ingest_im_event(
                event,
                processing_job_id=old_job["id"],
                processing_worker_id="worker-old",
            )
        )
    assert core.state(receipt["groupKey"])["messages"] == []

    result = asyncio.run(
        core.ingest_im_event(
            event,
            processing_job_id=new_job["id"],
            processing_worker_id="worker-new",
        )
    )
    core.store.complete_processing_job(
        new_job["id"],
        worker_id="worker-new",
        result=result,
    )
    assert asyncio.run(service.get_receipt(receipt["receiptId"]))["status"] == "completed"


def test_edit_keeps_only_latest_version_in_prompt_context(async_components) -> None:
    core, service = async_components
    created = asyncio.run(service.submit(_event("evt-create", "msg-1", text="旧内容")))
    assert asyncio.run(service.process_once("worker-edit")) is True
    assert asyncio.run(service.get_receipt(created["receiptId"]))["status"] == "completed"

    edited = asyncio.run(
        service.submit(
            _event(
                "evt-edit",
                "msg-1",
                event_type="message.edited",
                version=2,
                previous_version=1,
                text="新内容",
            )
        )
    )
    assert asyncio.run(service.process_once("worker-edit")) is True
    assert asyncio.run(service.get_receipt(edited["receiptId"]))["status"] == "completed"

    state = core.state(edited["groupKey"])
    active = [
        item
        for item in state["messages"]
        if item.get("metadata", {}).get("lifecycleStatus") == "active"
    ]
    recalled = [
        item
        for item in state["messages"]
        if item.get("metadata", {}).get("lifecycleStatus") == "recalled"
    ]
    assert [(item["text"], item["metadata"]["messageVersion"]) for item in active] == [
        ("新内容", 2)
    ]
    assert len(recalled) == 1
    recent = core.get_runtime(edited["groupKey"]).engine.store.get_recent_messages()
    assert [item["text"] for item in recent] == ["新内容"]


def test_async_api_returns_202_and_queryable_receipt(async_components) -> None:
    core, service = async_components
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/im/events",
            json=_event("evt-api", "msg-api").model_dump(by_alias=True),
        )
        assert response.status_code == 202
        receipt_id = response.json()["receiptId"]
        assert response.headers["location"] == f"/api/v1/im/events/{receipt_id}"
        assert response.headers["retry-after"] == "1"
        assert client.get(f"/api/v1/im/events/{receipt_id}").json()["status"] == "queued"

        assert asyncio.run(service.process_once("worker-api")) is True
        completed = client.get(f"/api/v1/im/events/{receipt_id}")
        assert completed.status_code == 200
        assert completed.json()["status"] == "completed"

    group_key = group_key_for("tenant-a", "test-im", "group-async")
    assert core.state(group_key)["messages"][0]["id"] == "msg-api"


def test_group_formation_receipt_backfills_recommendation_card(
    async_components,
) -> None:
    core, service = async_components
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))
    event = _event(
        "evt-formation-card",
        "msg-formation-card",
        text="帮我建一个 Agent 群，分析退款上涨原因并给出改进报告",
    )

    with TestClient(app) as client:
        accepted = client.post(
            "/api/v1/im/events",
            json=event.model_dump(by_alias=True),
        )
        assert accepted.status_code == 202
        receipt_id = accepted.json()["receiptId"]
        assert accepted.json()["status"] == "queued"

        assert asyncio.run(service.process_once("worker-formation-card")) is True
        completed = client.get(f"/api/v1/im/events/{receipt_id}").json()

    assert completed["status"] == "completed"
    analysis = completed["result"]["analysis"]
    assert analysis["routing"]["route"] == "group_formation"
    assert analysis["groupFormation"]["status"] == "awaiting_selection"
    assert analysis["groupFormation"]["currentRecommendation"][
        "recommendations"
    ]
    replies = core.store.list_outbox(
        group_key=completed["groupKey"],
        channel="im",
    )
    assert replies[-1]["payload"]["groupFormationSession"]["sessionId"] == (
        analysis["groupFormation"]["id"]
    )


def test_standalone_group_formation_endpoint_has_durable_miss_and_recovery(
    async_components,
) -> None:
    core, service = async_components
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))
    event = _event(
        "evt-standalone-formation",
        "msg-standalone-formation",
        text="帮我建一个 Agent 群分析退款原因并写报告",
    )

    with TestClient(app) as client:
        accepted = client.post(
            "/api/v1/special-scenarios/group-formation/events",
            json=event.model_dump(by_alias=True),
        )
        assert accepted.status_code == 202
        receipt_id = accepted.json()["receiptId"]

        pending = client.get(
            "/api/v1/special-scenarios/group-formation/receipts",
            params={"groupKey": accepted.json()["groupKey"]},
        )
        assert pending.status_code == 200
        assert [item["receiptId"] for item in pending.json()["receipts"]] == [
            receipt_id
        ]
        assert pending.json()["receipts"][0]["request"]["content"]["text"] == (
            event.content.text
        )

        assert asyncio.run(service.process_once("worker-standalone")) is True
        completed = client.get(f"/api/v1/im/events/{receipt_id}").json()
        with client.stream(
            "GET",
            f"/api/v1/im/events/{receipt_id}/stream",
        ) as streamed:
            stream_body = "".join(streamed.iter_text())

    assert completed["status"] == "completed"
    assert completed["result"]["handled"] is True
    assert completed["result"]["scenarioType"] == (
        "collaboration.group_formation"
    )
    assert "event: receipt" in stream_body
    assert '"status":"completed"' in stream_body


def test_standalone_group_formation_endpoint_never_falls_back_by_default(
    async_components,
) -> None:
    core, service = async_components
    runtime = core.ensure_group(
        tenant_id="tenant-a",
        platform="test-im",
        group_id="group-async",
    )
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))

    with patch.object(
        runtime.engine,
        "ingest_message",
        wraps=runtime.engine.ingest_message,
    ) as intent_ingest, TestClient(app) as client:
        accepted = client.post(
            "/api/v1/special-scenarios/group-formation/events",
            json=_event(
                "evt-standalone-ordinary",
                "msg-standalone-ordinary",
                text="今天是星期几？",
            ).model_dump(by_alias=True),
        )
        assert asyncio.run(service.process_once("worker-standalone-miss")) is True
        completed = client.get(
            f"/api/v1/im/events/{accepted.json()['receiptId']}"
        ).json()

    assert completed["result"]["handled"] is False
    assert intent_ingest.await_count == 0


def test_simulator_group_can_be_deleted_with_queued_jobs(async_components) -> None:
    core, service = async_components
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))
    receipt = asyncio.run(
        service.submit(
            _event(
                "evt-delete",
                "msg-delete",
                group_id="temporary-simulator-group",
            )
        )
    )

    with TestClient(app) as client:
        deleted = client.delete(f"/api/v1/groups/{receipt['groupKey']}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert (
            client.get(f"/api/v1/groups/{receipt['groupKey']}/state").status_code
            == 404
        )
        assert (
            client.get(f"/api/v1/im/events/{receipt['receiptId']}").status_code
            == 404
        )


def test_default_group_cannot_be_deleted(async_components) -> None:
    core, service = async_components
    app = FastAPI()
    app.include_router(create_integration_router(core, processing_service=service))

    with TestClient(app) as client:
        response = client.delete(f"/api/v1/groups/{core.default_group_key}")

    assert response.status_code == 409
    assert response.json()["detail"] == "default_group_cannot_be_deleted"


def test_same_group_messages_share_one_micro_batch_and_keep_individual_receipts(
    async_components,
) -> None:
    core, service = async_components
    first = asyncio.run(
        service.submit(_event("evt-batch-1", "msg-batch-1", sequence=1))
    )
    second = asyncio.run(
        service.submit(
            _event(
                "evt-batch-2",
                "msg-batch-2",
                sequence=2,
                text="另外请核对风险清单里的负责人",
            )
        )
    )

    assert asyncio.run(service.process_once("worker-batch")) is True
    first_receipt = asyncio.run(service.get_receipt(first["receiptId"]))
    second_receipt = asyncio.run(service.get_receipt(second["receiptId"]))

    assert first_receipt["status"] == second_receipt["status"] == "completed"
    assert first_receipt["batchId"] == second_receipt["batchId"]
    assert first_receipt["batchSize"] == second_receipt["batchSize"] == 2
    assert [first_receipt["batchIndex"], second_receipt["batchIndex"]] == [0, 1]
    assert first_receipt["analysisMode"] == "micro_batch"
    assert second_receipt["analysisMode"] == "micro_batch"
    state = core.state(first["groupKey"])
    assert [item["id"] for item in state["messages"]] == [
        "msg-batch-1",
        "msg-batch-2",
    ]
    calls = state["llmCalls"]
    assert len(calls) == 2
    assert {call["batch_id"] for call in calls} == {first_receipt["batchId"]}
    assert [call["provider_call_count"] for call in calls] == [0, 0]
    assert [call["attempt_count"] for call in calls] == [1, 0]


def test_stale_sequence_batch_is_superseded_without_serial_fallback_or_retry(
    async_components,
) -> None:
    core, service = async_components
    first = asyncio.run(
        service.submit(_event("evt-current-1", "msg-current-1", sequence=1))
    )
    second = asyncio.run(
        service.submit(_event("evt-current-2", "msg-current-2", sequence=2))
    )
    assert asyncio.run(service.process_once("worker-current")) is True
    assert asyncio.run(service.get_receipt(first["receiptId"]))["status"] == "completed"
    assert asyncio.run(service.get_receipt(second["receiptId"]))["status"] == "completed"

    stale_first = asyncio.run(
        service.submit(_event("evt-stale-1", "msg-stale-1", sequence=1))
    )
    stale_second = asyncio.run(
        service.submit(_event("evt-stale-2", "msg-stale-2", sequence=2))
    )
    assert asyncio.run(service.process_once("worker-stale")) is True

    stale_receipts = [
        asyncio.run(service.get_receipt(item["receiptId"]))
        for item in (stale_first, stale_second)
    ]
    assert all(item["status"] == "superseded" for item in stale_receipts)
    assert all(item["attempts"] == 1 for item in stale_receipts)
    assert all(item["fallbackReason"] is None for item in stale_receipts)
    assert all(
        "sequence_already_processed" in item["error"]
        for item in stale_receipts
    )
    assert len(core.state(first["groupKey"])["messages"]) == 2


def test_invalid_batch_output_rolls_back_and_uses_strict_serial_fallback(
    async_components,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core, service = async_components

    async def invalid_batch(*_args, **_kwargs):
        error = BatchIntentValidationError("message_coverage_or_order_mismatch")
        error.planner_meta = {
            "provider": "deepseek",
            "model": "deepseek-v4-pro",
            "llm_called": True,
            "attempt_count": 1,
            "retry_count": 0,
            "latency_ms": 1234,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
                "cache_read_tokens": 80,
            },
            "attempts": [{
                "attempt": 1,
                "status": "failed",
                "failure_category": "schema_validation_error",
                "error": "message coverage mismatch",
            }],
        }
        raise error

    monkeypatch.setattr(
        "gmagent.engine.run_batch_intent_skill",
        invalid_batch,
    )
    first = asyncio.run(
        service.submit(_event("evt-fallback-1", "msg-fallback-1", sequence=1))
    )
    second = asyncio.run(
        service.submit(_event("evt-fallback-2", "msg-fallback-2", sequence=2))
    )

    assert asyncio.run(service.process_once("worker-fallback")) is True
    receipts = [
        asyncio.run(service.get_receipt(item["receiptId"]))
        for item in (first, second)
    ]

    assert all(item["status"] == "completed" for item in receipts)
    assert all(
        item["analysisMode"] == "strict_serial_fallback"
        for item in receipts
    )
    assert all(
        "message_coverage_or_order_mismatch" in item["fallbackReason"]
        for item in receipts
    )
    assert all(
        item["batchFailureMeta"]["attempt_count"] == 1
        for item in receipts
    )
    state = core.state(first["groupKey"])
    assert [item["id"] for item in state["messages"]] == [
        "msg-fallback-1",
        "msg-fallback-2",
    ]
    assert all(
        not call.get("batch_id")
        for call in state["llmCalls"]
    )
    assert len(state["processingBatches"]) == 1
    assert state["processingBatches"][0]["failureMeta"]["provider"] == "deepseek"


def test_expired_cohort_does_not_absorb_a_later_message(async_components) -> None:
    core, service = async_components
    first = asyncio.run(
        service.submit(_event("evt-cohort-1", "msg-cohort-1", sequence=1))
    )
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    with core.store._connection() as connection:
        connection.execute(
            """
            UPDATE processing_job
            SET coalesce_deadline=?, available_at=?
            WHERE id=?
            """,
            (past, past, first["jobId"]),
        )
    second = asyncio.run(
        service.submit(_event("evt-cohort-2", "msg-cohort-2", sequence=2))
    )

    first_after = asyncio.run(service.get_receipt(first["receiptId"]))
    second_after = asyncio.run(service.get_receipt(second["receiptId"]))
    assert first_after["cohortId"] != second_after["cohortId"]

    assert asyncio.run(service.process_once("worker-cohort")) is True
    first_done = asyncio.run(service.get_receipt(first["receiptId"]))
    second_waiting = asyncio.run(service.get_receipt(second["receiptId"]))
    assert first_done["status"] == "completed"
    assert first_done["batchId"] is None
    assert second_waiting["status"] == "queued"
