from __future__ import annotations

"""Compact scalar/collection V6.11 fact-operation provider schema."""

from typing import Any, Callable


SCALAR_FIELDS = (
    "title", "objective", "deliverable", "owner", "accountable_owner",
    "execution_owner", "deadline", "priority",
)
COLLECTION_FIELDS = (
    "participants", "reviewers", "approvers", "delivery_recipients",
    "scope", "inputs", "execution_steps", "acceptance_criteria",
    "constraints", "dependency", "risk",
)


def fact_operation_schema(
    object_factory: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    return {"anyOf": [
        object_factory({
            "field": {"type": "string", "enum": list(fields)},
            "operation": {"type": "string", "enum": list(operations)},
            "value": {"type": ["string", "null"]},
        })
        for fields, operations in (
            (SCALAR_FIELDS, ("set", "supersede", "remove")),
            (COLLECTION_FIELDS, ("add", "set", "supersede", "remove")),
        )
    ]}


__all__ = ["COLLECTION_FIELDS", "SCALAR_FIELDS", "fact_operation_schema"]
