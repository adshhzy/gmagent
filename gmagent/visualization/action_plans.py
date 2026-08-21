from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable


def action_plan_id(record: dict[str, Any]) -> str:
    return str(record.get("id") or record.get("action_plan_id") or "").strip()


def _items(record: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = record.get(key) or []
    return [item for item in value if isinstance(item, dict)]


def _v6_execution_actions(record: dict[str, Any]) -> list[dict[str, Any]]:
    actions = _items(record, "execution_actions")
    if not actions:
        return []
    verdicts = {
        str(item.get("proposal_id") or ""): str(item.get("verdict") or "").upper()
        for item in _items(record, "verdicts")
        if item.get("proposal_kind") == "execution"
    }
    if not verdicts:
        return actions
    return [
        item
        for item in actions
        if verdicts.get(str(item.get("proposal_id") or ""))
        in {"ACCEPT", "NEEDS_APPROVAL"}
    ]


def effective_execution_items(record: dict[str, Any]) -> list[dict[str, Any]]:
    if "effective_execution_commands" in record:
        return _items(record, "effective_execution_commands")
    return [*_items(record, "execution_commands"), *_v6_execution_actions(record)]


def effective_planning_items(record: dict[str, Any]) -> list[dict[str, Any]]:
    return _items(record, "effective_planning_requests")


def suppressed_items(record: dict[str, Any]) -> list[dict[str, Any]]:
    return _items(record, "suppressed_commands")


def plan_has_visible_effect(record: dict[str, Any]) -> bool:
    return bool(
        effective_execution_items(record)
        or effective_planning_items(record)
        or suppressed_items(record)
    )


def _unique(values: Iterable[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = str(value or "").strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def plan_work_refs(record: dict[str, Any]) -> list[str]:
    refs: list[object] = list(record.get("goal_ids") or [])
    for key in (
        "effective_execution_commands",
        "effective_planning_requests",
        "suppressed_commands",
    ):
        for item in _items(record, key):
            refs.extend((
                item.get("goal_id"),
                item.get("task_id"),
                item.get("source_task_id"),
            ))
    for verdict in _items(record, "verdicts"):
        if verdict.get("proposal_kind") == "execution":
            refs.append(verdict.get("resolved_work_ref"))
    return _unique(refs)


def plan_time(record: dict[str, Any]) -> str:
    return str(
        record.get("updated_at")
        or record.get("updatedAt")
        or record.get("created_at")
        or record.get("createdAt")
        or record.get("at")
        or ""
    )


def _work_key(record: dict[str, Any]) -> str:
    refs = plan_work_refs(record)
    return f"work:{'|'.join(sorted(refs))}" if refs else ""


@dataclass(frozen=True)
class PlanProjectionMeta:
    history_count: int
    aggregated_plan_ids: tuple[str, ...]


@dataclass(frozen=True)
class ActionPlanSelection:
    records: tuple[dict[str, Any], ...]
    metadata: dict[str, PlanProjectionMeta]
    source_count: int
    collapsed_count: int
    mutation_only_count: int


def select_action_plans(
    records: list[dict[str, Any]],
    agent_tasks: list[dict[str, Any]],
) -> ActionPlanSelection:
    """Select current plan artifacts without projecting the audit ledger.

    Action plans are appended for many state-only message mutations.  Those
    entries belong on the related Goal history rather than as standalone map
    nodes.  Exact plans referenced by AgentTasks are always retained.  Other
    effect-bearing records are reduced to the latest plan per exact work ref.
    """

    plans = [copy.deepcopy(item) for item in records if action_plan_id(item)]
    linked_ids = {
        str(item.get("source_action_plan_id") or "").strip()
        for item in agent_tasks
        if item.get("source_action_plan_id")
    }
    histories: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for plan in plans:
        key = _work_key(plan)
        if key:
            histories[key].append(plan)

    linked = [plan for plan in plans if action_plan_id(plan) in linked_ids]
    linked_keys = {_work_key(plan) for plan in linked if _work_key(plan)}
    unlinked_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ungrouped: list[dict[str, Any]] = []
    mutation_only_count = 0
    for plan in plans:
        plan_id = action_plan_id(plan)
        if plan_id in linked_ids:
            continue
        if not plan_has_visible_effect(plan):
            mutation_only_count += 1
            continue
        key = _work_key(plan)
        if key:
            if key not in linked_keys:
                unlinked_by_key[key].append(plan)
        else:
            ungrouped.append(plan)

    selected = [*linked, *ungrouped]
    for candidates in unlinked_by_key.values():
        selected.append(max(
            candidates,
            key=lambda item: (plan_time(item), action_plan_id(item)),
        ))
    selected.sort(key=lambda item: (plan_time(item), action_plan_id(item)))

    selected_ids = {action_plan_id(item) for item in selected}
    metadata: dict[str, PlanProjectionMeta] = {}
    for plan in selected:
        plan_id = action_plan_id(plan)
        key = _work_key(plan)
        history = histories.get(key, [plan]) if key else [plan]
        metadata[plan_id] = PlanProjectionMeta(
            history_count=len(history),
            aggregated_plan_ids=tuple(
                action_plan_id(item)
                for item in history
                if action_plan_id(item) not in selected_ids
            ),
        )
    return ActionPlanSelection(
        records=tuple(selected),
        metadata=metadata,
        source_count=len(plans),
        collapsed_count=max(0, len(plans) - len(selected)),
        mutation_only_count=mutation_only_count,
    )


def goal_change_history(
    records: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Return only mutations that can be assigned to one exact Goal ID."""

    history: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for plan in records:
        plan_id = action_plan_id(plan)
        exact_plan_goals = _unique(plan.get("goal_ids") or [])
        for mutation in _items(plan, "goal_mutations"):
            mutation_goal = str(mutation.get("goal_id") or "").strip()
            goal_id = (
                mutation_goal
                or (exact_plan_goals[0] if len(exact_plan_goals) == 1 else "")
            )
            if not goal_id:
                continue
            history[goal_id].append({
                "actionPlanId": plan_id,
                "messageId": plan.get("message_id"),
                "at": plan_time(plan),
                "changeType": mutation.get("change_type"),
                "changedText": mutation.get("changed_text"),
                "changedFields": list(mutation.get("changed_fields") or []),
                "requiresReplan": bool(mutation.get("requires_replan")),
                "previousStatus": mutation.get("previous_status"),
                "newStatus": mutation.get("new_status"),
                "previousRevision": mutation.get("previous_revision"),
                "newRevision": mutation.get("new_revision"),
            })
    for changes in history.values():
        changes.sort(key=lambda item: (
            str(item.get("at") or ""),
            str(item.get("actionPlanId") or ""),
        ))
    return dict(history)


__all__ = [
    "ActionPlanSelection",
    "PlanProjectionMeta",
    "action_plan_id",
    "effective_execution_items",
    "effective_planning_items",
    "goal_change_history",
    "plan_has_visible_effect",
    "plan_time",
    "plan_work_refs",
    "select_action_plans",
    "suppressed_items",
]
