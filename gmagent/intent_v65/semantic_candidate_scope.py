from __future__ import annotations

"""Limit provider work identity choices to current recall candidates."""

from typing import Any

from .semantic_identity_schema import runtime_work_ids


def provider_work_ids(payload: dict[str, Any]) -> dict[str, list[str]]:
    """Return runtime-valid identities recalled for a current message."""

    available = runtime_work_ids(payload)
    selected: dict[str, list[str]] = {
        "goal": [], "candidate": [], "task": [],
    }
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        for reference in message.get("candidate_work_refs") or []:
            work_type, separator, work_id = str(reference).partition(":")
            if (
                separator
                and work_type in selected
                and work_id in available[work_type]
                and work_id not in selected[work_type]
            ):
                selected[work_type].append(work_id)
    # Compatibility payloads without per-message recall metadata retain the
    # former exact-ID scope; production payloads always carry candidate refs.
    return selected if any(selected.values()) else available


__all__ = ["provider_work_ids"]
