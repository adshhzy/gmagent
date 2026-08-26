from __future__ import annotations

"""Canonical, bounded facts for semantic work retrieval."""

from typing import Any


_CANONICAL_FIELDS = (
    "title", "objective", "deliverable", "owner", "accountable_owner",
    "execution_owner", "deadline", "priority", "participants", "reviewers",
    "approvers", "delivery_recipients", "constraints", "dependencies",
    "risks", "acceptance_criteria", "scope", "inputs", "execution_steps",
    "user_execution_plan",
)
_ROLE_FIELDS = (
    "accountable_owner", "execution_owner", "owner", "participants",
    "reviewers", "approvers", "delivery_recipients",
)
_PLAN_FIELDS = (
    "id", "label", "objective", "deliverable", "assigned_agent",
    "assignment_source", "assignment_policy", "deps", "acceptance_criteria",
)


def canonical_work_description(record: dict[str, Any]) -> dict[str, Any]:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    legacy = event.get("task_description")
    result = dict(legacy) if isinstance(legacy, dict) else {}
    for field in _CANONICAL_FIELDS:
        if field in record:
            result[field] = record[field]
    return result


def compact_work_facts(
    description: dict[str, Any], max_items: int,
) -> list[dict[str, Any]]:
    facts = [
        {"field": field, "value": description[field]}
        for field in ("title", "objective", "deliverable", "deadline", "priority")
        if description.get(field) not in (None, "", [], {})
    ]
    collections = [
        (field, list(description.get(runtime_field) or []))
        for field, runtime_field in (
            ("constraints", "constraints"), ("dependency", "dependencies"),
            ("risk", "risks"), ("acceptance_criteria", "acceptance_criteria"),
            ("scope", "scope"), ("inputs", "inputs"),
            ("execution_steps", "execution_steps"),
        )
    ]
    depth = 0
    while len(facts) < max_items and any(
        depth < len(values) for _, values in collections
    ):
        for field, values in collections:
            if depth < len(values) and len(facts) < max_items:
                facts.append({"field": field, "value": str(values[depth])[:320]})
        depth += 1
    return facts[:max_items]


def compact_work_roles(description: dict[str, Any]) -> dict[str, Any]:
    return {
        field: description[field]
        for field in _ROLE_FIELDS
        if description.get(field) not in (None, "", [], {})
    }


def compact_execution_plan(description: dict[str, Any]) -> dict[str, Any] | None:
    plan = description.get("user_execution_plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("subtasks"), list):
        return None
    return {
        "mode": plan.get("mode"),
        "preserve_topology": bool(plan.get("preserve_topology")),
        "subtasks": [
            {
                key: _bounded_plan_value(key, item.get(key))
                for key in _PLAN_FIELDS
                if item.get(key) not in (None, "", [])
            }
            for item in plan["subtasks"][:8]
            if isinstance(item, dict)
        ],
    }


def _bounded_plan_value(field: str, value: Any) -> Any:
    if isinstance(value, str):
        return value[:240]
    if field == "acceptance_criteria" and isinstance(value, list):
        return [str(item)[:180] for item in value[:4]]
    return value


__all__ = [
    "canonical_work_description", "compact_execution_plan",
    "compact_work_facts", "compact_work_roles",
]
