from __future__ import annotations

"""Bounded provider wire-shape normalization before strict validation."""

import json
from typing import Any
from ..protocol_compat import protocol_compat_enabled


def normalize_action_wire_shape(
    data: Any,
    *,
    task_delta_count: int | None = None,
) -> Any:
    """Repair JSON wrappers and schema-derived empty readiness only."""

    if not isinstance(data, dict):
        return data
    normalized = dict(data)
    for key in ("participation", "interaction"):
        if key in normalized:
            normalized[key] = _parse_json_container(normalized[key])
    interaction = normalized.get("interaction")
    if (
        isinstance(interaction, list)
        and len(interaction) == 1
        and isinstance(interaction[0], dict)
    ):
        normalized["interaction"] = interaction[0]
    if task_delta_count == 0 and not protocol_compat_enabled():
        # Readiness has no referent when Observer emitted no TaskDelta.  The
        # scoped schema fixes this array to empty, so discarding provider noise
        # cannot select or alter an outward action.
        normalized["work_readiness"] = []
    return normalized


def _parse_json_container(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
    return parsed if isinstance(parsed, (dict, list)) else value


__all__ = ["normalize_action_wire_shape"]
