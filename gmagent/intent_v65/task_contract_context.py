from __future__ import annotations

"""Stable V6.12 context for evidence-driven task-contract compilation."""

from dataclasses import dataclass
from typing import Any

from ..domain_contracts import SemanticObservation
from .task_contract_evidence import compact_contract_work, select_contract_evidence


@dataclass(frozen=True)
class TaskContractContext:
    payload: dict[str, Any]
    evidence_ids: tuple[str, ...]
    human_refs: tuple[str, ...]
    execution_refs: tuple[str, ...]
    fact_ids: tuple[str, ...]


def build_task_contract_payload(
    *,
    message: Any,
    observation: SemanticObservation,
    delta_indexes: list[int],
    message_history: list[dict[str, Any]] | None = None,
    recent_messages: list[dict[str, Any]] | None = None,
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    boundaries: dict[int, str],
) -> TaskContractContext:
    """Build one compact payload from canonical work and its full evidence."""

    target_ids = {
        str(observation.task_deltas[index].link_id or "")
        for index in delta_indexes
        if observation.task_deltas[index].link_id
    }
    selected_work = [
        item for item in work_items
        if str(item.get("id") or "") in target_ids
    ]
    messages, evidence_ids = select_contract_evidence(
        message=message,
        observation=observation,
        delta_indexes=delta_indexes,
        message_history=(message_history or recent_messages or []),
        selected_work=selected_work,
        context_tail=(
            48 if any(
                boundaries[index] in {"final_handoff", "confirm"}
                for index in delta_indexes
            ) else 12
        ),
    )
    human_directory = [
        _compact_member(item)
        for item in group_members
        if _actor_type(item) != "agent"
    ]
    actor_directory = [_compact_member(item) for item in group_members]
    human_refs = _directory_refs(human_directory)
    execution_refs = _directory_refs(actor_directory)
    fact_ids = list(dict.fromkeys(
        str(fact.get("id") or "")
        for item in selected_work
        for fact in item.get("field_items") or []
        if isinstance(fact, dict) and fact.get("id")
    ))
    payload = {
        "target_deltas": [
            {
                "delta_index": index,
                "identity": {
                    "link_type": observation.task_deltas[index].link_type,
                    "link_id": observation.task_deltas[index].link_id,
                    "intent_key": observation.task_deltas[index].intent_key,
                },
                "task_kind": observation.task_deltas[index].task_kind,
                "contract_boundary": boundaries[index],
                "observed_fact_ops": [
                    item.model_dump(mode="json")
                    for item in observation.task_deltas[index].field_ops
                ],
                "lineage_evidence_message_ids": list(
                    observation.task_deltas[index].evidence_message_ids
                ),
            }
            for index in delta_indexes
        ],
        "current_contracts": [
            compact_contract_work(item) for item in selected_work
        ],
        "evidence_messages": messages,
        "human_directory": human_directory,
        "execution_directory": actor_directory,
    }
    return TaskContractContext(
        payload=payload,
        evidence_ids=tuple(evidence_ids),
        human_refs=tuple(human_refs),
        execution_refs=tuple(execution_refs),
        fact_ids=tuple(fact_ids),
    )


def _directory_refs(values: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(
        str(value).strip()
        for item in values
        for value in (item.get("id"), item.get("name"), item.get("display_name"))
        if str(value or "").strip()
    ))


def _compact_member(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "display_name": str(
            item.get("displayName") or item.get("display_name") or ""
        ),
        "actor_type": _actor_type(item),
        "role": str(item.get("role") or ""),
        "capabilities": [
            str(value) for value in item.get("capabilities") or [] if value
        ][:16],
    }


def _actor_type(item: dict[str, Any]) -> str:
    return str(
        item.get("actorType") or item.get("actor_type") or "human"
    ).casefold()


__all__ = ["TaskContractContext", "build_task_contract_payload"]
