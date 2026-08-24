from __future__ import annotations

"""Identity-only group directory projection; no intent decisions live here."""

import re
from typing import Any

from ..schema import ChatMessage
from .directory_member import member_view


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
    return project_directory(
        members,
        referenced_refs=tuple(referenced),
        author_refs=tuple(authors),
        max_agents=max_agents,
    )


def project_directory(
    members: list[dict[str, Any]],
    *,
    referenced_refs: tuple[str, ...] = (),
    author_refs: tuple[str, ...] = (),
    max_agents: int = 12,
    max_other_humans: int = 4,
) -> list[dict[str, Any]]:
    """Keep exact identities, then a bounded Agent/authority catalog.

    The old total-row cap let ordinary human members consume every slot and
    silently hid unmentioned Agents from the semantic model.  The budgets are
    now per category; exact mentions and current authors are never evicted.
    """

    exact_refs = {
        str(value).lstrip("@").strip().casefold()
        for value in (*referenced_refs, *author_refs)
        if str(value).strip()
    }
    exact: list[dict[str, Any]] = []
    agents: list[dict[str, Any]] = []
    authority_humans: list[dict[str, Any]] = []
    other_humans: list[dict[str, Any]] = []
    for member in members:
        if not isinstance(member, dict):
            continue
        compact = member_view(member)
        is_exact = bool(
            {compact["id"].casefold(), compact["name"].casefold()}
            .intersection(exact_refs)
        )
        if is_exact:
            exact.append(compact)
        elif compact["actor_type"] == "agent":
            agents.append(compact)
        elif compact["formation_authority"]:
            authority_humans.append(compact)
        else:
            other_humans.append(compact)
    exact_agent_count = sum(item["actor_type"] == "agent" for item in exact)
    human_tail = [*authority_humans, *other_humans][:max_other_humans]
    return [
        *exact,
        *agents[:max(0, max_agents - exact_agent_count)],
        *human_tail,
    ]


def _inline_mentions(text: str) -> list[str]:
    return re.findall(r"@([^\s，,。；;:：!?！？]+)", str(text or ""))


__all__ = ["compact_directory", "project_directory"]
