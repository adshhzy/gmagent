from __future__ import annotations

"""Project accepted Agent effects onto stable runtime work references."""

from typing import Any

from ..domain_contracts.work_lineage import canonical_work_ref
from .state_store import RuntimeStateStore


def agent_task_work_refs(
    store: RuntimeStateStore,
    agent_tasks: list[dict[str, Any]],
) -> list[str]:
    work_items = [
        *({"type": "task", **item} for item in store.tasks.values()),
        *({"type": "candidate", **item} for item in store.candidates),
    ]
    refs: list[str] = []
    for item in agent_tasks:
        for work_type, key in (
            ("task", "source_task_id"),
            ("candidate", "source_candidate_id"),
        ):
            if item.get(key):
                refs.append(canonical_work_ref(
                    work_items, link_type=work_type, link_id=str(item[key]),
                ))
    return list(dict.fromkeys(refs))


__all__ = ["agent_task_work_refs"]
