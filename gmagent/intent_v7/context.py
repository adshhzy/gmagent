from __future__ import annotations

"""Build V7 prompts exclusively from raw evidence and native contract state."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..domain_contracts import SemanticObservation
from .boundary import native_contract_work_ref
from .evidence import select_native_contract_evidence
from .reducer import NativeTaskContractState


@dataclass(frozen=True)
class NativeContractContextV7:
    payload: dict[str, Any]
    evidence_ids: tuple[str, ...]
    fact_ids: tuple[str, ...]
    fact_kinds: dict[str, str]
    member_refs: tuple[str, ...]
    current_states: dict[int, NativeTaskContractState | None]
    source_work_refs: dict[int, str]


def build_native_contract_context_v7(
    *,
    message: Any,
    observation: SemanticObservation,
    delta_indexes: list[int],
    boundaries: dict[int, str],
    message_history: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    native_states: dict[str, dict[str, Any]],
    native_aliases: dict[str, str],
) -> NativeContractContextV7:
    source_work_refs = {
        index: native_contract_work_ref(observation.task_deltas[index])
        for index in delta_indexes
    }
    current_states = {
        index: resolve_native_contract_state(
            source_work_refs[index], native_states, native_aliases,
        )
        for index in delta_indexes
    }
    target_ids = {
        str(observation.task_deltas[index].link_id or "")
        for index in delta_indexes
        if observation.task_deltas[index].link_id
    }
    selected_work = [
        item for item in work_items
        if str(item.get("id") or "") in target_ids
    ]
    messages, evidence_ids = select_native_contract_evidence(
        message=message,
        observation=observation,
        delta_indexes=delta_indexes,
        message_history=message_history,
        selected_work=selected_work,
        context_tail=(
            48 if any(
                boundaries[index] in {"confirm", "final_handoff"}
                for index in delta_indexes
            ) else 16
        ),
    )
    directory = [_compact_member(item) for item in group_members]
    member_refs = tuple(dict.fromkeys(
        str(value).strip()
        for item in directory
        for value in (item.get("id"), item.get("name"), item.get("display_name"))
        if str(value or "").strip()
    ))
    fact_ids = tuple(dict.fromkeys(
        item.id
        for state in current_states.values()
        if state is not None
        for item in state.active_facts()
    ))
    fact_kinds = {
        item.id: item.fact.kind
        for state in current_states.values()
        if state is not None
        for item in state.active_facts()
    }
    payload = {
        "target_deltas": [
            {
                "delta_index": index,
                "identity": {
                    "work_ref": source_work_refs[index],
                    "link_type": observation.task_deltas[index].link_type,
                    "link_id": observation.task_deltas[index].link_id,
                    "intent_key": observation.task_deltas[index].intent_key,
                },
                "task_kind": observation.task_deltas[index].task_kind,
                "required_capabilities": list(
                    observation.task_deltas[index].required_capabilities
                ),
                "boundary": boundaries[index],
            }
            for index in delta_indexes
        ],
        "current_native_contracts": [
            _compact_state(index, state)
            for index, state in current_states.items()
            if state is not None
        ],
        "evidence_messages": messages,
        "execution_directory": directory,
    }
    return NativeContractContextV7(
        payload=payload,
        evidence_ids=tuple(evidence_ids),
        fact_ids=fact_ids,
        fact_kinds=fact_kinds,
        member_refs=member_refs,
        current_states=current_states,
        source_work_refs=source_work_refs,
    )


def resolve_native_contract_state(
    work_ref: str,
    native_states: dict[str, dict[str, Any]],
    aliases: dict[str, str],
) -> NativeTaskContractState | None:
    current = work_ref
    seen: set[str] = set()
    while current in aliases and current not in seen:
        seen.add(current)
        current = aliases[current]
    value = native_states.get(current)
    if value is None:
        return None
    return NativeTaskContractState.model_validate(value)


def _compact_state(
    delta_index: int,
    state: NativeTaskContractState,
) -> dict[str, Any]:
    return {
        "delta_index": delta_index,
        "work_ref": state.work_ref,
        "revision": state.revision,
        "facts": [
            {
                "fact_id": item.id,
                **item.fact.model_dump(mode="json"),
            }
            for item in state.active_facts()
        ],
    }


def _compact_member(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "display_name": str(
            item.get("displayName") or item.get("display_name") or ""
        ),
        "actor_type": str(
            item.get("actorType") or item.get("actor_type") or "human"
        ).casefold(),
        "role": str(item.get("role") or ""),
        "capabilities": deepcopy([
            str(value) for value in item.get("capabilities") or [] if value
        ][:16]),
    }


__all__ = [
    "NativeContractContextV7", "build_native_contract_context_v7",
    "resolve_native_contract_state",
]
