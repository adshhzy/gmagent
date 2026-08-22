from __future__ import annotations

"""Match durable proposals to an earlier unmet typed execution request."""

from typing import Any


DURABLE_ACTIONS = {
    "dispatch_agent", "decompose_task", "dispatch_execution_graph",
}


def has_open_durable_obligation(payload: dict[str, Any]) -> bool:
    return any(
        set(item.get("acceptable_actions") or ()).intersection(DURABLE_ACTIONS)
        for item in payload.get("open_participation_obligations") or []
    )


def proposal_matches_open_obligation(
    proposal: Any,
    observation: Any,
    payload: dict[str, Any],
) -> bool:
    if proposal.action not in DURABLE_ACTIONS:
        return False
    obligations = [
        item
        for item in payload.get("open_participation_obligations") or []
        if proposal.action in set(item.get("acceptable_actions") or ())
    ]
    if not obligations or not proposal.source_delta_indexes:
        return False
    return all(
        _delta_matches_any_obligation(
            observation.task_deltas[index], payload, obligations,
        )
        for index in proposal.source_delta_indexes
        if 0 <= index < len(observation.task_deltas)
    )


def _delta_matches_any_obligation(
    delta: Any,
    payload: dict[str, Any],
    obligations: list[dict[str, Any]],
) -> bool:
    aliases: set[str] = set()
    for item in payload.get("work_items") or []:
        if not _same_linked_work(delta, item):
            continue
        for key in ("work_intent_id", "canonical_work_id"):
            aliases.update(_work_aliases(item.get(key)))
    return bool(aliases) and any(
        aliases.intersection(_work_aliases(item.get("work_intent_id")))
        for item in obligations
    )


def _same_linked_work(delta: Any, item: dict[str, Any]) -> bool:
    return bool(
        delta.link_type in {"task", "candidate"}
        and delta.link_id
        and str(item.get("id") or "") == str(delta.link_id)
        and str(item.get("type") or "") == str(delta.link_type)
    )


def _work_aliases(value: Any) -> set[str]:
    raw = str(value or "").strip().casefold()
    if not raw:
        return set()
    return {raw, raw.removeprefix("work:"), f"work:{raw.removeprefix('work:')}"}


__all__ = [
    "DURABLE_ACTIONS",
    "has_open_durable_obligation",
    "proposal_matches_open_obligation",
]
