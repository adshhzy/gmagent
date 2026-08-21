from __future__ import annotations

"""Rollback compatibility facade for isolated V4/V5 goal orchestration.

V6 action selection is represented by typed proposals and an ActionPlan; no
goal-action heuristic from this legacy module is in the V6 hot path.
"""

from typing import Any

from .legacy.intent_v5 import goal_orchestration as _legacy


def __getattr__(name: str) -> Any:
    try:
        return getattr(_legacy, name)
    except AttributeError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc


__all__: list[str] = []
