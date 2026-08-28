from __future__ import annotations

"""Safe accessors for capability-scoped Action Schema variants."""

from copy import deepcopy
from typing import Any


def copy_interaction_variant(schema: dict[str, Any]) -> dict[str, Any] | None:
    interaction = schema.get("properties", {}).get("interaction", {})
    variants = interaction.get("anyOf") or []
    if variants and isinstance(variants[0], dict):
        return deepcopy(variants[0])
    if interaction.get("type") == "object":
        return deepcopy(interaction)
    return None


__all__ = ["copy_interaction_variant"]
