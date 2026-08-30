from __future__ import annotations

"""Closed semantic audit fields for collaboration timing and duplication."""

from typing import Any


def participation_window_fields() -> dict[str, Any]:
    return {
        "participation_window": {
            "type": "string",
            "enum": [
                "not_yet", "now", "already_satisfied", "expired",
                "not_applicable",
            ],
            "description": (
                "Whether GM should participate now, wait for humans, or the "
                "same outward collaboration effect is already recorded as "
                "satisfied/expired. Internal task state never satisfies it."
            ),
        },
        "action_novelty": {
            "type": "string",
            "enum": ["new", "duplicate", "not_applicable"],
            "description": (
                "new only when the proposed outward effect adds collaboration "
                "value; duplicate means an equivalent recent effect exists."
            ),
        },
    }


__all__ = ["participation_window_fields"]
