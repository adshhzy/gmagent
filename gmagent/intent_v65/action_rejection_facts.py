from __future__ import annotations

"""Finite rejection facts shared by Action revision validators."""

from typing import Any


def has_rejection_code(payload: dict[str, Any], code: str) -> bool:
    return any(
        item.get("code") == code
        for verdict in payload.get("rejected_verdicts") or []
        if isinstance(verdict, dict)
        for item in verdict.get("violations") or []
        if isinstance(item, dict)
    )


__all__ = ["has_rejection_code"]
