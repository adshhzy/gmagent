from __future__ import annotations

"""Persist unmet LLM participation decisions without interpreting wording."""

from typing import Any

from ..action_protocol import ActionPlan
from ..domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    ParticipationAssessment,
    SemanticObservation,
)
from ..domain_contracts.work_lineage import canonical_work_ref
from ..intervention_obligations import (
    InterventionObligationSpec,
    open_or_update_obligation,
    resolve_obligations,
)
from ..runtime.state_store import RuntimeStateStore
from ..schema import ChatMessage
def apply_participation_lifecycle(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: SemanticObservation,
    plan: ActionPlan,
    merge_actions: list[dict[str, Any]] | None = None,
    *,
    decision: ActionDecision | None = None,
    unmet_actions: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Apply only typed lifecycle transitions; never manufacture an action."""

    semantic_decision = decision or ActionDecision(
        message_id=observation.message_id,
        participation=getattr(observation, "participation", ParticipationAssessment()),
        proposals=getattr(observation, "proposals", ActionProposalSet()),
    )
    assessment = semantic_decision.participation
    work_ids = _work_intent_ids(
        store, observation, semantic_decision, merge_actions or []
    )
    accepted_actions = {
        *((plan.interaction.action,) if plan.interaction is not None else ()),
        *(item.action for item in plan.execution_actions),
    }
    should_resolve = bool(accepted_actions) or assessment.human_coverage in {
        "covered_by_human", "resolved",
    }
    if should_resolve:
        transition = resolve_obligations(
            store.intervention_obligations,
            evidence_message_id=message.id,
            observed_at=message.timestamp,
            work_intent_ids=work_ids,
            topic=assessment.basis if not work_ids else None,
            satisfied_actions=accepted_actions,
        )
        store.intervention_obligations = transition.obligations
        return _summary(transition.action, transition.affected_ids)

    proposed_actions = bool(
        semantic_decision.proposals.interaction is not None
        or semantic_decision.proposals.execution
        or unmet_actions
    )
    unmet = (
        assessment.necessity in {"required", "beneficial"}
        and (
            assessment.timing in {"defer", "wait_human"}
            or proposed_actions
        )
    )
    if not unmet:
        return _summary("none", ())

    affected: list[str] = []
    transition_name = "none"
    for work_id in work_ids or (f"message:{message.id}",):
        transition = open_or_update_obligation(
            store.intervention_obligations,
            InterventionObligationSpec(
                kind="participation_followup",
                work_intent_id=work_id,
                topic=assessment.basis,
                acceptable_actions=(
                    unmet_actions or assessment.preferred_actions
                ),
                allowed_channels=_allowed_channels(
                    unmet_actions or assessment.preferred_actions
                ),
            ),
            evidence_message_id=message.id,
            observed_at=message.timestamp,
        )
        store.intervention_obligations = transition.obligations
        transition_name = transition.action
        affected.extend(transition.affected_ids)
    return _summary(transition_name, tuple(dict.fromkeys(affected)))


def _work_intent_ids(
    store: RuntimeStateStore,
    observation: SemanticObservation,
    decision: ActionDecision,
    merge_actions: list[dict[str, Any]],
) -> tuple[str, ...]:
    indexes = decision.participation.work_delta_indexes
    if not indexes and len(observation.task_deltas) == 1:
        indexes = (0,)
    work_items = [
        *({"type": "task", **item} for item in store.tasks.values()),
        *({"type": "candidate", **item} for item in store.candidates),
        *({"type": "goal", **item} for item in store.goal_tracks),
    ]
    projected = {
        int(item["delta_index"]): canonical_work_ref(
            work_items,
            link_type=("task" if item.get("task_id") else "candidate"),
            link_id=item.get("task_id") or item.get("candidate_id"),
        )
        for item in merge_actions
        if item.get("delta_index") is not None
        and (item.get("task_id") or item.get("candidate_id"))
    }
    identities: list[str] = []
    for index in indexes:
        delta = observation.task_deltas[index]
        identity = projected.get(index) or canonical_work_ref(
            work_items,
            link_type=delta.link_type,
            link_id=delta.link_id,
            intent_key=delta.intent_key,
        )
        identities.append(identity)
    return tuple(dict.fromkeys(identities))


def _allowed_channels(actions: tuple[str, ...]) -> tuple[str, ...]:
    channels: list[str] = []
    if any(action in {
        "direct_answer", "ask_clarification", "notify_coordination",
        "risk_reminder", "request_authorization", "propose_execution_plan",
    } for action in actions):
        channels.append("group_message")
    if "suggest_agent_task" in actions:
        channels.append("quiet_suggestion")
    if any(action in {
        "invoke_agent", "dispatch_agent", "decompose_task",
        "dispatch_execution_graph", "request_approval", "stop_execution",
    } for action in actions):
        channels.append("internal_execution")
    return tuple(channels)


def _summary(action: str, affected_ids: tuple[str, ...]) -> dict[str, Any]:
    return {"action": action, "affected_ids": list(affected_ids)}


__all__ = ["apply_participation_lifecycle"]
