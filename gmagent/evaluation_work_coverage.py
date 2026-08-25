from __future__ import annotations

"""Structured source-work coverage text for golden opportunity scoring."""

import json
from typing import Any


def decision_work_coverage_text(
    decision: dict[str, Any] | None,
    snapshot: dict[str, Any],
) -> str:
    refs = {
        str(item).removeprefix("work:")
        for item in (decision or {}).get("source_work_refs") or []
    }
    if not refs:
        return ""
    work_items = [
        *(snapshot.get("tasks") or []),
        *(snapshot.get("candidates") or []),
    ]
    fields = {
        "title": "任务",
        "deliverable": "交付物",
        "deadline": "截止",
        "constraints": "约束要求",
        "dependencies": "依赖",
        "risks": "风险",
        "acceptance_criteria": "验收",
    }
    related = [
        {
            label: item.get(key)
            for key, label in fields.items()
            if item.get(key) not in (None, "", [], {})
        }
        for item in work_items
        if refs.intersection({
            str(item.get("id") or ""),
            str(item.get("work_intent_id") or ""),
            str(item.get("canonical_work_id") or ""),
        })
    ]
    return json.dumps(related, ensure_ascii=False, sort_keys=True)


__all__ = ["decision_work_coverage_text"]
