from __future__ import annotations

"""Render structured runtime effects as scorer evidence.

The production path intentionally keeps successful dispatch silent.  Golden
evaluation therefore has to inspect the durable Agent-task envelope instead of
requiring a synthetic confirmation message merely to make keywords visible.
"""

from typing import Any, Iterable, Mapping


def agent_task_coverage_text(
    tasks: Iterable[Mapping[str, Any]],
) -> str:
    parts: list[str] = []
    for task in tasks:
        _append(parts, "任务", task.get("title"), task.get("objective"), task.get("deliverable"))
        _append(parts, "截止", task.get("deadline"))
        _append(parts, "要求", task.get("constraints"), task.get("scope"))
        _append(parts, "依赖", task.get("dependencies"))
        _append(parts, "验收", task.get("acceptance_criteria"))
    return " ".join(parts)


def _append(parts: list[str], label: str, *values: Any) -> None:
    rendered = [item for value in values for item in _strings(value)]
    if rendered:
        parts.append(f"{label}: {'; '.join(rendered)}")


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


__all__ = ["agent_task_coverage_text"]
