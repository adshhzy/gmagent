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


def set_execution_actions(schema: dict[str, Any], allowed: set[str]) -> None:
    items = schema["properties"]["execution"]["items"]
    # A prior scope may have collapsed anyOf. Never wrap that object in itself.
    if "anyOf" not in items:
        actions = items["properties"]["action"]
        selected = sorted(set(actions["enum"]) & allowed)
        if selected:
            actions["enum"] = selected
        else:
            schema["properties"]["execution"]["maxItems"] = 0
        return

    kept: list[dict[str, Any]] = []
    for variant in execution_variants(schema):
        actions = variant["properties"]["action"]
        selected = sorted(set(actions["enum"]) & allowed)
        if selected:
            actions["enum"] = selected
            kept.append(variant)
    if kept:
        items["anyOf"] = kept
    else:
        schema["properties"]["execution"]["maxItems"] = 0

__all__ = ["execution_actions", "execution_variants", "set_execution_actions"]
