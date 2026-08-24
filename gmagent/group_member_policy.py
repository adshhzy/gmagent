from __future__ import annotations

from typing import Any, Iterable


def member_name(member: dict[str, Any]) -> str:
    """Return the canonical display name used by IM and task records."""
    return str(
        member.get("name")
        or member.get("displayName")
        or member.get("display_name")
        or ""
    ).strip()


def member_actor_type(member: dict[str, Any]) -> str:
    """Normalize actor type while preserving legacy ``*Agent`` members.

    New group registrations should always provide ``actorType``. Older local
    presets only named Agents, however. Name inference is deliberately limited
    to the unambiguous ``Agent`` suffix so an explicit human group remains a
    closed execution boundary.
    """
    actor_type = str(
        member.get("actor_type") or member.get("actorType") or ""
    ).strip().casefold()
    if actor_type:
        return actor_type
    return "agent" if member_name(member).casefold().endswith("agent") else ""


def is_agent_member(member: Any) -> bool:
    return isinstance(member, dict) and member_actor_type(member) == "agent"


def is_human_member(member: Any) -> bool:
    return isinstance(member, dict) and member_actor_type(member) == "human"


def member_references(member: dict[str, Any]) -> set[str]:
    return {
        value
        for value in {
            str(member.get("id") or "").strip(),
            member_name(member),
        }
        if value
    }


def actor_references(
    members: Iterable[dict[str, Any]],
    actor_type: str,
) -> set[str]:
    expected = str(actor_type or "").strip().casefold()
    return {
        reference
        for member in members
        if isinstance(member, dict) and member_actor_type(member) == expected
        for reference in member_references(member)
    }


def has_configured_agent(members: Iterable[dict[str, Any]]) -> bool:
    """Return whether explicit membership contains an executable Agent."""
    return any(is_agent_member(member) for member in members)


def group_has_executable_agent(members: list[dict[str, Any]]) -> bool:
    """Preserve legacy open-world behavior only when membership is absent."""
    return not members or has_configured_agent(members)
