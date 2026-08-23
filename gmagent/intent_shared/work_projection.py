from __future__ import annotations

"""Bounded fact projection for one retrieved work record."""

from typing import Any, Iterable


def work_view(
    kind: str,
    record: dict[str, Any],
    *,
    max_fact_items: int,
) -> dict[str, Any]:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else record
    )
    facts: list[dict[str, Any]] = []
    for field in ("title", "objective", "deliverable", "owner", "deadline", "priority"):
        value = description.get(field)
        if value not in (None, "", [], {}):
            facts.append({"field": field, "value": value})
    collections = [
        (field, list(description.get(runtime_field) or []))
        for field, runtime_field in (
            ("constraints", "constraints"),
            ("dependency", "dependencies"),
            ("risk", "risks"),
            ("acceptance_criteria", "acceptance_criteria"),
            ("scope", "scope"),
            ("inputs", "inputs"),
            ("execution_steps", "execution_steps"),
            ("participants", "participants"),
        )
    ]
    depth = 0
    while len(facts) < max_fact_items and any(
        depth < len(values) for _, values in collections
    ):
        for field, values in collections:
            if depth < len(values) and len(facts) < max_fact_items:
                facts.append({"field": field, "value": str(values[depth])[:320]})
        depth += 1
    view = {
        "type": kind,
        "id": str(record.get("id")),
        "work_intent_id": str(record.get("work_intent_id") or ""),
        "phase": work_phase(kind, record),
        "status": str(record.get("status") or "open"),
        "revision": int(record.get("revision") or 0),
        "title": work_title(record)[:180],
        "facts": facts[:max_fact_items],
        "unresolved_fields": list(
            record.get("missing_fields")
            or record.get("formation_missing_fields")
            or []
        )[:8],
        "has_conflict": bool(record.get("has_unresolved_conflicts")),
        "evidence_message_ids": sorted(evidence_ids(record))[-12:],
    }
    plan = description.get("user_execution_plan") or record.get(
        "user_execution_plan"
    )
    if isinstance(plan, dict) and isinstance(plan.get("subtasks"), list):
        view["user_execution_plan"] = {
            "mode": plan.get("mode"),
            "preserve_topology": bool(plan.get("preserve_topology")),
            "subtasks": [
                {
                    key: item.get(key)
                    for key in ("id", "label", "assigned_agent", "deps")
                    if item.get(key) not in (None, "", [])
                }
                for item in plan["subtasks"][:8]
                if isinstance(item, dict)
            ],
        }
    return view


def work_phase(kind: str, record: dict[str, Any]) -> str:
    status = str(record.get("status") or "")
    if status in {"cancelled", "ignored", "rejected"}:
        return "rejected"
    if status in {"completed", "closed"}:
        return "closed"
    if kind == "task":
        return "running" if status in {"running", "in_progress"} else "committed"
    return "candidate" if kind == "candidate" else "ephemeral"


def work_title(record: dict[str, Any]) -> str:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = (
        event.get("task_description")
        if isinstance(event.get("task_description"), dict)
        else {}
    )
    return str(
        record.get("title") or description.get("title")
        or record.get("goal") or ""
    ).strip()


def work_text(record: dict[str, Any]) -> str:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    description = event.get("task_description") or {}
    return " ".join(str(value) for value in (
        record.get("id"), record.get("title"), record.get("goal"),
        record.get("objective"), record.get("deliverable"),
        description.get("title"), description.get("objective"),
        description.get("deliverable"), description.get("scope"),
        description.get("constraints"),
    ) if value)


def evidence_ids(record: dict[str, Any]) -> set[str]:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    values: Iterable[Any] = [
        *(record.get("evidence_message_ids") or []),
        *(event.get("evidence_message_ids") or []),
        record.get("message_id"),
    ]
    return {str(value) for value in values if value}


__all__ = ["evidence_ids", "work_text", "work_title", "work_view"]
