from __future__ import annotations

"""Conservative output guardrails for the sparse intent wire contracts."""

import os
from typing import Any


def semantic_output_budget(payload: dict[str, Any]) -> int:
    configured = _configured("GM_AGENT_SEMANTIC_MAX_OUTPUT_TOKENS")
    if configured is not None:
        return configured
    count = max(1, len(payload.get("messages") or []))
    # Sparse single-message responses normally remain below 1k tokens.  Keep
    # enough headroom for multi-delta user-defined graphs without permitting a
    # malformed response to narrate indefinitely.
    return min(12_000, 2_048 + 1_152 * count)


def action_output_budget(payload: dict[str, Any]) -> int:
    configured = _configured("GM_AGENT_ACTION_MAX_OUTPUT_TOKENS")
    if configured is not None:
        return configured
    delta_count = len(
        (payload.get("semantic_observation") or {}).get("task_deltas") or []
    )
    return min(3_200, 1_024 + 512 * max(1, delta_count))


def _configured(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return max(256, min(int(raw), 32_000))
    except ValueError:
        return None


__all__ = ["action_output_budget", "semantic_output_budget"]
