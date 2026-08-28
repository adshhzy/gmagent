from __future__ import annotations

"""Select lifecycle envelopes by typed work identity."""

from copy import deepcopy
from typing import Any


def scoped_runtime_facts(
    observation: Any, facts: dict[str, Any],
) -> dict[str, Any]:
    result = deepcopy(facts)
    envelopes = list(result.get("execution_envelopes") or [])
    refs = {
        f"{item.link_type}:{item.link_id}"
        for item in (*observation.task_deltas, *observation.context_links)
        if item.link_type in {"candidate", "task"} and item.link_id
    }
    if refs:
        envelopes = [
            item for item in envelopes
            if refs.intersection(str(ref) for ref in item.get("source_work_refs") or [])
        ]
    else:
        envelopes = envelopes[:2]
    result["execution_envelopes"] = envelopes[:3]
    return result


__all__ = ["scoped_runtime_facts"]
