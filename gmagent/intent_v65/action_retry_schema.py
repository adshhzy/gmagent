from __future__ import annotations

"""Project retry affordances from the already-scoped provider schema."""

from typing import Any


def legal_interaction_actions(schema: dict[str, Any]) -> list[str]:
    actions: set[str] = set()
    for variant in schema.get("properties", {}).get("interaction", {}).get(
        "anyOf", []
    ):
        if isinstance(variant, dict):
            actions.update(
                variant.get("properties", {}).get("action", {}).get("enum", [])
            )
    return sorted(actions)


def legal_execution_actions(schema: dict[str, Any]) -> list[str]:
    execution = schema.get("properties", {}).get("execution", {})
    if execution.get("maxItems") == 0:
        return []
    items = execution.get("items", {})
    variants = items.get("anyOf") or [items]
    return sorted({
        action
        for variant in variants
        if isinstance(variant, dict)
        for action in variant.get("properties", {}).get("action", {}).get(
            "enum", []
        )
    })


def required_closed_shape(
    schema: dict[str, Any],
    interactions: list[str],
    executions: list[str],
) -> dict[str, Any] | None:
    """Project singleton choices; leave every open semantic choice to the LLM."""

    if interactions or executions:
        return None
    participation = schema["properties"]["participation"]["properties"]
    readiness = schema["properties"]["work_readiness"]["items"]["properties"]
    fields = {
        "participation.disposition": _singleton(
            participation["disposition"].get("enum")
        ),
        "participation.basis": _singleton(participation["basis"].get("enum")),
        "participation.human_coverage": _singleton(
            participation["human_coverage"].get("enum")
        ),
        "work_readiness[].collaboration_state": _singleton(
            readiness["collaboration_state"].get("enum")
        ),
    }
    return {
        "interaction": None,
        "execution": [],
        **{key: value for key, value in fields.items() if value is not None},
    }


def _singleton(values: Any) -> Any:
    return values[0] if isinstance(values, list) and len(values) == 1 else None


__all__ = [
    "legal_execution_actions", "legal_interaction_actions",
    "required_closed_shape",
]
