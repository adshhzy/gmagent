from __future__ import annotations

"""Normalize IM input and merge external history without semantic decisions."""

import uuid
from datetime import UTC, datetime
from typing import Any

from ..schema import ChatMessage, ChatMessageIn


def normalize_message(raw: ChatMessageIn | dict[str, Any]) -> ChatMessage:
    parsed = raw if isinstance(raw, ChatMessageIn) else ChatMessageIn.model_validate(raw)
    return ChatMessage(
        id=parsed.id or f"m_{uuid.uuid4().hex[:10]}",
        groupId=parsed.group_id or "default",
        author=parsed.author or "anonymous",
        authorId=parsed.author_id,
        authorType=parsed.author_type,
        text=parsed.text or "",
        timestamp=parsed.timestamp or datetime.now(UTC).isoformat(),
        mentions=parsed.mentions,
        replyToMessageId=parsed.reply_to_message_id,
        threadId=parsed.thread_id,
        metadata=parsed.metadata,
    )


def merge_external_recent_messages(
    external_context: dict[str, Any] | None,
    local: list[ChatMessage],
    current: ChatMessage,
    limit: int,
) -> list[ChatMessage]:
    if not isinstance(external_context, dict):
        return local
    merged = {item.id: item for item in local if item.id != current.id}
    raw_items = (
        external_context.get("recentMessages")
        or external_context.get("recent_messages")
        or []
    )
    for raw in raw_items:
        item = _parse_external_message(raw, current.group_id)
        if item is not None and item.id != current.id:
            merged[item.id] = item
    return sorted(merged.values(), key=lambda item: item.timestamp)[-limit:]


def _parse_external_message(
    raw: Any,
    default_group_id: str,
) -> ChatMessage | None:
    if not isinstance(raw, dict):
        return None
    try:
        return ChatMessage.model_validate({
            "id": raw.get("id") or raw.get("messageId") or raw.get("message_id"),
            "groupId": raw.get("groupId") or raw.get("group_id") or default_group_id,
            "author": raw.get("author") or raw.get("senderName") or raw.get("sender_name"),
            "authorId": raw.get("authorId") or raw.get("author_id") or raw.get("senderId"),
            "authorType": raw.get("authorType") or raw.get("author_type") or "human",
            "text": raw.get("text") or raw.get("content"),
            "timestamp": raw.get("timestamp") or raw.get("createdAt") or raw.get("created_at"),
            "mentions": raw.get("mentions") or [],
            "replyToMessageId": raw.get("replyToMessageId") or raw.get("reply_to_message_id"),
            "threadId": raw.get("threadId") or raw.get("thread_id"),
            "metadata": raw.get("metadata") or {},
        })
    except (TypeError, ValueError):
        return None


__all__ = ["merge_external_recent_messages", "normalize_message"]
