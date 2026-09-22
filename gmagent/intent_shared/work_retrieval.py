from __future__ import annotations

"""Fair micro-batch orchestration over recall-only work ranking."""

from dataclasses import dataclass
from typing import Any

from ..schema import ChatMessage
from .work_ranking import (
    WorkCandidate,
    build_work_catalog,
    rank_work_for_message,
)


@dataclass(frozen=True, slots=True)
class WorkSelection:
    items: list[dict[str, Any]]
    refs_by_message: dict[str, list[str]]
    matched_refs_by_message: dict[str, list[str]]
    match_reasons_by_message: dict[str, dict[str, tuple[str, ...]]]


def select_work_context(
    *,
    messages: list[ChatMessage],
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    per_message_limit: int,
    total_limit: int,
    max_fact_items: int,
) -> WorkSelection:
    if per_message_limit <= 0 or total_limit <= 0 or not messages:
        empty = {item.id: [] for item in messages}
        return WorkSelection(
            items=[], refs_by_message=empty, matched_refs_by_message=empty,
            match_reasons_by_message={item.id: {} for item in messages},
        )
    catalog = build_work_catalog(
        tasks=tasks, candidates=candidates, goals=goals,
        max_fact_items=max_fact_items,
    )
    ranked_and_matches = {
        message.id: rank_work_for_message(
            message, catalog, limit=per_message_limit,
        )
        for message in messages
    }
    ranked = {key: value[0] for key, value in ranked_and_matches.items()}
    matched = {key: value[1] for key, value in ranked_and_matches.items()}

    selected: list[WorkCandidate] = []
    identities: set[str] = set()
    # Round-robin union prevents one micro-batch message consuming all slots.
    for depth in range(per_message_limit):
        for message in messages:
            values = ranked[message.id]
            if depth >= len(values):
                continue
            item = values[depth]
            if item.identity in identities:
                continue
            selected.append(item)
            identities.add(item.identity)
            if len(selected) >= total_limit:
                break
        if len(selected) >= total_limit:
            break

    return WorkSelection(
        items=[item.view for item in selected],
        refs_by_message={
            message.id: [
                item.ref for item in ranked[message.id]
                if item.identity in identities
            ]
            for message in messages
        },
        matched_refs_by_message={
            message.id: [
                item.ref for item in ranked[message.id]
                if item.identity in identities
                and item.identity in matched[message.id]
            ]
            for message in messages
        },
        match_reasons_by_message={
            message.id: {
                item.ref: matched[message.id][item.identity]
                for item in ranked[message.id]
                if item.identity in identities
                and item.identity in matched[message.id]
            }
            for message in messages
        },
    )


def select_work_items(
    *,
    query: str,
    messages: list[ChatMessage],
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    limit: int,
    max_fact_items: int,
) -> list[dict[str, Any]]:
    """Compatibility wrapper for single-view callers."""

    del query
    return select_work_context(
        messages=messages, tasks=tasks, candidates=candidates, goals=goals,
        per_message_limit=limit, total_limit=limit,
        max_fact_items=max_fact_items,
    ).items


def active_work_index(
    *,
    tasks: dict[str, dict[str, Any]],
    candidates: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Return a cheap identity index; detailed facts remain top-k only."""

    catalog = build_work_catalog(
        tasks=tasks, candidates=candidates, goals=goals, max_fact_items=0,
    )
    selected = sorted(
        (item for item in catalog if item.active and item.durable),
        key=lambda item: item.ordinal,
        reverse=True,
    )[:max(0, limit)]
    return [
        {
            key: item.view[key]
            for key in (
                "type", "id", "work_intent_id", "phase", "status",
                "revision", "title", "text_instruction_contract", "current_instruction",
            )
            if item.view.get(key) not in (None, "")
        }
        for item in selected
    ]


__all__ = [
    "WorkSelection", "active_work_index", "select_work_context",
    "select_work_items",
]
