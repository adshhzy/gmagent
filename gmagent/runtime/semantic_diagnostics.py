from __future__ import annotations

"""Bound semantic contract diagnostics for runtime observability."""

from copy import deepcopy
from typing import Any, Iterable


def project_semantic_diagnostics(
    items: Iterable[dict[str, Any]] | None,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Keep repair evidence, not raw provider responses or prompt context."""

    projected: list[dict[str, Any]] = []
    for item in list(items or [])[:limit]:
        if not isinstance(item, dict):
            continue
        projected.append({
            "message_id": str(item.get("message_id") or "")[:200],
            "item_index": item.get("item_index"),
            "category": str(item.get("category") or "")[:120],
            "error": str(item.get("error") or "")[:2000],
            "invalid_observation": _bounded_value(
                item.get("invalid_observation"), depth=0
            ),
        })
    return projected


def _bounded_value(value: Any, *, depth: int) -> Any:
    if depth >= 4:
        return "<depth-limited>"
    if isinstance(value, dict):
        return {
            str(key)[:120]: _bounded_value(item, depth=depth + 1)
            for key, item in list(value.items())[:30]
        }
    if isinstance(value, (list, tuple)):
        return [_bounded_value(item, depth=depth + 1) for item in value[:30]]
    if isinstance(value, str):
        return value[:1000]
    if value is None or isinstance(value, (bool, int, float)):
        return deepcopy(value)
    return str(value)[:1000]


__all__ = ["project_semantic_diagnostics"]
