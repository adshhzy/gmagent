from __future__ import annotations

import pytest

from gmagent.conversation_routing import (
    InMemoryConversationRouteStore,
    RouteActivationRequest,
    RouteEventRequest,
    resolve_continuation,
    resolve_named_agent,
)
from gmagent.integration_schema import ActorRef


def _members() -> list[ActorRef]:
    return [
        ActorRef(
            id="bot-quality",
            displayName="质量agent",
            actorType="agent",
            metadata={
                "enabled": True,
                "aliases": ["质量agent", "quality-agent"],
                "execution": {"agent_id": "agent-quality"},
            },
        ),
        ActorRef(
            id="bot-doc",
            displayName="文档agent",
            actorType="agent",
            metadata={
                "enabled": True,
                "execution": {"agent_id": "agent-doc"},
            },
        ),
    ]


def test_named_agent_vocative_resolves_channel_local_stable_ids() -> None:
    route = resolve_named_agent("质量agent，请告诉我现在是什么时间", _members())

    assert route.matched
    assert route.source == "named_agent"
    assert route.target_bot_id == "bot-quality"
    assert route.target_agent_id == "agent-quality"


def test_named_agent_does_not_match_arbitrary_substring() -> None:
    route = resolve_named_agent("我们要推进质量agent化建设", _members())

    assert not route.matched
    assert not route.deterministic


@pytest.mark.asyncio
async def test_delivered_route_is_consumed_once_by_same_user() -> None:
    store = InMemoryConversationRouteStore(delivered_ttl_seconds=60)
    await store.activate(RouteActivationRequest(
        requestId="delivered:run-1",
        channelId="channel-a",
        userId="user-a",
        targetAgentId="agent-quality",
        targetBotId="bot-quality",
        targetAgentName="质量agent",
        sourcePostId="post-user-1",
        rootRunId="run-1",
        terminalPostId="post-agent-1",
        state="delivered",
    ))

    route = await resolve_continuation(
        store,
        tenant_id="default",
        channel_id="channel-a",
        user_id="user-a",
        message_id="post-user-2",
        members=_members(),
    )
    repeated = await resolve_continuation(
        store,
        tenant_id="default",
        channel_id="channel-a",
        user_id="user-a",
        message_id="post-user-3",
        members=_members(),
    )

    assert route.matched
    assert route.source == "continuation_lease"
    assert route.target_agent_id == "agent-quality"
    assert not repeated.matched


@pytest.mark.asyncio
async def test_human_or_agent_interjection_invalidates_route() -> None:
    for sender_type in ("human", "agent"):
        store = InMemoryConversationRouteStore(delivered_ttl_seconds=60)
        await store.activate(RouteActivationRequest(
            requestId=f"delivered:{sender_type}",
            channelId="channel-a",
            userId="user-a",
            targetAgentId="agent-quality",
            targetBotId="bot-quality",
            sourcePostId="post-user-1",
            rootRunId="run-1",
            terminalPostId="post-agent-1",
            state="delivered",
        ))
        await store.observe(RouteEventRequest(
            eventId=f"event:{sender_type}",
            channelId="channel-a",
            messageId=f"interjection:{sender_type}",
            senderId="someone-else",
            senderType=sender_type,
            topLevel=True,
        ))

        route = await resolve_continuation(
            store,
            tenant_id="default",
            channel_id="channel-a",
            user_id="user-a",
            message_id=f"followup:{sender_type}",
            members=_members(),
        )

        assert not route.matched


@pytest.mark.asyncio
async def test_target_agent_reply_promotes_running_route_to_delivered_window() -> None:
    store = InMemoryConversationRouteStore(delivered_ttl_seconds=60)
    await store.activate(RouteActivationRequest(
        requestId="running:run-1",
        channelId="channel-a",
        userId="user-a",
        targetAgentId="agent-quality",
        targetBotId="bot-quality",
        sourcePostId="post-user-1",
        rootRunId="run-1",
        state="running",
    ))
    await store.observe(RouteEventRequest(
        eventId="agent-final",
        channelId="channel-a",
        messageId="post-agent-final",
        senderId="bot-quality",
        senderType="agent",
        topLevel=True,
    ))

    route = await resolve_continuation(
        store,
        tenant_id="default",
        channel_id="channel-a",
        user_id="user-a",
        message_id="post-user-2",
        members=_members(),
    )

    assert route.matched
    assert route.source == "continuation_lease"
