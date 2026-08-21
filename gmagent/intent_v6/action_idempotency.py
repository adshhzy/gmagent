from __future__ import annotations

"""Protocol-level duplicate-action checks over typed work references."""

from ..domain_contracts.work_lineage import canonical_work_ref


def validate_action_idempotency(
    decision,
    observation,
    recent: list[dict],
    work_items: list[dict] | None = None,
) -> None:
    interaction = decision.proposals.interaction
    if interaction is None:
        return
    current_refs = source_work_refs(
        observation, interaction.source_delta_indexes, work_items or [],
    )
    same_basis_and_work = lambda item: (
        item.get("participation_basis") == decision.participation.basis
        and bool(current_refs.intersection(item.get("source_work_refs") or []))
    )
    repeated_suggestion = any(
        (
            item.get("action") == "suggest_agent_task"
            or item.get("external_action") == "dispatch_agent"
            or bool(item.get("agent_task_ids"))
        )
        and (
            same_basis_and_work(item)
            or (
                not item.get("participation_basis")
                and current_refs.intersection(item.get("source_work_refs") or [])
            )
        )
        for item in recent
    )
    if interaction.action == "suggest_agent_task" and repeated_suggestion:
        raise ValueError("duplicate agent suggestion or handoff for the same work")
    repeated_group_need = any(
        item.get("external_action") == "group_message"
        and bool(current_refs.intersection(item.get("source_work_refs") or []))
        and (
            item.get("interaction_action") == interaction.action
            or (
                not item.get("interaction_action")
                and item.get("participation_basis") == decision.participation.basis
            )
        )
        for item in recent
    )
    if interaction.action in {
        "ask_clarification", "notify_coordination", "risk_reminder",
    } and repeated_group_need:
        raise ValueError("duplicate group intervention for the same work and need")


def source_work_refs(
    observation,
    indexes: tuple[int, ...],
    work_items: list[dict],
) -> set[str]:
    refs: set[str] = set()
    for index in indexes:
        delta = observation.task_deltas[index]
        refs.add(canonical_work_ref(
            work_items,
            link_type=delta.link_type,
            link_id=delta.link_id,
            intent_key=delta.intent_key,
        ))
    return refs


__all__ = ["source_work_refs", "validate_action_idempotency"]
