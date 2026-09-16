from __future__ import annotations

"""Canonical compact view of one trusted group-directory member."""

from typing import Any


def member_view(member: dict[str, Any]) -> dict[str, Any]:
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
    capabilities = _capabilities(member)
    result = {
        "id": member_id or name,
        "name": name,
        "actor_type": actor_type,
        "role": role,
        "capability_ids": [item["id"] for item in capabilities],
        "formation_authority": bool(
            member.get("formation_authority")
            or member.get("decision_authority")
            or member.get("decisionAuthority")
            or role in {
                "decision_maker", "project_manager", "product_owner",
                "incident_commander", "requester", "负责人", "项目经理",
                "请求人",
            }
        ),
    }
    metadata = member.get("metadata")
    if isinstance(metadata, dict) and "execution_authority" in metadata:
        # Preserve the exact trusted policy, including invalid values so the
        # consumer can fail closed. Absence adds no field to legacy payloads.
        result["execution_authority"] = metadata["execution_authority"]
    return result


def _capabilities(member: dict[str, Any]) -> list[dict[str, str]]:
    metadata = member.get("metadata") if isinstance(member.get("metadata"), dict) else {}
    values = [
        *(member.get("capabilities") or []),
        *(metadata.get("capabilities") or []),
    ]
    result: dict[str, dict[str, str]] = {}
    for item in values:
        capability_id = str(
            item.get("id") if isinstance(item, dict) else item
        ).strip()
        if capability_id:
            result[capability_id] = {
                "id": capability_id,
                "name": str(
                    item.get("name") if isinstance(item, dict) else item
                ).strip() or capability_id,
            }
    return [result[key] for key in sorted(result)]


__all__ = ["member_view"]
