from __future__ import annotations

"""Closed task-family to capability requirements.

The language model classifies a work item into a closed ``task_kind``.  Agent
selection is a separate directory policy: it must never be inferred by copying
an Agent name from prose or by treating the model's recommendation as a user
fact.  This module is intentionally pure and contains only exact catalog IDs.

Mappings are deliberately conservative.  A task family is listed only when
the capability has one stable meaning across the current Agent directory and
golden scenarios.  Unmapped families continue through explicit requirements
or the planner instead of receiving a guessed executor.
"""

from typing import Any


TASK_KIND_CAPABILITY_PROFILE_VERSION = "2026-08-18.1"

_TASK_KIND_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "calendar_change": ("schedule_management",),
    "research": ("research",),
}


def capability_requirements_for_task_kind(task_kind: Any) -> tuple[str, ...]:
    """Return immutable exact capability IDs for one declared task family."""

    return _TASK_KIND_CAPABILITIES.get(
        str(task_kind or "general").strip(),
        (),
    )


__all__ = [
    "TASK_KIND_CAPABILITY_PROFILE_VERSION",
    "capability_requirements_for_task_kind",
]
