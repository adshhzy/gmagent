from __future__ import annotations

"""Build typed runtime context without deciding language or actions."""

import copy
from typing import Any

from ..action_protocol import ValidationContext
from ..action_protocol.reply_eligibility import derive_reply_eligibility_facts
from ..group_member_policy import explicitly_addressed_agents
from ..runtime.state_store import RuntimeStateStore
from ..schema import ChatMessage
from .execution_envelope import execution_envelopes
from .execution_state import active_execution_work_refs, refreshable_execution_work_refs
from .native_v7_contract_stage import project_work_item_with_native_contract


def build_validation_context(
    *,
    store: RuntimeStateStore,
    message: ChatMessage,
    batch_work_refs: dict[str, str],
    group_members: list[dict[str, Any]],
    formation_policy: str,
    work_items: list[dict[str, Any]],
) -> ValidationContext:
    metadata = message.metadata or {}
    return ValidationContext(
        message_id=message.id,
        group_id=message.group_id,
        author=message.author,
        author_type=message.author_type,
        message_revision=int(
            metadata.get("messageVersion")
            or metadata.get("message_version")
            or 1
        ),
        group_sequence=(
            int(metadata["sequence"])
            if metadata.get("sequence") is not None else None
        ),
        message_active=str(
            metadata.get("lifecycleStatus")
            or metadata.get("lifecycle_status")
            or "active"
        ) == "active",
        formation_policy=formation_policy,
        group_members=tuple(copy.deepcopy(group_members)),
        explicit_agent_refs=explicitly_addressed_agents(
            group_members, message.text, message.mentions,
        ),
        reply_eligibility=derive_reply_eligibility_facts(
            message, group_members, store.messages,
        ),
        work_items=tuple(work_items),
        batch_work_refs=copy.deepcopy(batch_work_refs),
        active_execution_work_refs=active_execution_work_refs(store),
        refreshable_execution_work_refs=refreshable_execution_work_refs(store),
        execution_envelopes=execution_envelopes(store),
    )


def build_work_items(store: RuntimeStateStore) -> list[dict[str, Any]]:
    return [
        *[
            project_work_item_with_native_contract(store, "task", item)
            for item in store.tasks.values()
        ],
        *[
            project_work_item_with_native_contract(store, "candidate", item)
            for item in store.candidates
        ],
        *[
            {"type": "goal", **copy.deepcopy(item)}
            for item in store.goal_tracks
        ],
    ]


__all__ = ["build_validation_context", "build_work_items"]
