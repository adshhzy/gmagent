from __future__ import annotations

"""Directory-backed actor equivalence for semantic golden scoring."""

import re
from typing import Any


def actors_equivalent(
    left: Any,
    right: Any,
    members: list[dict[str, Any]] | None,
) -> bool:
    left_key = _normalize(left)
    right_key = _normalize(right)
    if not left_key or not right_key:
        return False
    if left_key == right_key:
        return True
    for member in members or []:
        aliases = _member_aliases(member)
        if left_key in aliases and right_key in aliases:
            return True
    return False


def _member_aliases(member: dict[str, Any]) -> set[str]:
    metadata = member.get("metadata") or {}
    execution = metadata.get("execution") or {}
    values = [
        member.get("id"), member.get("name"), member.get("displayName"),
        member.get("display_name"), *(member.get("aliases") or []),
        *(metadata.get("aliases") or []), execution.get("agent_name"),
    ]
    return {_normalize(value) for value in values if _normalize(value)}


def _normalize(value: Any) -> str:
    return re.sub(
        r"[^0-9a-z\u4e00-\u9fff%]+", "", str(value or "").lower()
    )


__all__ = ["actors_equivalent"]
