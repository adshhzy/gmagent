from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, Field

from .integration_schema import ActorRef
from .agent_addressing import resolve_agent_addressing
from .service_logging import observe_middleware


def normalize_redis_url(value: str) -> str:
    endpoint = str(value or "").strip()
    if endpoint and "://" not in endpoint:
        return "redis://" + endpoint
    return endpoint


class RouteEventRequest(BaseModel):
    event_id: str = Field(alias="eventId")
    tenant_id: str = Field(default="default", alias="tenantId")
    channel_id: str = Field(alias="channelId")
    message_id: str = Field(alias="messageId")
    sequence: int | None = None
    sender_id: str = Field(alias="senderId")
    sender_type: str = Field(alias="senderType")
    top_level: bool = Field(default=True, alias="topLevel")
    occurred_at: str = Field(default="", alias="occurredAt")

    model_config = {"populate_by_name": True}


class RouteActivationRequest(BaseModel):
    request_id: str = Field(alias="requestId")
    tenant_id: str = Field(default="default", alias="tenantId")
    channel_id: str = Field(alias="channelId")
    user_id: str = Field(alias="userId")
    target_agent_id: str = Field(alias="targetAgentId")
    target_bot_id: str = Field(alias="targetBotId")
    target_agent_name: str = Field(default="", alias="targetAgentName")
    source_post_id: str = Field(alias="sourcePostId")
    root_run_id: str = Field(alias="rootRunId")
    terminal_post_id: str = Field(default="", alias="terminalPostId")
    anchor_sequence: int | None = Field(default=None, alias="anchorSequence")
    state: str = "delivered"
    final_delivered_at: str = Field(default="", alias="finalDeliveredAt")

    model_config = {"populate_by_name": True}


@dataclass(frozen=True)
class RouteResolution:
    source: str = ""
    target_bot_id: str = ""
    target_agent_id: str = ""
    resolved_alias: str = ""
    reason: str = ""
    deterministic: bool = False

    @property
    def matched(self) -> bool:
        return bool(self.target_bot_id and self.target_agent_id)


class ConversationRouteStore(Protocol):
    async def observe(self, event: RouteEventRequest) -> None: ...
    async def activate(self, request: RouteActivationRequest) -> bool: ...
    async def consume(
        self, *, tenant_id: str, channel_id: str, user_id: str, message_id: str
    ) -> dict[str, Any] | None: ...
    async def close(self) -> None: ...


class InMemoryConversationRouteStore:
    def __init__(self, *, delivered_ttl_seconds: int = 60, running_ttl_seconds: int = 600):
        self.delivered_ttl_seconds = delivered_ttl_seconds
        self.running_ttl_seconds = running_ttl_seconds
        self.last_events: dict[tuple[str, str], dict[str, Any]] = {}
        self.leases: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.activations: set[str] = set()

    async def observe(self, event: RouteEventRequest) -> None:
        if not event.top_level:
            return
        if event.sender_type == "agent":
            now = time.time()
            for key, lease in self.leases.items():
                if (
                    key[0] == event.tenant_id
                    and key[1] == event.channel_id
                    and lease.get("target_bot_id") == event.sender_id
                    and lease.get("expires_at_epoch", 0) >= now
                ):
                    lease["state"] = "delivered"
                    lease["terminal_post_id"] = event.message_id
                    lease["anchor_message_id"] = event.message_id
                    lease["expires_at_epoch"] = now + self.delivered_ttl_seconds
        self.last_events[(event.tenant_id, event.channel_id)] = {
            "message_id": event.message_id,
            "sequence": event.sequence,
            "sender_id": event.sender_id,
            "sender_type": event.sender_type,
        }

    async def activate(self, request: RouteActivationRequest) -> bool:
        if request.request_id in self.activations:
            return False
        self.activations.add(request.request_id)
        ttl = self.running_ttl_seconds if request.state == "running" else self.delivered_ttl_seconds
        anchor = request.terminal_post_id or request.source_post_id
        self.last_events[(request.tenant_id, request.channel_id)] = {
            "message_id": anchor,
            "sequence": request.anchor_sequence,
            "sender_id": request.target_bot_id if request.state == "delivered" else request.user_id,
            "sender_type": "agent" if request.state == "delivered" else "human",
        }
        self.leases[(request.tenant_id, request.channel_id, request.user_id)] = {
            **request.model_dump(by_alias=False),
            "anchor_message_id": anchor,
            "expires_at_epoch": time.time() + ttl,
        }
        return True

    async def consume(
        self, *, tenant_id: str, channel_id: str, user_id: str, message_id: str
    ) -> dict[str, Any] | None:
        key = (tenant_id, channel_id, user_id)
        lease = self.leases.pop(key, None)
        if lease is None and tenant_id != "default":
            lease = self.leases.pop(("default", channel_id, user_id), None)
        previous = self.last_events.get((tenant_id, channel_id))
        if previous is None and tenant_id != "default":
            previous = self.last_events.get(("default", channel_id))
        self.last_events[(tenant_id, channel_id)] = {
            "message_id": message_id,
            "sender_id": user_id,
            "sender_type": "human",
        }
        if not lease or lease["expires_at_epoch"] < time.time():
            return None
        if not previous or previous.get("message_id") != lease.get("anchor_message_id"):
            return None
        return lease

    async def close(self) -> None:
        return None


class RedisConversationRouteStore:
    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "gmagent:conversation-route:v1:",
        delivered_ttl_seconds: int = 60,
        running_ttl_seconds: int = 600,
        event_ttl_seconds: int = 1800,
    ):
        self.client = client
        self.prefix = prefix
        self.delivered_ttl_seconds = delivered_ttl_seconds
        self.running_ttl_seconds = running_ttl_seconds
        self.event_ttl_seconds = event_ttl_seconds

    async def _call(self, operation: str, awaitable: Any) -> Any:
        """Time one Redis round trip without retaining keys or payloads."""
        started = time.perf_counter()
        try:
            result = await awaitable
        except Exception:
            observe_middleware(
                "redis_request_summary",
                "redis_client",
                int((time.perf_counter() - started) * 1000),
                False,
            )
            raise
        observe_middleware(
            "redis_request_summary",
            "redis_client",
            int((time.perf_counter() - started) * 1000),
            True,
        )
        return result

    async def _scan_keys(self, pattern: str, count: int) -> Any:
        cursor = 0
        while True:
            cursor, keys = await self._call(
                "SCAN",
                self.client.scan(cursor=cursor, match=pattern, count=count),
            )
            for key in keys:
                yield key
            if cursor == 0:
                return

    def _last_key(self, tenant_id: str, channel_id: str) -> str:
        return f"{self.prefix}last-event:{tenant_id}:{channel_id}"

    def _lease_key(self, tenant_id: str, channel_id: str, user_id: str) -> str:
        return f"{self.prefix}lease:{tenant_id}:{channel_id}:{user_id}"

    async def observe(self, event: RouteEventRequest) -> None:
        if not event.top_level:
            return
        if event.sender_type == "agent":
            pattern = self._lease_key(event.tenant_id, event.channel_id, "*")
            async for lease_key in self._scan_keys(pattern, count=32):
                lease = _json_object(await self._call("GET", self.client.get(lease_key)))
                if lease.get("target_bot_id") != event.sender_id:
                    continue
                lease["state"] = "delivered"
                lease["terminal_post_id"] = event.message_id
                lease["anchor_message_id"] = event.message_id
                await self._call("SET", self.client.set(
                    lease_key,
                    json.dumps(lease, ensure_ascii=False),
                    ex=self.delivered_ttl_seconds,
                ))
        payload = json.dumps({
            "message_id": event.message_id,
            "sequence": event.sequence,
            "sender_id": event.sender_id,
            "sender_type": event.sender_type,
        }, ensure_ascii=False)
        await self._call("SET", self.client.set(
            self._last_key(event.tenant_id, event.channel_id),
            payload,
            ex=self.event_ttl_seconds,
        ))

    async def activate(self, request: RouteActivationRequest) -> bool:
        activation_key = f"{self.prefix}activation:{request.request_id}"
        accepted = await self._call("SET", self.client.set(activation_key, "1", ex=86400, nx=True))
        if not accepted:
            return False
        ttl = self.running_ttl_seconds if request.state == "running" else self.delivered_ttl_seconds
        anchor = request.terminal_post_id or request.source_post_id
        lease = {
            **request.model_dump(by_alias=False),
            "anchor_message_id": anchor,
        }
        last = {
            "message_id": anchor,
            "sequence": request.anchor_sequence,
            "sender_id": request.target_bot_id if request.state == "delivered" else request.user_id,
            "sender_type": "agent" if request.state == "delivered" else "human",
        }
        async with self.client.pipeline(transaction=True) as pipe:
            pipe.set(
                self._lease_key(request.tenant_id, request.channel_id, request.user_id),
                json.dumps(lease, ensure_ascii=False),
                ex=ttl,
            )
            pipe.set(
                self._last_key(request.tenant_id, request.channel_id),
                json.dumps(last, ensure_ascii=False),
                ex=self.event_ttl_seconds,
            )
            await self._call("PIPELINE_EXEC", pipe.execute())
        return True

    async def consume(
        self, *, tenant_id: str, channel_id: str, user_id: str, message_id: str
    ) -> dict[str, Any] | None:
        current = json.dumps({
            "message_id": message_id,
            "sender_id": user_id,
            "sender_type": "human",
        }, ensure_ascii=False)
        from redis.exceptions import WatchError

        for effective_tenant in dict.fromkeys([tenant_id, "default"]):
            lease_key = self._lease_key(effective_tenant, channel_id, user_id)
            last_key = self._last_key(effective_tenant, channel_id)
            for _ in range(8):
                async with self.client.pipeline(transaction=True) as pipe:
                    try:
                        await self._call("WATCH", pipe.watch(lease_key, last_key))
                        raw_lease = await self._call("GET", pipe.get(lease_key))
                        raw_previous = await self._call("GET", pipe.get(last_key))
                        if not raw_lease and effective_tenant != "default":
                            await self._call("UNWATCH", pipe.unwatch())
                            break
                        lease = _json_object(raw_lease)
                        previous = _json_object(raw_previous)
                        matched = bool(
                            lease
                            and previous
                            and previous.get("message_id") == lease.get("anchor_message_id")
                        )
                        pipe.multi()
                        pipe.set(last_key, current, ex=self.event_ttl_seconds)
                        if raw_lease:
                            pipe.delete(lease_key)
                        await self._call("PIPELINE_EXEC", pipe.execute())
                        return lease if matched else None
                    except WatchError:
                        continue
        return None

    async def close(self) -> None:
        await self._call("CLOSE", self.client.aclose())


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _json_object(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    value = json.loads(raw)
    return value if isinstance(value, dict) else {}


def _member_agent_id(member: ActorRef) -> str:
    metadata = member.metadata if isinstance(member.metadata, dict) else {}
    execution = metadata.get("execution") if isinstance(metadata.get("execution"), dict) else {}
    return str(execution.get("agent_id") or "").strip()


def resolve_named_agent(text: str, members: list[ActorRef]) -> RouteResolution:
    resolution = resolve_agent_addressing(text, members)
    if resolution.matched:
        return RouteResolution(
            source="named_agent",
            target_bot_id=resolution.member_ids[0],
            target_agent_id=resolution.agent_ids[0],
            resolved_alias=resolution.resolved_alias,
            reason="matched",
            deterministic=True,
        )
    if resolution.status in {"ambiguous", "invalid"}:
        return RouteResolution(
            source="named_agent",
            resolved_alias=resolution.resolved_alias,
            reason=resolution.reason,
            deterministic=True,
        )
    return RouteResolution(reason=resolution.reason or "named_agent_not_found")

    # Legacy implementation retained below temporarily for source compatibility.
    normalized_text = _normalized(text)
    matches: list[tuple[int, ActorRef, str]] = []
    for member in members:
        if member.actor_type != "agent":
            continue
        metadata = member.metadata if isinstance(member.metadata, dict) else {}
        if metadata.get("enabled") is False:
            continue
        aliases = [member.display_name]
        aliases.extend(str(value) for value in metadata.get("aliases", []) if str(value).strip())
        for alias in aliases:
            normalized_alias = _normalized(alias)
            if not normalized_alias:
                continue
            pattern = rf"^{re.escape(normalized_alias)}(?:\s*agent)?\s*[,，:：\s]+"
            if re.match(pattern, normalized_text):
                matches.append((len(normalized_alias), member, alias))
    if not matches:
        return RouteResolution(reason="named_agent_not_found")
    matches.sort(key=lambda item: item[0], reverse=True)
    longest = matches[0][0]
    unique = {(item[1].id, _member_agent_id(item[1])): item for item in matches if item[0] == longest}
    if len(unique) != 1:
        return RouteResolution(source="named_agent", reason="named_agent_ambiguous", deterministic=True)
    _, member, alias = next(iter(unique.values()))
    agent_id = _member_agent_id(member)
    if not agent_id:
        return RouteResolution(source="named_agent", reason="named_agent_missing_execution_id", deterministic=True)
    return RouteResolution(
        source="named_agent",
        target_bot_id=member.id,
        target_agent_id=agent_id,
        resolved_alias=alias,
        reason="matched",
        deterministic=True,
    )


async def resolve_continuation(
    store: ConversationRouteStore | None,
    *,
    tenant_id: str,
    channel_id: str,
    user_id: str,
    message_id: str,
    members: list[ActorRef],
) -> RouteResolution:
    if store is None:
        return RouteResolution(reason="continuation_store_not_configured")
    lease = await store.consume(
        tenant_id=tenant_id,
        channel_id=channel_id,
        user_id=user_id,
        message_id=message_id,
    )
    if not lease:
        return RouteResolution(reason="continuation_not_matched")
    member = next(
        (
            item for item in members
            if item.actor_type == "agent"
            and item.id == str(lease.get("target_bot_id") or "")
            and _member_agent_id(item) == str(lease.get("target_agent_id") or "")
            and (item.metadata or {}).get("enabled") is not False
        ),
        None,
    )
    if member is None:
        return RouteResolution(source="continuation_lease", reason="continuation_target_unavailable", deterministic=True)
    return RouteResolution(
        source="continuation_lease",
        target_bot_id=member.id,
        target_agent_id=_member_agent_id(member),
        reason="matched",
        deterministic=True,
    )
