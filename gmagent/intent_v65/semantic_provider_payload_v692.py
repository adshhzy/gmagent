from __future__ import annotations

"""Cache-ordered provider view for the V6.9.2 Semantic Observer.

The full semantic payload remains authoritative for identity scoping,
validation and projection.  This module removes transport-only mirrors and
duplicate work identities before the payload reaches the model; it never
interprets message text or changes a semantic decision.
"""

from typing import Any


def compact_semantic_provider_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a stable-prefix, non-empty provider view."""

    recalled = {
        str(reference)
        for message in payload.get("messages") or []
        if isinstance(message, dict)
        for reference in message.get("candidate_work_refs") or []
    }
    selected = {
        (str(item.get("type") or ""), str(item.get("id") or ""))
        for item in payload.get("work_items") or []
        if isinstance(item, dict)
    }
    active_index = [
        item
        for item in payload.get("active_work_index") or []
        if isinstance(item, dict)
        and f"{item.get('type')}:{item.get('id')}" in recalled
        and (str(item.get("type") or ""), str(item.get("id") or ""))
        not in selected
    ]
    result: dict[str, Any] = {}
    _put(result, "policy_context", payload.get("policy_context"))
    _put(result, "external_facts", payload.get("external_facts"))
    _put(result, "group_directory", payload.get("group_directory"))
    _put(result, "work_items", payload.get("work_items"))
    _put(result, "active_work_index", active_index)
    _put(result, "session_agent_executions", payload.get("session_agent_executions"))
    _put(result, "recent_messages", payload.get("recent_messages"))
    _put(result, "formation_history", payload.get("formation_history"))
    _put(result, "identity_repair_context", payload.get("identity_repair_context"))
    result["messages"] = [
        _message_view(item, index)
        for index, item in enumerate(payload.get("messages") or [])
        if isinstance(item, dict)
    ]
    # Retry feedback is deliberately last: the normal cache prefix is byte
    # stable, while a retry receives only its bounded contract diagnostics.
    _put(result, "structured_retry_feedback", payload.get("structured_retry_feedback"))
    return result


def _message_view(item: dict[str, Any], index: int) -> dict[str, Any]:
    current = _compact(item.get("current_message") or {})
    refs = [str(value) for value in item.get("candidate_work_refs") or []]
    matched = {str(value) for value in item.get("matched_work_refs") or []}
    reasons = {
        str(value.get("work_ref") or ""): list(value.get("reasons") or [])
        for value in item.get("candidate_work_matches") or []
        if isinstance(value, dict) and value.get("work_ref")
    }
    work_candidates = []
    for ref in refs:
        candidate: dict[str, Any] = {"ref": ref}
        if ref in matched:
            candidate["matched"] = True
        if reasons.get(ref):
            candidate["match_reasons"] = reasons[ref]
        work_candidates.append(candidate)
    value: dict[str, Any] = {
        "message_index": index,
        "current_message": current,
    }
    if item.get("sequence") is not None:
        value["sequence"] = item["sequence"]
    if work_candidates:
        value["work_candidates"] = work_candidates
    return value


def _put(target: dict[str, Any], key: str, value: Any) -> None:
    compact = _compact(value)
    if compact not in (None, "", [], {}):
        target[key] = compact


def _compact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: compact
            for key, item in value.items()
            if (compact := _compact(item)) not in (None, "", [], {})
        }
    if isinstance(value, list):
        return [
            compact for item in value
            if (compact := _compact(item)) not in (None, "", [], {})
        ]
    return value


__all__ = ["compact_semantic_provider_payload"]
