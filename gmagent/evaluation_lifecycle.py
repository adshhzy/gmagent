from __future__ import annotations

"""Deterministic scorer for the post-dispatch lifecycle golden contract.

This module evaluates durable state only.  It neither interprets chat text nor
shares decision rules with the production reducer, keeping benchmark authority
separate from runtime behavior.
"""

from typing import Any


def score_post_dispatch_lifecycle(
    case: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    expectation = case.get("lifecycle_expectation") or {}
    if not expectation:
        return {"applicable": False, "ratio": 1.0, "checks": []}

    initial = case.get("initial_runtime_state") or {}
    actual_tasks = list(snapshot.get("tasks") or [])
    actual_agent_tasks = list(
        snapshot.get("agent_tasks") or snapshot.get("agentTasks") or []
    )
    initial_tasks = _records(initial.get("tasks") or [])
    initial_agent_tasks = _records(
        initial.get("agent_tasks") or initial.get("agentTasks") or []
    )
    checks: list[dict[str, Any]] = []

    _append_delta_check(
        checks,
        "task_count_delta",
        expectation.get("task_count_delta"),
        len(actual_tasks) - len(initial_tasks),
    )
    _append_delta_check(
        checks,
        "agent_task_count_delta",
        expectation.get("agent_task_count_delta"),
        len(actual_agent_tasks) - len(initial_agent_tasks),
    )

    initial_task_by_id = {
        str(item.get("id")): item for item in initial_tasks if item.get("id")
    }
    initial_agent_by_id = {
        str(item.get("id")): item
        for item in initial_agent_tasks
        if item.get("id")
    }
    for index, expected in enumerate(expectation.get("tasks") or [], start=1):
        matches = _matching_records(
            actual_tasks,
            expected,
            initial_ids=set(initial_task_by_id),
        )
        _score_record(
            checks,
            f"task[{index}]",
            expected,
            matches,
            initial_by_id=initial_task_by_id,
        )
    for index, expected in enumerate(
        expectation.get("agent_tasks") or [],
        start=1,
    ):
        matches = _matching_records(
            actual_agent_tasks,
            expected,
            initial_ids=set(initial_agent_by_id),
        )
        _score_record(
            checks,
            f"agent_task[{index}]",
            expected,
            matches,
            initial_by_id=initial_agent_by_id,
        )

    if expectation.get("max_active_agent_tasks_per_source") is not None:
        maximum = int(expectation["max_active_agent_tasks_per_source"])
        terminal = {
            "completed",
            "failed",
            "cancelled",
            "canceled",
            "rejected",
            "superseded",
            "withdrawn",
            "suspended",
        }
        active_counts: dict[str, int] = {}
        for item in actual_agent_tasks:
            if str(item.get("status") or "") in terminal:
                continue
            source = str(
                item.get("source_task_id")
                or item.get("sourceTaskId")
                or ""
            )
            active_counts[source] = active_counts.get(source, 0) + 1
        actual_max = max(active_counts.values(), default=0)
        checks.append({
            "name": "max_active_agent_tasks_per_source",
            "passed": actual_max <= maximum,
            "expected": maximum,
            "actual": actual_max,
        })

    passed = sum(bool(item.get("passed")) for item in checks)
    ratio = passed / len(checks) if checks else 1.0
    return {
        "applicable": True,
        "ratio": ratio,
        "passed_checks": passed,
        "total_checks": len(checks),
        "checks": checks,
    }


def _records(value: Any) -> list[dict[str, Any]]:
    raw = value.values() if isinstance(value, dict) else value
    return [item for item in raw if isinstance(item, dict)]


def _append_delta_check(
    checks: list[dict[str, Any]],
    name: str,
    expected: Any,
    actual: int,
) -> None:
    if expected is None:
        return
    checks.append({
        "name": name,
        "passed": int(expected) == actual,
        "expected": int(expected),
        "actual": actual,
    })


def _matching_records(
    records: list[dict[str, Any]],
    expected: dict[str, Any],
    *,
    initial_ids: set[str],
) -> list[dict[str, Any]]:
    selectors = {
        key: expected.get(key)
        for key in ("id", "source_task_id", "target_agent", "title")
        if expected.get(key) is not None
    }
    matches = [
        item
        for item in records
        if all(
            str(
                item.get(key)
                or (
                    item.get("sourceTaskId")
                    if key == "source_task_id"
                    else ""
                )
            ) == str(value)
            for key, value in selectors.items()
        )
    ]
    if expected.get("created_after_seed") is True:
        matches = [
            item for item in matches if str(item.get("id") or "") not in initial_ids
        ]
    if expected.get("created_after_seed") is False:
        matches = [
            item for item in matches if str(item.get("id") or "") in initial_ids
        ]
    return matches


def _score_record(
    checks: list[dict[str, Any]],
    name: str,
    expected: dict[str, Any],
    matches: list[dict[str, Any]],
    *,
    initial_by_id: dict[str, dict[str, Any]],
) -> None:
    expected_count = int(expected.get("count", 1))
    checks.append({
        "name": f"{name}.count",
        "passed": len(matches) == expected_count,
        "expected": expected_count,
        "actual": len(matches),
    })
    if not matches:
        return

    for field in ("status", "execution_status"):
        allowed = expected.get(f"{field}_in")
        if allowed is None and expected.get(field) is not None:
            allowed = [expected[field]]
        if allowed is None:
            continue
        allowed_values = {str(item) for item in allowed}
        actual_values = [str(item.get(field) or "") for item in matches]
        checks.append({
            "name": f"{name}.{field}",
            "passed": all(value in allowed_values for value in actual_values),
            "expected": sorted(allowed_values),
            "actual": actual_values,
        })

    if expected.get("revision_delta") is not None:
        expected_delta = int(expected["revision_delta"])
        deltas: list[int | None] = []
        for item in matches:
            initial_record = initial_by_id.get(str(item.get("id") or ""))
            if initial_record is None:
                deltas.append(None)
                continue
            deltas.append(
                int(item.get("revision") or 0)
                - int(initial_record.get("revision") or 0)
            )
        checks.append({
            "name": f"{name}.revision_delta",
            "passed": bool(deltas) and all(
                delta == expected_delta for delta in deltas
            ),
            "expected": expected_delta,
            "actual": deltas,
        })

    for field, required_values in (expected.get("fields_contain") or {}).items():
        wanted = (
            required_values
            if isinstance(required_values, list)
            else [required_values]
        )
        actual_values = [item.get(field) for item in matches]
        passed = all(
            all(
                required in (actual if isinstance(actual, list) else [actual])
                for required in wanted
            )
            for actual in actual_values
        )
        checks.append({
            "name": f"{name}.fields_contain.{field}",
            "passed": passed,
            "expected": wanted,
            "actual": actual_values,
        })


__all__ = ["score_post_dispatch_lifecycle"]
