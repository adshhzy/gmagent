from __future__ import annotations

"""Rollback compatibility facade for the isolated V4/V5 state merger.

The V6 mainline never imports this module.  New state changes are projected
only by :mod:`gmagent.runtime.lifecycle_projector` from an immutable ActionPlan.
"""

from typing import Any

from .legacy.intent_v5 import state_merger as _legacy


TaskStateStore = _legacy.TaskStateStore
REFRESHABLE_AGENT_TASK_STATUSES = _legacy.REFRESHABLE_AGENT_TASK_STATUSES


def __getattr__(name: str) -> Any:
    try:
        return getattr(_legacy, name)
    except AttributeError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc


__all__ = ["TaskStateStore", "REFRESHABLE_AGENT_TASK_STATUSES"]
