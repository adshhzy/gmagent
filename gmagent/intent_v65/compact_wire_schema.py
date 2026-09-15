from __future__ import annotations

"""Small helpers for lossless provider-wire key aliases."""

from copy import deepcopy
from typing import Any


def rename_object_keys(
    schema: dict[str, Any],
    aliases: dict[str, str],
) -> None:
    """Rename one object shape and its local conditional references in place."""

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return
    renamed: dict[str, Any] = {}
    for key, value in properties.items():
        alias = aliases.get(key, key)
        item = deepcopy(value)
        if alias != key and isinstance(item, dict):
            item["description"] = f"Domain field: {key}."
        renamed[alias] = item
    schema["properties"] = renamed
    schema["required"] = [
        aliases.get(key, key) for key in schema.get("required") or []
    ]
    for constraint in schema.get("allOf") or []:
        _rename_references(constraint, aliases)


def cloned_with_renamed_keys(
    schema: dict[str, Any],
    aliases: dict[str, str],
) -> dict[str, Any]:
    result = deepcopy(schema)
    rename_object_keys(result, aliases)
    return result


def decode_object_keys(value: Any, aliases: dict[str, str]) -> Any:
    """Expand aliases without ever overwriting a second spelling of a field."""

    if not isinstance(value, dict):
        return value
    reverse = {short: long for long, short in aliases.items()}
    result = {}
    for key, item in value.items():
        decoded_key = reverse.get(key, key)
        if decoded_key in result:
            raise ValueError(f"compact_wire_alias_collision:{decoded_key}")
        result[decoded_key] = item
    return result


def _rename_references(value: Any, aliases: dict[str, str]) -> None:
    if isinstance(value, list):
        for item in value:
            _rename_references(item, aliases)
        return
    if not isinstance(value, dict):
        return
    properties = value.get("properties")
    if isinstance(properties, dict):
        value["properties"] = {
            aliases.get(key, key): item for key, item in properties.items()
        }
    required = value.get("required")
    if isinstance(required, list):
        value["required"] = [aliases.get(key, key) for key in required]
    for item in value.values():
        _rename_references(item, aliases)


__all__ = [
    "cloned_with_renamed_keys",
    "decode_object_keys",
    "rename_object_keys",
]
