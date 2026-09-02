from __future__ import annotations

"""Native state and cache-ordered provider context for V7.3."""

from copy import deepcopy
from typing import Any

from .context import resolve_native_contract_state


def attach_native_contract_state(
    payload: dict[str, Any],
    *,
    native_states: dict[str, dict[str, Any]],
    native_aliases: dict[str, str],
) -> dict[str, Any]:
    """Attach only recalled native states; legacy facts never become input."""

    result = deepcopy(payload)
    refs = _recalled_work_refs(payload)
    contracts = []
    for work_ref in refs:
        state = resolve_native_contract_state(
            work_ref, native_states, native_aliases,
        )
        if state is None:
            continue
        contracts.append({
            "work_ref": work_ref,
            "resolved_work_ref": state.work_ref,
            "revision": state.revision,
            "facts": [
                {"fact_id": item.id, **item.fact.model_dump(mode="json")}
                for item in state.active_facts()
            ],
        })
    result["current_native_contracts"] = contracts
    return result


def unified_provider_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Expose a stable prefix and no legacy task-fact collections."""

    result: dict[str, Any] = {}
    _put(result, "policy_context", payload.get("policy_context"))
    _put(result, "external_facts", payload.get("external_facts"))
    _put(result, "group_directory", payload.get("group_directory"))
    _put(
        result, "current_native_contracts",
        payload.get("current_native_contracts"),
    )
    _put(result, "work_index", [
        _work_identity(item)
        for item in [
            *(payload.get("work_items") or []),
            *(payload.get("active_work_index") or []),
        ]
        if isinstance(item, dict)
    ])
    _put(
        result, "session_agent_executions",
        payload.get("session_agent_executions"),
    )
    _put(result, "recent_messages", payload.get("recent_messages"))
    _put(result, "formation_history", payload.get("formation_history"))
    result["messages"] = [
        _message_view(item, index)
        for index, item in enumerate(payload.get("messages") or [])
        if isinstance(item, dict)
    ]
    _put(
        result, "structured_retry_feedback",
        payload.get("structured_retry_feedback"),
    )
    return result


def visible_evidence_ids(payload: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for collection in ("recent_messages", "formation_history"):
        for item in payload.get(collection) or []:
            if isinstance(item, dict) and item.get("id"):
                ids.add(str(item["id"]))
    for item in payload.get("messages") or []:
        if not isinstance(item, dict):
            continue
        if item.get("message_id"):
            ids.add(str(item["message_id"]))
        current = item.get("current_message") or {}
        if isinstance(current, dict) and current.get("id"):
            ids.add(str(current["id"]))
    # Recalled native facts are trusted semantic context. Their evidence ids
    # remain valid lineage even when the original chat text has left the
    # short recent-message window.
    for contract in payload.get("current_native_contracts") or []:
        if not isinstance(contract, dict):
            continue
        for fact in contract.get("facts") or []:
            if not isinstance(fact, dict):
                continue
            ids.update(
                str(value) for value in fact.get("evidence_message_ids") or []
                if str(value)
            )
    return ids


def native_fact_index(
    payload: dict[str, Any],
) -> tuple[set[str], dict[str, str]]:
    kinds: dict[str, str] = {}
    for contract in payload.get("current_native_contracts") or []:
        for item in contract.get("facts") or []:
            if isinstance(item, dict) and item.get("fact_id"):
                kinds[str(item["fact_id"])] = str(item.get("kind") or "")
    return set(kinds), kinds


def directory_refs(payload: dict[str, Any]) -> set[str]:
    return {
        str(value).strip()
        for item in payload.get("group_directory") or []
        if isinstance(item, dict)
        for value in (
            item.get("id"), item.get("name"), item.get("display_name"),
        )
        if str(value or "").strip()
    }


def _recalled_work_refs(payload: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        refs.extend(str(value) for value in message.get("candidate_work_refs") or [])
    refs.extend(
        f"{item.get('type')}:{item.get('id')}"
        for item in payload.get("work_items") or []
        if isinstance(item, dict) and item.get("type") in {"candidate", "task"}
        and item.get("id")
    )
    return list(dict.fromkeys(refs))


def _work_identity(item: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "type", "id", "work_intent_id", "phase", "status", "revision",
        "title", "task_kind", "user_execution_plan",
    )
    return {
        key: deepcopy(item[key])
        for key in keys if item.get(key) not in (None, "", [], {})
    }


def _message_view(item: dict[str, Any], index: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "message_index": index,
        "current_message": _compact(item.get("current_message") or {}),
    }
    if item.get("sequence") is not None:
        result["sequence"] = item["sequence"]
    candidates = []
    matched = {str(value) for value in item.get("matched_work_refs") or []}
    reasons = {
        str(value.get("work_ref") or ""): list(value.get("reasons") or [])
        for value in item.get("candidate_work_matches") or []
        if isinstance(value, dict) and value.get("work_ref")
    }
    for ref in item.get("candidate_work_refs") or []:
        value: dict[str, Any] = {"ref": str(ref)}
        if str(ref) in matched:
            value["matched"] = True
        if reasons.get(str(ref)):
            value["match_reasons"] = reasons[str(ref)]
        candidates.append(value)
    if candidates:
        result["work_candidates"] = candidates
    return result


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


__all__ = [
    "attach_native_contract_state", "directory_refs", "native_fact_index",
    "unified_provider_payload", "visible_evidence_ids",
]
