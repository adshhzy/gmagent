from __future__ import annotations

"""Exact identity equivalence over a compact trusted group directory."""

from typing import Any


def same_directory_identity(
    left: Any, right: Any, directory: list[dict[str, Any]],
    *, actor_type: str | None = None,
) -> bool:
    expected = str(actor_type or "").casefold()
    left_ref = str(left or "").strip().casefold()
    right_ref = str(right or "").strip().casefold()
    if not left_ref or not right_ref:
        return False
    return any(
        (not expected or str(item.get("actor_type") or "").casefold() == expected)
        and {left_ref, right_ref}.issubset({
            str(item.get("id") or "").strip().casefold(),
            str(item.get("name") or "").strip().casefold(),
        })
        for item in directory
    )


__all__ = ["same_directory_identity"]
