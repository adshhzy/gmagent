from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx

from .integration_store import OutboxLeaseConflictError
from .storage import IntegrationStorage
from .service_logging import request as log_request


LOGGER = logging.getLogger("gmagent.outbox_relay")


@dataclass(frozen=True)
class DeliveryResult:
    delivery_id: str | None = None
    metadata: dict[str, Any] | None = None


class DeliveryError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.status_code = status_code


class OutboxTransport(Protocol):
    async def deliver(self, item: dict[str, Any]) -> DeliveryResult: ...
    async def close(self) -> None: ...


class HTTPWebhookTransport:
    """Deliver a stable GM outbox envelope to an IM adapter webhook."""

    def __init__(
        self,
        url: str,
        *,
        bearer_token: str | None = None,
        timeout_seconds: float = 15.0,
        headers: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not url.strip():
            raise ValueError("outbox relay webhook URL is required")
        self.url = url.strip()
        self.bearer_token = (bearer_token or "").strip() or None
        self.headers = dict(headers or {})
        self._client = client or httpx.AsyncClient(timeout=max(1.0, timeout_seconds))
        self._owns_client = client is None

    async def deliver(self, item: dict[str, Any]) -> DeliveryResult:
        item_id = str(item["id"])
        headers = {
            "Idempotency-Key": item_id,
            "X-GM-Outbox-ID": item_id,
            "X-GM-Event-Type": str(item.get("eventType") or ""),
            "X-GM-Group-Key": str(item.get("groupKey") or ""),
            "X-GM-Delivery-Attempt": str(item.get("attempts") or 1),
            **self.headers,
        }
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        envelope = {
            "schemaVersion": "1.0",
            "id": item_id,
            "idempotencyKey": item_id,
            "channel": item.get("channel"),
            "eventType": item.get("eventType"),
            "groupKey": item.get("groupKey"),
            "payload": item.get("payload") or {},
            "delivery": {
                "attempt": int(item.get("attempts") or 1),
                "createdAt": item.get("createdAt"),
                "claimedAt": item.get("lastAttemptAt"),
                "leaseUntil": item.get("leaseUntil"),
            },
        }
        started = time.perf_counter()
        status_code = 502
        try:
            response = await self._client.post(
                self.url,
                json=envelope,
                headers=headers,
            )
            status_code = response.status_code
        except httpx.HTTPError as exc:
            log_request("outbox-callback", "POST", self.url, status_code, int((time.perf_counter() - started) * 1000), error=type(exc).__name__)
            raise DeliveryError(
                f"{type(exc).__name__}: {exc}",
                retryable=True,
            ) from exc
        log_request("outbox-callback", "POST", self.url, status_code, int((time.perf_counter() - started) * 1000))
        if 200 <= response.status_code < 300:
            payload = _response_json(response)
            return DeliveryResult(
                delivery_id=_delivery_id(response, payload),
                metadata={
                    "statusCode": response.status_code,
                    "response": payload,
                },
            )
        retryable = (
            response.status_code in {408, 425, 429}
            or response.status_code >= 500
        )
        body = response.text.strip().replace("\r", " ").replace("\n", " ")[:1000]
        raise DeliveryError(
            f"HTTP {response.status_code}: {body or response.reason_phrase}",
            retryable=retryable,
            retry_after_seconds=_retry_after_seconds(
                response.headers.get("Retry-After")
            ),
            status_code=response.status_code,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class OutboxRelay:
    """Claim outbox rows and deliver them with bounded concurrency."""

    def __init__(
        self,
        store: IntegrationStorage,
        transport: OutboxTransport,
        *,
        consumer: str,
        channel: str = "im",
        lease_seconds: int = 30,
        batch_size: int = 10,
        concurrency: int = 8,
        max_attempts: int = 5,
        retry_base_seconds: float = 1.0,
        retry_max_seconds: float = 300.0,
        poll_interval_seconds: float = 0.5,
    ) -> None:
        if not consumer.strip():
            raise ValueError("relay consumer is required")
        self.store = store
        self.transport = transport
        self.consumer = consumer.strip()
        self.channel = channel.strip()
        self.lease_seconds = max(5, int(lease_seconds))
        self.batch_size = max(1, min(int(batch_size), 100))
        self.concurrency = max(1, min(int(concurrency), 100))
        self.max_attempts = max(1, int(max_attempts))
        self.retry_base_seconds = max(0.05, float(retry_base_seconds))
        self.retry_max_seconds = max(
            self.retry_base_seconds,
            float(retry_max_seconds),
        )
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))

    async def process_once(self) -> dict[str, int]:
        items = await asyncio.to_thread(
            self.store.claim_outbox,
            channel=self.channel,
            consumer=self.consumer,
            lease_seconds=self.lease_seconds,
            limit=self.batch_size,
            max_attempts=self.max_attempts,
        )
        stats = {
            "claimed": len(items),
            "delivered": 0,
            "retryScheduled": 0,
            "deadLettered": 0,
            "leaseConflicts": 0,
        }
        if not items:
            return stats
        semaphore = asyncio.Semaphore(self.concurrency)

        async def deliver(item: dict[str, Any]) -> str:
            async with semaphore:
                return await self._deliver_one(item)

        outcomes = await asyncio.gather(*(deliver(item) for item in items))
        for outcome in outcomes:
            if outcome in stats:
                stats[outcome] += 1
        return stats

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        LOGGER.info(
            "outbox relay started consumer=%s channel=%s concurrency=%s",
            self.consumer,
            self.channel,
            self.concurrency,
        )
        try:
            while not stop_event.is_set():
                stats = {"claimed": 0}
                try:
                    stats = await self.process_once()
                    if stats["claimed"]:
                        LOGGER.info("outbox relay batch %s", json.dumps(stats))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOGGER.exception("outbox relay polling cycle failed")
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=(
                            0.01
                            if stats.get("claimed", 0)
                            else self.poll_interval_seconds
                        ),
                    )
                except TimeoutError:
                    pass
        finally:
            await self.transport.close()
            LOGGER.info("outbox relay stopped consumer=%s", self.consumer)

    async def _deliver_one(self, item: dict[str, Any]) -> str:
        item_id = str(item["id"])
        heartbeat = asyncio.create_task(self._heartbeat(item_id))
        try:
            result = await self.transport.deliver(item)
            await asyncio.to_thread(
                self.store.acknowledge,
                item_id,
                self.consumer,
                result.delivery_id,
            )
            return "delivered"
        except OutboxLeaseConflictError:
            LOGGER.warning("outbox lease lost item=%s", item_id)
            return "leaseConflicts"
        except DeliveryError as exc:
            return await self._record_failure(item, exc)
        except Exception as exc:
            return await self._record_failure(
                item,
                DeliveryError(
                    f"{type(exc).__name__}: {exc}",
                    retryable=True,
                ),
            )
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    async def _record_failure(
        self,
        item: dict[str, Any],
        error: DeliveryError,
    ) -> str:
        attempts = max(1, int(item.get("attempts") or 1))
        retry_after = (
            error.retry_after_seconds
            if error.retry_after_seconds is not None
            else min(
                self.retry_max_seconds,
                self.retry_base_seconds * (2 ** max(0, attempts - 1)),
            )
        )
        try:
            updated = await asyncio.to_thread(
                self.store.fail,
                str(item["id"]),
                self.consumer,
                str(error),
                error.retryable,
                retry_after_seconds=retry_after,
                max_attempts=self.max_attempts,
            )
        except OutboxLeaseConflictError:
            LOGGER.warning("outbox lease lost while failing item=%s", item["id"])
            return "leaseConflicts"
        if updated["status"] == "failed":
            LOGGER.error(
                "outbox dead-lettered item=%s attempt=%s error=%s",
                item["id"],
                attempts,
                error,
            )
            return "deadLettered"
        LOGGER.warning(
            "outbox retry scheduled item=%s attempt=%s retry_after=%s error=%s",
            item["id"],
            attempts,
            retry_after,
            error,
        )
        return "retryScheduled"

    async def _heartbeat(self, item_id: str) -> None:
        interval = max(1.0, self.lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            await asyncio.to_thread(
                self.store.renew_outbox_lease,
                item_id,
                consumer=self.consumer,
                lease_seconds=self.lease_seconds,
            )


def _response_json(response: httpx.Response) -> dict[str, Any] | None:
    if not response.content:
        return None
    try:
        value = response.json()
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _delivery_id(
    response: httpx.Response,
    payload: dict[str, Any] | None,
) -> str | None:
    for header in ("X-Delivery-ID", "X-Message-ID"):
        if response.headers.get(header):
            return response.headers[header]
    if payload:
        for key in ("deliveryId", "messageId", "id"):
            if payload.get(key):
                return str(payload[key])
    return None


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (parsed - datetime.now(UTC)).total_seconds())


__all__ = [
    "DeliveryError",
    "DeliveryResult",
    "HTTPWebhookTransport",
    "OutboxRelay",
    "OutboxTransport",
]
