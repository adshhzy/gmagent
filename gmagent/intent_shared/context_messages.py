from __future__ import annotations

"""Bounded chat-history projections for semantic observation."""

from typing import Any

from ..schema import ChatMessage


def select_history(
    messages: list[ChatMessage],
    selected_work: list[dict[str, Any]],
    *,
    max_messages: int,
    max_chars: int,
) -> list[ChatMessage]:
    evidence = {
        str(value)
        for work in selected_work
        for value in work.get("evidence_message_ids") or []
    }
    selected = [item for item in messages if item.id in evidence]
    selected.extend(messages[-max_messages:])
    by_id = {item.id: item for item in selected}
    ordered = [item for item in messages if item.id in by_id]
    result: list[ChatMessage] = []
    chars = 0
    for item in reversed(ordered):
        size = len(item.text)
        if result and chars + size > max_chars:
            continue
        result.append(item)
        chars += size
        if len(result) >= max_messages:
            break
    return list(reversed(result))


def select_formation_history(
    messages: list[ChatMessage],
    *,
    excluded_ids: set[str],
    enabled: bool,
    max_messages: int,
    max_chars: int,
) -> list[ChatMessage]:
    """Expose an origin/bridge view only when no existing work matches."""

    if not enabled or max_messages <= 0:
        return []
    eligible = [item for item in messages if item.id not in excluded_ids]
    if not eligible:
        return []
    candidates = [eligible[0], *eligible[-max(0, max_messages - 1):]]
    unique = {item.id: item for item in candidates}
    result: list[ChatMessage] = []
    chars = 0
    for item in eligible:
        if item.id not in unique:
            continue
        size = len(item.text)
        if result and chars + size > max_chars:
            continue
        result.append(item)
        chars += size
    return result


def message_view(message: ChatMessage) -> dict[str, Any]:
    return {
        "id": message.id,
        "author": message.author,
        "author_id": message.author_id,
        "author_type": message.author_type,
        "text": message.text,
        "timestamp": message.timestamp,
        "mentions": list(message.mentions),
        "reply_to_message_id": message.reply_to_message_id,
        "thread_id": message.thread_id,
    }


def message_sequence(message: ChatMessage) -> int | None:
    value = message.metadata.get("sequence") if message.metadata else None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


__all__ = [
    "message_sequence", "message_view", "select_formation_history",
    "select_history",
]
