from __future__ import annotations

import os
import uuid

import pytest

from gmagent.conversation_routing import (
    RedisConversationRouteStore,
    RouteActivationRequest,
    RouteEventRequest,
)


@pytest.mark.asyncio
async def test_real_redis_atomic_single_use_and_interruption() -> None:
    redis_url = os.getenv("GMAGENT_TEST_REDIS_URL", "").strip()
    if not redis_url:
        pytest.skip("GMAGENT_TEST_REDIS_URL is not configured")
    from redis.asyncio import from_url

    prefix = f"test:gmagent-route:{uuid.uuid4().hex}:"
    store = RedisConversationRouteStore(
        from_url(redis_url),
        prefix=prefix,
        delivered_ttl_seconds=60,
    )
    try:
        activated = await store.activate(RouteActivationRequest(
            requestId="delivery-1",
            channelId="channel-a",
            userId="user-a",
            targetAgentId="agent-a",
            targetBotId="bot-a",
            sourcePostId="source-a",
            rootRunId="run-a",
            terminalPostId="reply-a",
            state="delivered",
        ))
        first = await store.consume(
            tenant_id="default",
            channel_id="channel-a",
            user_id="user-a",
            message_id="followup-a",
        )
        second = await store.consume(
            tenant_id="default",
            channel_id="channel-a",
            user_id="user-a",
            message_id="followup-b",
        )

        assert activated
        assert first is not None
        assert first["target_agent_id"] == "agent-a"
        assert second is None

        await store.activate(RouteActivationRequest(
            requestId="delivery-2",
            channelId="channel-a",
            userId="user-a",
            targetAgentId="agent-a",
            targetBotId="bot-a",
            sourcePostId="source-b",
            rootRunId="run-b",
            terminalPostId="reply-b",
            state="delivered",
        ))
        await store.observe(RouteEventRequest(
            eventId="interjection",
            channelId="channel-a",
            messageId="other-message",
            senderId="user-b",
            senderType="human",
            topLevel=True,
        ))
        interrupted = await store.consume(
            tenant_id="default",
            channel_id="channel-a",
            user_id="user-a",
            message_id="followup-c",
        )
        assert interrupted is None
    finally:
        client = store.client
        keys = await client.keys(f"{prefix}*")
        if keys:
            await client.delete(*keys)
        await store.close()
