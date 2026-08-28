from __future__ import annotations

"""Build a bounded semantic view without interpreting business intent."""

from dataclasses import dataclass
from typing import Any

from ..schema import ChatMessage
from .context_messages import (
    message_sequence,
    message_view,
    select_formation_history,
    select_history,
)
from .directory_projection import compact_directory
from .session_execution_context import select_session_agent_executions
from .work_retrieval import active_work_index, select_work_context, select_work_items


@dataclass(frozen=True, slots=True)
class ContextBudget:
    # Per-message recall depth. Micro-batches receive a fair bounded union.
    max_work_items: int = 3
    max_batch_work_items: int = 8
    max_recent_messages: int = 6
    max_history_chars: int = 6000
    max_fact_items: int = 14
    max_agents: int = 12
    max_formation_messages: int = 4
    max_formation_chars: int = 2400


def build_semantic_payload(
    *,
    messages: list[ChatMessage],
    recent_messages: list[ChatMessage],
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    agent_tasks: list[dict[str, Any]] | None = None,
    external_context: dict[str, Any] | None = None,
    budget: ContextBudget | None = None,
    skill: str = "gm_agent_intent_observation",
    contract_version: str = "unspecified",
) -> dict[str, Any]:
    limits = budget or ContextBudget()
    total_work_limit = (
        limits.max_work_items
        if len(messages) <= 1
        else min(
            limits.max_batch_work_items,
            limits.max_work_items * len(messages),
        )
    )
    selection = select_work_context(
        messages=messages,
        tasks=tasks,
        candidates=candidates,
        goals=goals,
        per_message_limit=limits.max_work_items,
        total_limit=total_work_limit,
        max_fact_items=limits.max_fact_items,
    )
    history = select_history(
        recent_messages,
        selection.items,
        max_messages=limits.max_recent_messages,
        max_chars=limits.max_history_chars,
    )
    formation_history = select_formation_history(
        recent_messages,
        excluded_ids={item.id for item in history} | {item.id for item in messages},
        enabled=any(
            not selection.matched_refs_by_message.get(item.id)
            for item in messages
        ),
        max_messages=limits.max_formation_messages,
        max_chars=limits.max_formation_chars,
    )
    # Session execution identity survives short topic detours even when its
    # source message falls outside the text-history token window.
    recent_message_ids = {item.id for item in recent_messages} | {item.id for item in messages}
    return {
        "skill": skill,
        "contract_version": contract_version,
        "group_directory": compact_directory(
            group_members,
            messages,
            max_agents=limits.max_agents,
        ),
        "work_items": selection.items,
        "active_work_index": active_work_index(
            tasks=tasks,
            candidates=candidates,
            goals=goals,
            limit=max(8, total_work_limit * 2),
        ),
        "session_agent_executions": select_session_agent_executions(
            agent_tasks if not tasks and not candidates else [],
            recent_message_ids=recent_message_ids,
        ),
        "recent_messages": [message_view(item) for item in history],
        "formation_history": [
            message_view(item) for item in formation_history
        ],
        "messages": [
            {
                "message_id": item.id,
                "sequence": message_sequence(item),
                "current_message": message_view(item),
                "candidate_work_refs": selection.refs_by_message.get(
                    item.id,
                    [],
                ),
                "matched_work_refs": selection.matched_refs_by_message.get(
                    item.id,
                    [],
                ),
                "candidate_work_matches": [
                    {"work_ref": ref, "reasons": list(reasons)}
                    for ref, reasons in selection.match_reasons_by_message.get(
                        item.id, {}
                    ).items()
                ],
            }
            for item in messages
        ],
        "external_facts": _compact_external_facts(external_context),
        "context_limits": {
            "max_work_items": limits.max_work_items,
            "max_batch_work_items": limits.max_batch_work_items,
            "max_recent_messages": limits.max_recent_messages,
            "max_history_chars": limits.max_history_chars,
            "max_formation_messages": limits.max_formation_messages,
            "max_formation_chars": limits.max_formation_chars,
        },
    }


def _compact_external_facts(value: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    allowed = {}
    for key in ("timezone", "locale", "tenantId", "platform", "groupId"):
        item = value.get(key)
        if item not in (None, "", [], {}):
            allowed[key] = item
    return allowed


__all__ = [
    "ContextBudget",
    "build_semantic_payload",
    "select_work_items",
]
