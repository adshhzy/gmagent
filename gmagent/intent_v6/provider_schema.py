from __future__ import annotations

"""Provider-portable JSON Schema transformations without domain semantics."""

import copy
from typing import Any


def inline_local_schema_refs(
    value: Any,
    definitions: dict[str, Any],
) -> Any:
    """Inline local definitions for providers with fragile ``$ref`` support."""

    if isinstance(value, list):
        return [inline_local_schema_refs(item, definitions) for item in value]
    if not isinstance(value, dict):
        return value
    reference = value.get("$ref")
    if isinstance(reference, str) and reference.startswith("#/$defs/"):
        name = reference.rsplit("/", 1)[-1]
        if name not in definitions:
            raise ValueError(f"unknown local schema definition: {name}")
        return inline_local_schema_refs(
            copy.deepcopy(definitions[name]), definitions,
        )
    return {
        key: inline_local_schema_refs(item, definitions)
        for key, item in value.items()
        if key != "$defs"
    }


__all__ = ["inline_local_schema_refs"]
