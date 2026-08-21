from __future__ import annotations
"""Typed selection of possible action omissions for LLM review."""
from .contracts import UnifiedMessageObservationV6

def omission_review_reasons(
    observation: UnifiedMessageObservationV6,
    action_context: dict | None = None,
    open_obligations: list[dict] | None = None,
    *,
    decision_failed: bool = False,
) -> tuple[str, ...]:
    if decision_failed:
        return ("primary_action_decision_failed",)
    if observation.proposals.interaction is not None or observation.proposals.execution:
        return ()

    context = action_context or {}
    facts = context.get("trusted_action_facts") or context
    collaboration = context.get("collaboration_context") or {}
    assessment = observation.participation
    reasons: list[str] = []
    if facts.get("gm_explicitly_addressed") and any(
        act.act_type in {"request", "question"}
        for act in observation.message_acts
    ):
        reasons.append("unanswered_direct_gm_request")
    if assessment.confidence < 0.65 and assessment.silence_risk in {"high", "medium"}:
        reasons.append("low_confidence_high_consequence_silence")
    if (
        assessment.basis == "handoff_ready"
        and assessment.human_coverage == "none"
        and assessment.timing in {"defer", "wait_human"}
    ):
        reasons.append("deferred_handoff_readiness_recheck")

    linked = collaboration.get("linked_work_facts") or []
    if (
        facts.get("actor_has_decision_authority")
        and (context.get("policy_context") or {}).get("formation_policy")
        == "auto_authorized"
        and any(
            delta.execution_directive == "proceed_now"
            for delta in observation.task_deltas
        )
        and not any(item.get("execution_owner") for item in linked)
    ):
        reasons.append("authorized_unowned_execution_gap")
    if any(
        delta.event_type == "block"
        and delta.execution_commitment not in {
            "proposer_commitment", "agent_handoff",
        }
        for delta in observation.task_deltas
    ):
        reasons.append("uncovered_typed_blocker")
    uncertain_refs = {
        (item.link_type, item.link_id)
        for item in observation.context_links
        if item.relation == "asks_about" and item.confidence < 0.75
    }
    if len(uncertain_refs) > 1:
        reasons.append("multiple_uncertain_work_references")
    if collaboration.get("current_exclusive_changes") and not facts.get(
        "actor_has_decision_authority"
    ):
        reasons.append("unresolved_exclusive_change")
    if _confirmed_work_missing_coordinates(collaboration):
        reasons.append("confirmed_work_missing_owner_or_deadline")
    if _mature_candidate_without_owner(observation, collaboration):
        reasons.append("mature_candidate_handoff_recheck")

    work_refs = {
        f"intent:{delta.intent_key}" for delta in observation.task_deltas
    } | {
        f"{delta.link_type}:{delta.link_id}"
        for delta in observation.task_deltas
        if delta.link_type in {"task", "candidate"} and delta.link_id
    }
    if any(
        item.get("status") == "open"
        and str(item.get("work_intent_id") or "") in work_refs
        for item in (open_obligations or [])
    ):
        reasons.append("open_participation_obligation_unhandled")
    return tuple(dict.fromkeys(reasons))


def _confirmed_work_missing_coordinates(collaboration: dict) -> bool:
    milestones = collaboration.get("work_milestones") or []
    if not any(item.get("formation_signal") == "task_confirmed" for item in milestones):
        return False
    changed = {
        field
        for item in milestones
        for field in item.get("changed_fields") or []
    }
    linked = collaboration.get("linked_work_facts") or []
    has_owner = "owner" in changed or any(item.get("owner") for item in linked)
    has_deadline = "deadline" in changed or any(item.get("deadline") for item in linked)
    return not has_owner or not has_deadline


def _mature_candidate_without_owner(
    observation: UnifiedMessageObservationV6,
    collaboration: dict,
) -> bool:
    linked = collaboration.get("linked_work_facts") or []
    if any(item.get("owner") or item.get("execution_owner") for item in linked):
        return False
    return any(
        delta.link_type == "candidate"
        and delta.execution_directive == "permission_only"
        and {op.field for op in delta.field_ops}.issuperset(
            {"deliverable", "deadline"}
        )
        for delta in observation.task_deltas
    )


__all__ = ["omission_review_reasons"]
