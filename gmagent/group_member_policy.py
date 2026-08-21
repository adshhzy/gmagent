from __future__ import annotations

import re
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
    presets only named members, however. Name inference is deliberately limited
    to the unambiguous ``Agent`` suffix; every other untyped directory member is
    a human accountability participant. Returning an empty actor type used to
    make a real named human invisible to intervention and ownership policies.
    """
    actor_type = str(
        member.get("actor_type") or member.get("actorType") or ""
    ).strip().casefold()
    if actor_type:
        return actor_type
    return "agent" if member_name(member).casefold().endswith("agent") else "human"


def is_agent_member(member: Any) -> bool:
    return isinstance(member, dict) and member_actor_type(member) == "agent"


def is_human_member(member: Any) -> bool:
    return isinstance(member, dict) and member_actor_type(member) == "human"


def member_references(member: dict[str, Any]) -> set[str]:
    references = {
        value
        for value in {
            str(member.get("id") or "").strip(),
            member_name(member),
        }
        if value
    }
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    for raw_aliases in (
        member.get("aliases"),
        member.get("alias"),
        metadata.get("aliases"),
        metadata.get("alias"),
    ):
        aliases = raw_aliases if isinstance(raw_aliases, list) else [raw_aliases]
        references.update(
            str(alias).strip().lstrip("@")
            for alias in aliases
            if str(alias or "").strip()
        )
    return references


def _directory_suffix_alias(member: dict[str, Any]) -> str | None:
    """Return a directory-derived short name, never a fuzzy substring.

    Chinese IM display names commonly use ``角色-姓名``. Providers sometimes
    preserve only the spoken name (``袁`` for ``分析-袁``). The final segment is
    a closed-world alias because it is derived from the configured directory;
    callers still require it to resolve to exactly one member. Prefix segments
    are deliberately ignored because labels such as ``负责人`` are not people.
    """

    display = member_name(member).strip().lstrip("@")
    parts = [part.strip() for part in re.split(r"[-—_:：/／]", display) if part.strip()]
    if len(parts) < 2:
        return None
    suffix = parts[-1]
    return suffix if suffix else None


def _matches_directory_reference(member: dict[str, Any], normalized: str) -> bool:
    references = {
        item.lstrip("@").casefold()
        for item in member_references(member)
        if str(item or "").strip()
    }
    suffix = _directory_suffix_alias(member)
    if suffix:
        references.add(suffix.casefold())
    return normalized in references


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


def resolve_agent_for_capabilities(
    members: Iterable[dict[str, Any]],
    required_capabilities: Iterable[Any],
) -> str | None:
    """Resolve one Agent from exact directory capability identifiers.

    Capability IDs are typed catalog data, so an exact match should outrank
    free-text overlap. Ambiguous best matches intentionally return ``None`` so
    the execution planner remains the assignment authority.
    """

    required = {
        str(value).strip().casefold()
        for value in required_capabilities
        if str(value or "").strip()
    }
    if not required:
        return None
    scored: list[tuple[int, str]] = []
    for member in members:
        if not is_agent_member(member):
            continue
        metadata = (
            member.get("metadata")
            if isinstance(member.get("metadata"), dict)
            else {}
        )
        capability_ids = {
            str(capability.get("id") or "").strip().casefold()
            for capability in metadata.get("capabilities") or []
            if isinstance(capability, dict)
            and str(capability.get("id") or "").strip()
        }
        roles = {
            str(value).strip().casefold()
            for value in (
                member.get("roles")
                if isinstance(member.get("roles"), list)
                else []
            )
            if str(value or "").strip()
        }
        matched = required.intersection(capability_ids | roles)
        if not matched:
            continue
        display = member_name(member) or str(member.get("id") or "").strip()
        if display:
            scored.append((len(matched), display))
    if not scored:
        return None
    best_score = max(score for score, _ in scored)
    best = list(dict.fromkeys(
        display for score, display in scored if score == best_score
    ))
    return best[0] if len(best) == 1 else None


def resolve_agent_reference(
    members: Iterable[dict[str, Any]],
    value: Any,
) -> str | None:
    """Resolve an Agent id/name to its canonical group display name.

    Agent identity comes from the group directory, not from an English naming
    convention. The suffix fallback preserves legacy ``*Agent`` records even
    when an older snapshot contains only a partial member directory.
    """

    reference = str(value or "").strip().lstrip("@")
    if not reference:
        return None
    member_list = [member for member in members if isinstance(member, dict)]
    normalized = reference.casefold()
    matches = [
        member_name(member) or str(member.get("id") or "").strip()
        for member in member_list
        if is_agent_member(member)
        and _matches_directory_reference(member, normalized)
    ]
    canonical = list(dict.fromkeys(item for item in matches if item))
    if len(canonical) == 1:
        return canonical[0]
    if not member_list and reference.casefold().endswith("agent"):
        # Legacy open-world snapshots are supported only when the directory is
        # genuinely absent.  A populated human-only directory is closed-world:
        # the model must never invent an executable Agent for that group.
        return reference
    return None


def resolve_human_reference(
    members: Iterable[dict[str, Any]],
    value: Any,
) -> str | None:
    """Resolve an exact human directory id/name to its canonical display name."""

    reference = str(value or "").strip().lstrip("@")
    if not reference:
        return None
    normalized = reference.casefold()
    matches = [
        member_name(member) or str(member.get("id") or "").strip()
        for member in members
        if isinstance(member, dict)
        and is_human_member(member)
        and _matches_directory_reference(member, normalized)
    ]
    canonical = list(dict.fromkeys(item for item in matches if item))
    return canonical[0] if len(canonical) == 1 else None


def group_has_executable_agent(members: list[dict[str, Any]]) -> bool:
    """Preserve legacy open-world behavior only when membership is absent."""
    return not members or has_configured_agent(members)


def explicitly_addressed_agents(
    members: Iterable[dict[str, Any]],
    text: str,
    mentions: Iterable[Any] = (),
) -> tuple[str, ...]:
    """Return canonical Agents explicitly named in the trusted IM message.

    This is an authorization primitive, not semantic intent recognition.  It
    performs exact closed-directory matching only and deliberately avoids fuzzy
    aliases or role/capability inference.
    """

    raw = str(text or "")
    normalized = raw.casefold()
    normalized_mentions = {
        str(value or "").strip().lstrip("@").casefold()
        for value in mentions
        if str(value or "").strip()
    }
    addressed: list[str] = []
    for member in members:
        if not is_agent_member(member):
            continue
        canonical = member_name(member) or str(member.get("id") or "").strip()
        if not canonical:
            continue
        references = {
            str(item or "").strip().lstrip("@").casefold()
            for item in member_references(member)
            if str(item or "").strip()
        }
        if references.intersection(normalized_mentions) or any(
            f"@{reference}" in normalized
            or (
                len(reference) >= 2
                and reference in normalized
            )
            for reference in references
        ):
            addressed.append(canonical)
    return tuple(dict.fromkeys(addressed))


def explicitly_addressed_humans(
    members: Iterable[dict[str, Any]],
    text: str,
    mentions: Iterable[Any] = (),
) -> tuple[str, ...]:
    """Return humans addressed through trusted/exact IM references.

    Human names often occur as task facts (for example, ``小王负责数据``), so
    a bare-name substring is not a safe addressee signal. Only an explicit IM
    mention or an ``@directory-reference`` in the immutable message is used.
    """

    normalized_text = str(text or "").casefold()
    normalized_mentions = {
        str(value or "").strip().lstrip("@").casefold()
        for value in mentions
        if str(value or "").strip()
    }
    addressed: list[str] = []
    for member in members:
        if not is_human_member(member):
            continue
        canonical = member_name(member) or str(member.get("id") or "").strip()
        if not canonical:
            continue
        references = {
            str(item or "").strip().lstrip("@").casefold()
            for item in member_references(member)
            if str(item or "").strip()
        }
        if references.intersection(normalized_mentions) or any(
            f"@{reference}" in normalized_text for reference in references
        ):
            addressed.append(canonical)
    return tuple(dict.fromkeys(addressed))


__all__ = [
    "actor_references",
    "explicitly_addressed_agents",
    "explicitly_addressed_humans",
    "group_has_executable_agent",
    "has_configured_agent",
    "is_agent_member",
    "is_human_member",
    "member_actor_type",
    "member_name",
    "member_references",
    "resolve_agent_for_capabilities",
    "resolve_agent_reference",
    "resolve_human_reference",
]
