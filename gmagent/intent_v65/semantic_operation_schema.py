from __future__ import annotations

"""JSON-Schema invariants for one TaskDelta's scalar fact operations."""

from typing import Any


SCALAR_FIELDS = (
    "title", "objective", "deliverable", "owner", "accountable_owner",
    "execution_owner", "deadline", "priority",
)


def constrain_scalar_cardinality(field_ops: dict[str, Any]) -> None:
    """Allow at most one current mutation for each exclusive scalar slot."""

    field_ops["allOf"] = [
        {
            "contains": {
                "type": "object",
                "properties": {"field": {"const": field}},
                "required": ["field"],
            },
            "minContains": 0,
            "maxContains": 1,
        }
        for field in SCALAR_FIELDS
    ]


__all__ = ["SCALAR_FIELDS", "constrain_scalar_cardinality"]
