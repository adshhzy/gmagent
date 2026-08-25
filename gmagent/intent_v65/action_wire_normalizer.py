from __future__ import annotations

"""Lossless wire-shape normalization before strict Action validation."""

from typing import Any


def normalize_action_wire_shape(data: Any) -> Any:
    """Unwrap one unambiguous provider container without changing its object."""

    if not isinstance(data, dict):
        return data
    interaction = data.get("interaction")
    if (
        isinstance(interaction, list)
        and len(interaction) == 1
        and isinstance(interaction[0], dict)
    ):
        return {**data, "interaction": interaction[0]}
    return data


__all__ = ["normalize_action_wire_shape"]
