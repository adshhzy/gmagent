from __future__ import annotations

"""Compile execution proposals against trusted hard boundaries."""

from ..domain_contracts import (
    ActionDecision,
    ExecutionProposal,
    UnifiedMessageObservation,
)
from .contracts import ProposalVerdict, ValidationContext, Violation
from .validators.execution_authority import validate_execution_authority
from .validators.capability import validate_capabilities
from .validators.evidence import validate_evidence
from .validators.execution_consistency import validate_execution_consistency
from .validators.duplicate_execution import validate_duplicate_execution
from .validators.graph import validate_user_graphs
from .validators.identity import validate_execution_identity
from .validators.readiness import validate_readiness
from .validators.risk import validate_risk
from .validators.proposal_shape import validate_execution_shape
from .verdicts import proposal_verdict


def compile_execution_actions(
    observation: UnifiedMessageObservation,
    decision: ActionDecision | UnifiedMessageObservation,
    context: ValidationContext,
    concurrency: tuple[Violation, ...],
) -> tuple[list[ProposalVerdict], list[ExecutionProposal]]:
    verdicts: list[ProposalVerdict] = []
    accepted: list[ExecutionProposal] = []
    for proposal in decision.proposals.execution:
        identity_violations, resolved_agents, resolved_work = (
            validate_execution_identity(
                proposal,
                context,
                observation.task_deltas,
                observation.context_links,
            )
        )
        source_deltas = tuple(
            observation.task_deltas[index]
            for index in proposal.source_delta_indexes
            if 0 <= index < len(observation.task_deltas)
        )
        verdict = proposal_verdict(
            proposal_id=proposal.proposal_id,
            kind="execution",
            action=proposal.action,
            violations=(
                *concurrency,
                *validate_execution_shape(proposal),
                *validate_evidence(proposal, context),
                *validate_execution_consistency(proposal, decision),
                *identity_violations,
                *validate_execution_authority(
                    proposal,
                    context,
                    source_commitments=tuple(
                        delta.execution_commitment for delta in source_deltas
                    ),
                    source_deltas=source_deltas,
                    resolved_work_ref=resolved_work,
                    execution_followup=observation.execution_followup,
                ),
                *validate_duplicate_execution(
                    proposal,
                    context,
                    resolved_work,
                    allow_replacement=(
                        observation.execution_followup
                        in {"reassign", "destructive_change"}
                    ),
                ),
                *validate_capabilities(proposal, context),
                *validate_readiness(
                    proposal,
                    observation.task_deltas,
                    context,
                    execution_followup=observation.execution_followup,
                    resolved_work_ref=resolved_work,
                ),
                *validate_risk(proposal),
                *validate_user_graphs(proposal, observation.task_deltas),
            ),
            resolved_agent_refs=resolved_agents,
            resolved_work_ref=resolved_work,
        )
        verdicts.append(verdict)
        if verdict.verdict == "ACCEPT":
            accepted.append(proposal)
    return verdicts, accepted


__all__ = ["compile_execution_actions"]
