from __future__ import annotations

"""Runtime-state fixtures for post-dispatch golden evaluations.

The normal golden suite starts from an empty group.  Lifecycle evaluations
need a deterministic precondition such as "task revision 3 is running" or
"the execution has just failed".  This module is deliberately limited to the
evaluation harness: it seeds the same RuntimeStateStore used in production and
applies explicit transport events without teaching the intent engine fixture-
specific rules.
"""

import copy
from typing import Any


_FIXTURE_ID_FIELDS = {
    "id",
    "groupId",
    "group_id",
    "message_id",
    "before_message_id",
    "task_id",
    "source_task_id",
    "sourceTaskId",
    "agent_task_id",
    "work_intent_id",
    "source_work_intent_id",
    "execution_id",
}


def evaluation_fixture_identifiers(case: dict[str, Any]) -> list[str]:
    """Collect runtime identifiers that must be opaque during inference."""

    values: set[str] = set()

    def visit(value: Any, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                visit(child, str(child_key))
            return
        if isinstance(value, list):
            for child in value:
                visit(child, key)
            return
        if key in _FIXTURE_ID_FIELDS and isinstance(value, str) and value.strip():
            values.add(value.strip())

    visit(case.get("initial_runtime_state") or {})
    visit(case.get("runtime_events") or [])
    return sorted(values)


def seed_evaluation_runtime(
    engine: Any,
    initial_state: dict[str, Any] | None,
    *,
    group_members: list[dict[str, Any]],
) -> None:
    if not initial_state:
        return
    store = getattr(engine, "store", None)
    if store is None or not hasattr(store, "restore"):
        raise TypeError("engine_does_not_support_runtime_state_fixture")
    store.restore(copy.deepcopy(initial_state))
    if hasattr(store, "set_formation_context"):
        store.set_formation_context(group_members=group_members)


def apply_evaluation_runtime_events(
    engine: Any,
    events: list[dict[str, Any]],
    *,
    before_message_id: str,
) -> list[dict[str, Any]]:
    """Apply transport events scheduled immediately before one user message."""

    selected = [
        copy.deepcopy(event)
        for event in events
        if str(event.get("before_message_id") or "") == before_message_id
    ]
    if not selected:
        return []
    store = getattr(engine, "store", None)
    if store is None:
        raise TypeError("engine_does_not_support_runtime_event_fixture")
    for event in selected:
        _apply_record_updates(
            store.tasks,
            event.get("task_updates") or [],
            collection_name="task",
        )
        _apply_record_updates(
            store.agent_tasks,
            event.get("agent_task_updates") or [],
            collection_name="agent_task",
        )
    return selected


def _apply_record_updates(
    collection: Any,
    updates: list[dict[str, Any]],
    *,
    collection_name: str,
) -> None:
    records = (
        collection
        if isinstance(collection, dict)
        else {
            str(item.get("id")): item
            for item in collection
            if isinstance(item, dict) and item.get("id")
        }
    )
    for update in updates:
        record_id = str(update.get("id") or "")
        patch = update.get("set") or {}
        if not record_id or not isinstance(patch, dict):
            raise ValueError(f"invalid_{collection_name}_runtime_update")
        target = records.get(record_id)
        if target is None:
            raise KeyError(f"unknown_{collection_name}:{record_id}")
        target.update(copy.deepcopy(patch))


__all__ = [
    "apply_evaluation_runtime_events",
    "evaluation_fixture_identifiers",
    "seed_evaluation_runtime",
]
