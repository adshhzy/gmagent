from __future__ import annotations

"""Legacy result projection adapter kept outside the V6 evaluator."""

from copy import deepcopy
from typing import Any, Mapping

from .evaluator import apply_task_readiness_profile


def project_result_readiness_profile(
    projection: Mapping[str, Any],
    intent_result: Any,
) -> dict[str, Any]:
    updated = deepcopy(dict(projection or {}))
    events = list(getattr(intent_result, "task_events", None) or [])
    if len(events) != 1:
        return updated
    event = events[0]
    description = getattr(event, "task_description", None)
    task = {
        **updated,
        "task_kind": str(getattr(event, "task_kind", "general") or "general"),
        "title": str(getattr(description, "title", "") or ""),
        "deadline": str(getattr(description, "deadline", "") or ""),
        "participants": list(getattr(description, "participants", None) or []),
        "scope": list(getattr(description, "scope", None) or []),
        "constraints": list(getattr(description, "constraints", None) or []),
        "acceptance_criteria": list(
            getattr(description, "acceptance_criteria", None) or []
        ),
        "evidence_message_ids": list(
            getattr(event, "evidence_message_ids", None) or []
        ),
    }
    generic = {
        "score": int(updated.get("readiness_score") or 0),
        "missing_fields": list(updated.get("missing_fields") or []),
        "is_runnable": bool(updated.get("suggestion_ready")),
        "summary": str(updated.get("readiness_summary") or ""),
    }
    readiness = apply_task_readiness_profile(task, generic)
    if "readiness_contract" not in readiness:
        return updated
    updated.update({
        "task_kind": task["task_kind"],
        "readiness_score": readiness["score"],
        "spec_readiness_score": readiness["score"],
        "missing_fields": readiness["missing_fields"],
        "suggestion_ready": readiness["is_runnable"],
        "is_runnable": readiness["is_runnable"],
        "readiness_summary": readiness["summary"],
        "readiness_contract": readiness["readiness_contract"],
        "readiness_profile_version": readiness["readiness_profile_version"],
        "completion_contract": readiness.get("completion_contract", []),
        "completion_contract_source": readiness.get("completion_contract_source"),
    })
    return updated


__all__ = ["project_result_readiness_profile"]
