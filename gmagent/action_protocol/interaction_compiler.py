from __future__ import annotations

"""Compile one visible interaction proposal against hard IM invariants."""

from ..domain_contracts import (
    ActionDecision,
    InteractionProposal,
    UnifiedMessageObservation,
)
from .contracts import ProposalVerdict, ValidationContext, Violation
from .reply_eligibility import validate_reply_eligibility
from .validators.evidence import validate_evidence
from .validators.identity import validate_interaction_identity
from .validators.proposal_shape import validate_interaction_shape
from .verdicts import proposal_verdict


def compile_interaction(
    observation: UnifiedMessageObservation,
    decision: ActionDecision | UnifiedMessageObservation,
    context: ValidationContext,
    concurrency: tuple[Violation, ...],
) -> tuple[ProposalVerdict, InteractionProposal | None]:
    proposal = decision.proposals.interaction
    identity_violations, resolved_agents = validate_interaction_identity(
        proposal,
        context,
        len(observation.task_deltas),
    )
    violations = (
        *concurrency,
        *validate_interaction_shape(proposal),
        *(validate_evidence(proposal, context) if proposal is not None else ()),
        *validate_reply_eligibility(decision, context),
        *identity_violations,
    )
    verdict = proposal_verdict(
        proposal_id="interaction",
        kind="interaction",
        action=proposal.action if proposal is not None else "silence",
        violations=violations,
        resolved_agent_refs=resolved_agents,
    )
    accepted = proposal if verdict.verdict == "ACCEPT" else None
    return verdict, accepted


__all__ = ["compile_interaction"]
