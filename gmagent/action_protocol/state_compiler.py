from __future__ import annotations

"""Derive and compile lifecycle actions from the sole TaskDelta authority."""

from ..domain_contracts import (
    ActionDecision,
    SemanticObservation,
    StateProposal,
    UnifiedMessageObservation,
)
from .contracts import ProposalVerdict, ValidationContext, Violation
from .formation_permit import evaluate_formation_permit
from .helpers import resolve_delta_work_ref
from .validators.state_authority import validate_state_authority
from .validators.evidence import validate_evidence
from .validators.identity import validate_state_identity
from .validators.state_consistency import validate_state_consistency
from .verdicts import proposal_verdict


def compile_state_actions(
    observation: UnifiedMessageObservation,
    decision: ActionDecision | UnifiedMessageObservation,
    context: ValidationContext,
    concurrency: tuple[Violation, ...],
) -> tuple[list[ProposalVerdict], list[StateProposal]]:
    verdicts: list[ProposalVerdict] = []
    accepted: list[StateProposal] = []
    for proposal in decision.proposals.state:
        identity_violations, resolved_work = validate_state_identity(
            proposal,
            context,
            observation.task_deltas,
            observation.context_links,
        )
        source_delta = (
            observation.task_deltas[proposal.source_delta_indexes[0]]
            if proposal.source_delta_indexes
            and 0 <= proposal.source_delta_indexes[0]
            < len(observation.task_deltas)
            else None
        )
        verdict = proposal_verdict(
            proposal_id=proposal.proposal_id,
            kind="state",
            action=proposal.action,
            violations=(
                *concurrency,
                *validate_evidence(proposal, context),
                *validate_state_consistency(
                    proposal,
                    observation,
                    context,
                    resolved_work_ref=resolved_work,
                ),
                *identity_violations,
                *validate_state_authority(
                    proposal,
                    context,
                    resolved_work,
                    source_delta,
                ),
            ),
            resolved_work_ref=resolved_work,
        )
        verdicts.append(verdict)
        if verdict.verdict == "ACCEPT":
            accepted.append(proposal)
    return verdicts, accepted


def derive_state_proposals(
    observation: UnifiedMessageObservation,
    context: ValidationContext,
) -> tuple[StateProposal, ...]:
    result: list[StateProposal] = []
    for index, delta in enumerate(observation.task_deltas):
        resolved_ref = resolve_delta_work_ref(
            delta,
            context,
            observation.context_links,
        )
        if (
            resolved_ref
            and delta.event_type == "update"
            and not delta.field_ops
            and delta.user_execution_plan is None
        ):
            # A typed "continue/status" relation can be needed as an Action
            # source without mutating the durable task. Incrementing its
            # revision would suspend the exact active AgentTask even though no
            # work field changed.
            continue
        if delta.event_type == "cancel" or delta.formation_signal == "task_rejected":
            action, reason_code = "cancel_task", "derived_from_cancel"
        elif delta.event_type == "block":
            action, reason_code = "block_task", "derived_from_block"
        elif delta.event_type == "unblock":
            action, reason_code = "resolve_blocker", "derived_from_unblock"
        else:
            permit = evaluate_formation_permit(delta, resolved_ref)
            action = {
                "record_candidate": "record_candidate",
                "form_task": "form_task",
                "update_existing": "update_task",
            }[permit.action]
            reason_code = f"derived_from_{delta.event_type}_{permit.reason_code}"
        result.append(StateProposal(
            proposal_id=f"state_delta_{index}",
            action=action,
            source_delta_indexes=(index,),
            evidence_message_ids=tuple(delta.evidence_message_ids),
            reason_code=reason_code,
            confidence=delta.confidence,
        ))
    return tuple(result)


def project_state_decision(
    observation: UnifiedMessageObservation,
    decision: ActionDecision,
    context: ValidationContext,
) -> ActionDecision:
    """Attach the single mechanical TaskDelta lifecycle projection for V6.5."""

    if not isinstance(observation, SemanticObservation) or decision.proposals.state:
        return decision
    proposals = decision.proposals.model_copy(update={
        "state": derive_state_proposals(observation, context),
    })
    return decision.model_copy(update={"proposals": proposals})


__all__ = [
    "compile_state_actions", "derive_state_proposals", "project_state_decision",
]
