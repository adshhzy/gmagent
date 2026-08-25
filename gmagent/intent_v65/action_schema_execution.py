from __future__ import annotations

"""Execution affordance helpers for scoped Action provider schemas."""

from typing import Any


def execution_variants(schema: dict[str, Any]) -> list[dict[str, Any]]:
    items = schema["properties"]["execution"]["items"]
    return list(items.get("anyOf") or [items])


def execution_actions(schema: dict[str, Any]) -> set[str]:
    return {
        action
        for variant in execution_variants(schema)
        for action in variant["properties"]["action"]["enum"]
    }


def set_execution_actions(
    schema: dict[str, Any], allowed: set[str],
) -> None:
    kept: list[dict[str, Any]] = []
    for variant in execution_variants(schema):
        selected = sorted(
            set(variant["properties"]["action"]["enum"]) & allowed
        )
        if selected:
            variant["properties"]["action"]["enum"] = selected
            kept.append(variant)
    if kept:
        schema["properties"]["execution"]["items"]["anyOf"] = kept
    else:
        schema["properties"]["execution"]["maxItems"] = 0


__all__ = ["execution_actions", "execution_variants", "set_execution_actions"]
