from __future__ import annotations

"""Cache-friendly, lossless provider view of the V6.9 action payload.

The full payload remains authoritative for schema scoping and validation. This
view only removes technical mirrors already present in the same request and
orders group-stable context before per-message context for prefix caching.
"""

from copy import deepcopy
from typing import Any


def compact_action_provider_payload(payload: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    # Keep global then group-stable context first. DeepSeek caches exact prompt
    # prefixes, so putting current_message first prevents reuse within a group.
    _copy(result, payload, "policy_context")
    _copy(result, payload, "group_directory")
    _copy(result, payload, "trusted_action_facts")
    _copy(result, payload, "work_items")
    result["collaboration_context"] = _compact_collaboration_context(
        payload.get("collaboration_context") or {}
    )
    result["semantic_observation"] = _compact_observation(
        payload.get("semantic_observation") or {}
    )
    for key in (
        "open_participation_obligations", "recent_interventions",
        "recent_messages",
    ):
        _copy(result, payload, key)
    result["current_message"] = _compact_message(
        payload.get("current_message") or {}
    )
    for key in ("structured_retry_feedback", "action_repair_context"):
        _copy(result, payload, key)
    return result


def _compact_observation(value: dict[str, Any]) -> dict[str, Any]:
    return {
        "message_id": value.get("message_id"),
        "execution_followup": value.get("execution_followup"),
        "reference_resolution": value.get("reference_resolution"),
        "human_followup_state": value.get("human_followup_state"),
        "message_acts": [
            _select(item, (
                "act_type", "semantic_kind", "requested_service", "durability",
            ))
            for item in value.get("message_acts") or []
        ],
        "task_deltas": [
            _compact_delta(index, item)
            for index, item in enumerate(value.get("task_deltas") or [])
        ],
        "context_links": [
            _select(item, (
                "link_type", "link_id", "task_title", "relation", "confidence",
            ))
            for item in value.get("context_links") or []
        ],
    }


def _compact_delta(index: int, item: dict[str, Any]) -> dict[str, Any]:
    result = _select(item, (
        "event_type", "link_type", "link_id", "parent_link_type",
        "parent_link_id", "task_kind", "required_capabilities",
        "formation_signal", "execution_commitment", "commitment_evidence",
        "delivery_coverage", "user_execution_plan", "intent_key",
    ))
    result["delta_index"] = index
    result["field_ops"] = [
        _select(operation, (
            "field", "operation", "value", "target_fact_ids",
        ))
        for operation in item.get("field_ops") or []
    ]
    return result


def _compact_collaboration_context(value: dict[str, Any]) -> dict[str, Any]:
    return {
        key: deepcopy(value.get(key))
        for key in (
            "semantic_coordination_signals", "coverage_facts",
            "execution_coverage_by_delta",
            "current_exclusive_changes",
        )
        if value.get(key) not in (None, [], {})
    }


def _compact_message(value: dict[str, Any]) -> dict[str, Any]:
    return _select(value, (
        "id", "author", "authorId", "author_id", "authorType", "author_type",
        "text", "mentions", "replyToMessageId", "reply_to_message_id",
    ))


def _copy(target: dict[str, Any], source: dict[str, Any], key: str) -> None:
    if key in source:
        target[key] = deepcopy(source[key])


def _select(value: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {
        key: deepcopy(value.get(key))
        for key in keys
        if value.get(key) not in (None, "", [], {})
    }


__all__ = ["compact_action_provider_payload"]
