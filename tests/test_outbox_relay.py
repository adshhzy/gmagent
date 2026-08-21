from __future__ import annotations

import asyncio
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.core_service import GMAgentCoreService
from gmagent.integration_store import IntegrationStore, OutboxLeaseConflictError
from gmagent.outbox_relay import (
    DeliveryError,
    DeliveryResult,
    HTTPWebhookTransport,
    OutboxRelay,
)


class FakeTransport:
    def __init__(self, outcomes: list[DeliveryResult | Exception]) -> None:
        self.outcomes = list(outcomes)
        self.items: list[dict] = []
        self.closed = False

    async def deliver(self, item: dict) -> DeliveryResult:
        self.items.append(item)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def close(self) -> None:
        self.closed = True


def _store(tmp_path: Path) -> IntegrationStore:
    return IntegrationStore(tmp_path / "relay.db")


def test_atomic_claim_preserves_group_order_and_allows_cross_group_parallelism(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    first = store.enqueue("group-a", "im", "reply", {"content": "first"})
    second = store.enqueue("group-a", "im", "reply", {"content": "second"})
    third = store.enqueue("group-b", "im", "reply", {"content": "third"})

    claimed = store.claim_outbox(
        channel="im",
        consumer="relay-a",
        limit=10,
    )

    assert {item["id"] for item in claimed} == {first, third}
    assert all(item["status"] == "delivering" for item in claimed)
    assert all(item["attempts"] == 1 for item in claimed)
    assert store.claim_outbox(
        channel="im",
        consumer="relay-b",
        limit=10,
    ) == []

    store.acknowledge(first, "relay-a", "im-message-1")
    next_claim = store.claim_outbox(
        channel="im",
        consumer="relay-b",
        limit=10,
    )
    assert [item["id"] for item in next_claim] == [second]


def test_claim_can_filter_task_event_types_without_unrelated_fifo_block(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    store.enqueue("group-a", "task", "gm.task.upserted", {})
    planning = store.enqueue(
        "group-a",
        "task",
        "gm.agent-task.planning-requested",
        {},
    )

    claimed = store.claim_outbox(
        channel="task",
        consumer="dispatcher-a",
        event_types=[
            "gm.agent-task.planning-requested",
            "gm.agent-task.dispatch-requested",
        ],
    )

    assert [item["id"] for item in claimed] == [planning]


def test_concurrent_relays_cannot_claim_the_same_item(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = store.enqueue("group-a", "im", "reply", {"content": "hello"})

    def claim(consumer: str) -> list[dict]:
        return store.claim_outbox(
            channel="im",
            consumer=consumer,
            limit=1,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, ("relay-a", "relay-b")))

    claimed_ids = [
        item["id"]
        for result in results
        for item in result
    ]
    assert claimed_ids == [item_id]


def test_expired_lease_is_reclaimed_or_dead_lettered(tmp_path: Path) -> None:
    store = _store(tmp_path)
    reclaim_id = store.enqueue("group-a", "im", "reply", {})
    dead_id = store.enqueue("group-b", "im", "reply", {})
    store.claim_outbox(
        channel="im",
        consumer="relay-a",
        limit=10,
        max_attempts=2,
    )
    expired = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    with store._connection() as connection:
        connection.execute(
            "UPDATE outbox SET lease_until=? WHERE id IN (?, ?)",
            (expired, reclaim_id, dead_id),
        )
        connection.execute(
            "UPDATE outbox SET attempts=2 WHERE id=?",
            (dead_id,),
        )

    claimed = store.claim_outbox(
        channel="im",
        consumer="relay-b",
        limit=10,
        max_attempts=2,
    )

    assert [item["id"] for item in claimed] == [reclaim_id]
    assert claimed[0]["attempts"] == 2
    dead = store.list_outbox(status="failed", group_key="group-b")
    assert dead[0]["id"] == dead_id
    assert dead[0]["deadLetteredAt"]


def test_retry_limit_dead_letter_and_manual_replay(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = store.enqueue("group-a", "im", "reply", {})
    first = store.claim_outbox(
        channel="im",
        consumer="relay-a",
        max_attempts=2,
    )[0]
    assert first["attempts"] == 1
    retry = store.fail(
        item_id,
        "relay-a",
        "HTTP 429",
        True,
        retry_after_seconds=0,
        max_attempts=2,
    )
    assert retry["status"] == "pending"
    assert retry["nextAttemptAt"]

    second = store.claim_outbox(
        channel="im",
        consumer="relay-b",
        max_attempts=2,
    )[0]
    assert second["attempts"] == 2
    dead = store.fail(
        item_id,
        "relay-b",
        "HTTP 503",
        True,
        retry_after_seconds=0,
        max_attempts=2,
    )
    assert dead["status"] == "failed"
    assert dead["deadLetteredAt"]

    replayed = store.replay_outbox(
        item_id,
        actor="operator-1",
        reason="IM provider recovered",
    )
    assert replayed["status"] == "pending"
    assert replayed["attempts"] == 0
    assert replayed["replayCount"] == 1
    assert replayed["lastReplayedBy"] == "operator-1"


def test_only_lease_owner_can_ack_or_fail(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = store.enqueue("group-a", "im", "reply", {})
    store.claim_outbox(channel="im", consumer="relay-a")

    try:
        store.acknowledge(item_id, "relay-b", "message-1")
    except OutboxLeaseConflictError:
        pass
    else:
        raise AssertionError("another relay acknowledged a leased item")

    store.acknowledge(item_id, "relay-a", "message-1")
    delivered = store.list_outbox(status="delivered")[0]
    assert delivered["attempts"] == 1
    assert delivered["deliveryId"] == "message-1"


def test_relay_delivers_and_records_platform_delivery_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    item_id = store.enqueue(
        "group-a",
        "im",
        "gm.collaboration.requested",
        {"content": "任务已创建"},
    )
    transport = FakeTransport([DeliveryResult(delivery_id="platform-msg-1")])
    relay = OutboxRelay(
        store,
        transport,
        consumer="relay-a",
        retry_base_seconds=0.05,
    )

    stats = asyncio.run(relay.process_once())

    assert stats["delivered"] == 1
    assert transport.items[0]["id"] == item_id
    delivered = store.list_outbox(status="delivered")[0]
    assert delivered["deliveryId"] == "platform-msg-1"


def test_relay_respects_transient_error_then_succeeds(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.enqueue("group-a", "im", "reply", {"content": "hello"})
    transport = FakeTransport([
        DeliveryError(
            "HTTP 429",
            retryable=True,
            retry_after_seconds=0,
            status_code=429,
        ),
        DeliveryResult(delivery_id="message-after-retry"),
    ])
    relay = OutboxRelay(
        store,
        transport,
        consumer="relay-a",
        max_attempts=3,
    )

    first = asyncio.run(relay.process_once())
    second = asyncio.run(relay.process_once())

    assert first["retryScheduled"] == 1
    assert second["delivered"] == 1
    delivered = store.list_outbox(status="delivered")[0]
    assert delivered["attempts"] == 2


def test_http_transport_sends_stable_idempotency_envelope() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["payload"] = __import__("json").loads(request.content)
        return httpx.Response(200, json={"deliveryId": "im-991"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = HTTPWebhookTransport(
        "https://im-adapter.test/outbound",
        bearer_token="secret",
        client=client,
    )
    item = {
        "id": "out-1",
        "groupKey": "group-a",
        "channel": "im",
        "eventType": "gm.collaboration.requested",
        "payload": {"content": "hello"},
        "attempts": 1,
        "createdAt": "2026-07-30T00:00:00Z",
    }

    result = asyncio.run(transport.deliver(item))
    asyncio.run(client.aclose())

    assert result.delivery_id == "im-991"
    assert captured["headers"]["idempotency-key"] == "out-1"
    assert captured["headers"]["authorization"] == "Bearer secret"
    assert captured["payload"]["idempotencyKey"] == "out-1"
    assert captured["payload"]["payload"]["content"] == "hello"


def test_outbox_claim_renew_replay_api(tmp_path: Path) -> None:
    core = GMAgentCoreService(db_path=tmp_path / "api.db")
    item_id = core.store.enqueue("group-a", "im", "reply", {})
    app = FastAPI()
    app.include_router(create_integration_router(core))

    with TestClient(app) as client:
        claim = client.post(
            "/api/v1/outbox/claims",
            json={
                "consumer": "relay-a",
                "channel": "im",
                "leaseSeconds": 30,
            },
        )
        assert claim.status_code == 200
        assert claim.json()["items"][0]["id"] == item_id

        conflict = client.post(
            f"/api/v1/outbox/{item_id}/ack",
            json={"consumer": "relay-b"},
        )
        assert conflict.status_code == 409

        failed = client.post(
            f"/api/v1/outbox/{item_id}/fail",
            json={
                "consumer": "relay-a",
                "error": "permanent rejection",
                "retryable": False,
            },
        )
        assert failed.status_code == 200
        assert failed.json()["status"] == "failed"

        replayed = client.post(
            f"/api/v1/outbox/{item_id}/replay",
            json={"actor": "operator", "reason": "fixed"},
        )
        assert replayed.status_code == 200
        assert replayed.json()["status"] == "pending"
