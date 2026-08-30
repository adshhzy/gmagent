from __future__ import annotations

"""Bounded inputs and wake-up gate for V6.10 contract compilation."""

from copy import deepcopy
from typing import Any

from ..domain_contracts import SemanticObservation


_FORMATION_EVIDENCE = {
    "explicit_agent_handoff", "explicit_start_request",
    "explicit_continue_request", "explicit_no_wait_request",
    "actual_reschedule_request",
}
_COMPILABLE_EVENTS = {
    "create", "update", "assign", "deadline_change", "priority_change",
    "decision", "approval_required",
}


def contract_compilation_indexes(
    observation: SemanticObservation,
    *,
    attempted_work_refs: set[str] | frozenset[str] | None = None,
) -> list[int]:
    attempted = attempted_work_refs or set()
    return [
        index
        for index, delta in enumerate(observation.task_deltas)
        if delta.event_type in _COMPILABLE_EVENTS
        and contract_compilation_work_ref(delta) not in attempted
        and (
            delta.formation_signal == "task_confirmed"
            or bool(_FORMATION_EVIDENCE.intersection(delta.commitment_evidence))
        )
    ]

def contract_compilation_work_ref(delta: Any) -> str:
    """Stable bookkeeping key; it never interprets natural-language text."""
    if delta.link_id:
        return f"{delta.link_type}:{delta.link_id}"
    if delta.intent_key:
        return f"intent:{delta.intent_key}"
    return f"anonymous:{delta.task_kind}"


def build_task_contract_payload(
    *,
    message: Any,
    observation: SemanticObservation,
    delta_indexes: list[int],
    recent_messages: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str], list[str]]:
    target_ids = {
        str(observation.task_deltas[index].link_id or "")
        for index in delta_indexes
        if observation.task_deltas[index].link_id
    }
    selected_work = [
        _compact_work(item)
        for item in work_items
        if str(item.get("id") or "") in target_ids
    ]
    messages = _bounded_messages(recent_messages, current=message)
    evidence_ids = [str(item["id"]) for item in messages]
    human_directory = [
        _compact_member(item)
        for item in group_members
        if _actor_type(item) != "agent"
    ]
    member_refs = list(dict.fromkeys(
        str(value).strip()
        for item in human_directory
        for value in (
            item.get("id"), item.get("name"), item.get("display_name"),
        )
        if str(value or "").strip()
    ))
    return ({
        "message": {
            "id": str(getattr(message, "id", "")),
            "author": str(getattr(message, "author", "")),
            "text": str(getattr(message, "text", "")),
        },
        "target_deltas": [
            {
                "delta_index": index,
                "identity": {
                    "link_type": observation.task_deltas[index].link_type,
                    "link_id": observation.task_deltas[index].link_id,
                    "intent_key": observation.task_deltas[index].intent_key,
                },
                "task_kind": observation.task_deltas[index].task_kind,
                "field_ops": [
                    item.model_dump(mode="json")
                    for item in observation.task_deltas[index].field_ops
                ],
                "evidence_message_ids": list(
                    observation.task_deltas[index].evidence_message_ids
                ),
            }
            for index in delta_indexes
        ],
        "current_work": selected_work,
        "evidence_messages": messages,
        "human_directory": human_directory,
    }, evidence_ids, member_refs)


def _bounded_messages(
    values: list[dict[str, Any]],
    *,
    current: Any,
) -> list[dict[str, str]]:
    ordered: dict[str, dict[str, str]] = {}
    for item in values[-24:]:
        if not isinstance(item, dict):
            continue
        message_id = str(item.get("id") or item.get("message_id") or "")
        if not message_id:
            continue
        ordered[message_id] = {
            "id": message_id,
            "author": str(item.get("author") or ""),
            "text": str(item.get("text") or "")[:1200],
        }
    current_id = str(getattr(current, "id", ""))
    if current_id:
        ordered[current_id] = {
            "id": current_id,
            "author": str(getattr(current, "author", "")),
            "text": str(getattr(current, "text", ""))[:1200],
        }
    return list(ordered.values())[-24:]


def _compact_work(item: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "type", "id", "title", "objective", "deliverable", "owner",
        "accountable_owner", "execution_owner", "participants", "reviewers",
        "approvers", "delivery_recipients", "deadline", "priority", "scope",
        "inputs", "execution_steps", "acceptance_criteria", "constraints",
        "dependencies", "risks", "evidence_message_ids",
    )
    return {
        key: deepcopy(item[key])
        for key in keep
        if item.get(key) not in (None, "", [], {})
    }


def _compact_member(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "display_name": str(
            item.get("displayName") or item.get("display_name") or ""
        ),
        "role": str(item.get("role") or ""),
    }


def _actor_type(item: dict[str, Any]) -> str:
    return str(
        item.get("actorType") or item.get("actor_type") or "human"
    ).casefold()


__all__ = [
    "build_task_contract_payload",
    "contract_compilation_indexes",
    "contract_compilation_work_ref",
]
