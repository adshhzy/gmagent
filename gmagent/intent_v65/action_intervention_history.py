from __future__ import annotations

"""Typed work-lineage lookup for avoiding repeated outward interventions."""

from typing import Any


def already_intervened_on_current_work(payload: dict[str, Any]) -> bool:
    observation = payload.get("semantic_observation") or {}
    refs = {
        f"{item.get('link_type')}:{item.get('link_id')}"
        for item in observation.get("task_deltas") or []
        if item.get("link_type") in {"candidate", "task"} and item.get("link_id")
    }
    return any(
        refs.intersection(str(ref) for ref in item.get("source_work_refs") or [])
        for item in payload.get("recent_interventions") or []
    )


__all__ = ["already_intervened_on_current_work"]
