from __future__ import annotations

"""Identity-only group directory projection; no intent decisions live here."""

import re
from typing import Any

from ..schema import ChatMessage


def compact_directory(
    members: list[dict[str, Any]],
    messages: list[ChatMessage],
    *,
    max_agents: int,
) -> list[dict[str, Any]]:
    referenced = {
        str(value).lstrip("@").strip().lower()
        for message in messages
        for value in [*message.mentions, *_inline_mentions(message.text)]
        if str(value).strip()
    }
    authors = {
        value.lower()
        for message in messages
        for value in (message.author, message.author_id or "")
        if value
    }
    selected: list[dict[str, Any]] = []
    deferred_agents: list[dict[str, Any]] = []
    for member in members:
        if not isinstance(member, dict):
            continue
        compact = _member_view(member)
        exact = {compact["id"].lower(), compact["name"].lower()}.intersection(
            referenced | authors
        )
        if compact["actor_type"] != "agent" or exact:
            selected.append(compact)
        else:
            deferred_agents.append(compact)
    remaining = max(0, max_agents - len(selected))
    return [*selected, *deferred_agents[:remaining]][:max_agents]


def _member_view(member: dict[str, Any]) -> dict[str, Any]:
    member_id = str(member.get("id") or member.get("user_id") or "")
    name = str(
        member.get("name") or member.get("displayName")
        or member.get("display_name") or member_id
    )
    actor_type = str(
        member.get("actor_type") or member.get("actorType") or "human"
    )
    roles = [str(value) for value in member.get("roles") or []]
    role = str(member.get("role") or (roles[0] if roles else "member"))
    return {
        "id": member_id or name,
        "name": name,
        "actor_type": actor_type,
        "role": role,
        "capability_ids": _member_capability_ids(member),
        "formation_authority": bool(
            member.get("formation_authority")
            or member.get("decision_authority")
            or role in {
                "decision_maker", "project_manager", "product_owner",
                "incident_commander", "负责人", "项目经理",
            }
        ),
    }


def _member_capability_ids(member: dict[str, Any]) -> list[str]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    values = [
        *(member.get("capabilities") or []),
        *(metadata.get("capabilities") or []),
    ]
    return sorted({
        str(item.get("id") if isinstance(item, dict) else item).strip()
        for item in values
        if str(item.get("id") if isinstance(item, dict) else item).strip()
    })


def _inline_mentions(text: str) -> list[str]:
    return re.findall(r"@([^\s，,。；;:：!?！？]+)", str(text or ""))


__all__ = ["compact_directory"]
