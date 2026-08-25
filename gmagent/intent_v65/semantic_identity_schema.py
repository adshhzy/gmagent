from __future__ import annotations

"""Runtime work identities used by the semantic provider Schema."""

from typing import Any


def runtime_work_ids(payload: dict[str, Any]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {
        "goal": [], "candidate": [], "task": [],
    }
    for collection in ("work_items", "active_work_index"):
        for item in payload.get(collection) or []:
            if not isinstance(item, dict):
                continue
            work_type = str(item.get("type") or "")
            work_id = str(item.get("id") or "")
            if (
                work_type in result
                and work_id
                and work_id not in result[work_type]
            ):
                result[work_type].append(work_id)
    return result


def typed_id_constraint(
    link_type: str, ids: list[str | None], *, create: bool = False,
) -> dict[str, Any]:
    properties: dict[str, Any] = {"link_id": {"enum": ids}}
    if create:
        properties.update({
            "event_type": {"enum": ["create"]},
            "work_relation": {"enum": ["independent_work"]},
        })
    return {
        "if": {
            "properties": {"link_type": {"const": link_type}},
            "required": ["link_type"],
        },
        "then": {"properties": properties},
    }


__all__ = ["runtime_work_ids", "typed_id_constraint"]
