from __future__ import annotations

"""Stable references for one logical work item across runtime projections."""

from collections.abc import Iterable
from typing import Any


def inherit_work_lineage(
    target: dict[str, Any],
    source: dict[str, Any] | None,
) -> None:
    """Keep Candidate -> Task promotion on the same canonical lineage."""

    if not source:
        return
    identity = source.get("canonical_work_id") or source.get("work_intent_id")
    if not identity:
        return
    target["canonical_work_id"] = str(identity)
    target["work_intent_id"] = str(source.get("work_intent_id") or identity)


def canonical_work_ref(
    work_items: Iterable[dict[str, Any]],
    *,
    link_type: str,
    link_id: str | None,
    intent_key: str | None = None,
) -> str:
    """Resolve only an exact runtime ID; never match natural-language text."""

    if link_type in {"candidate", "task", "goal"} and link_id:
        for item in work_items:
            if (
                str(item.get("type") or "") == link_type
                and str(item.get("id") or "") == str(link_id)
            ):
                identity = (
                    item.get("canonical_work_id")
                    or item.get("work_intent_id")
                )
                if identity:
                    return f"work:{identity}"
        return f"{link_type}:{link_id}"
    return f"intent:{intent_key or ''}"


__all__ = ["canonical_work_ref", "inherit_work_lineage"]
