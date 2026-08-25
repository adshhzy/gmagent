from __future__ import annotations

"""Local enforcement for provider-specific JSON Schema scopes."""

from typing import Any

from jsonschema import Draft202012Validator


def validate_schema_data(
    data: dict[str, Any], schema: dict[str, Any], *, error_prefix: str,
) -> None:
    root = next(Draft202012Validator(schema).iter_errors(data), None)
    if root is None:
        return
    error = max(_leaf_errors(root), key=lambda value: len(value.absolute_path))
    path = ".".join(str(value) for value in error.absolute_path) or "$"
    raise ValueError(f"{error_prefix}:{path}:{error.message}")


def _leaf_errors(error: Any) -> list[Any]:
    if not error.context:
        return [error]
    return [child for item in error.context for child in _leaf_errors(item)]


__all__ = ["validate_schema_data"]
