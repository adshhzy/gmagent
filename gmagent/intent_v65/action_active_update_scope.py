from __future__ import annotations

"""Finite lifecycle fact used to expose stop_execution safely."""

from typing import Any


def has_explicit_execution_stop(observation: Any) -> bool:
    return any(delta.event_type == "cancel" for delta in observation.task_deltas)


__all__ = ["has_explicit_execution_stop"]
