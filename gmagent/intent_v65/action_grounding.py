from __future__ import annotations
"""Ground an LLM action outcome in an immutable semantic observation.

These checks reject cross-contract contradictions.  They do not infer intent
from text and never replace, add, or rewrite a model-authored action.
"""

from .action_envelope import ActionDecisionEnvelope
from ..domain_contracts import SemanticObservation
from .answer_grounding import validate_answer_grounding
from .action_evidence import action_evidence_ids

def validate_action_grounding(
    decision: ActionDecisionEnvelope,
    observation: SemanticObservation,
    *,
    allowed_evidence_message_ids: set[str] | None = None,
    recent_interventions: list[dict] | None = None,
    action_payload: dict | None = None,
) -> None:
    interaction = decision.proposals.interaction
    if interaction is not None and interaction.action in {
        "suggest_agent_task", "propose_execution_plan",
    }:
        if not interaction.target_agent_refs:
            raise ValueError("agent suggestion requires an exact target Agent")
        if not interaction.source_delta_indexes:
            raise ValueError("agent suggestion requires a durable work delta")
    assessment = decision.participation
    if assessment.basis == "human_covered":
        raise ValueError("basis must name the underlying covered need")
    if assessment.necessity in {"required", "beneficial"}:
        if not assessment.basis_evidence_message_ids or not assessment.basis_summary:
            raise ValueError("participation requires explicit basis evidence")
    if allowed_evidence_message_ids is not None:
        unknown = set(assessment.basis_evidence_message_ids).difference(
            allowed_evidence_message_ids
        )
        if unknown:
            raise ValueError("participation cites unknown message evidence")
        action_evidence = [
            *(interaction.evidence_message_ids if interaction is not None else ()),
            *(
                evidence_id
                for proposal in (
                    *decision.proposals.state,
                    *decision.proposals.execution,
                )
                for evidence_id in proposal.evidence_message_ids
            ),
            *(
                evidence_id
                for readiness in decision.work_readiness
                for evidence_id in readiness.evidence_message_ids
            ),
        ]
        unknown_actions = set(action_evidence).difference(
            allowed_evidence_message_ids
        )
        if unknown_actions:
            raise ValueError("action decision cites unknown message evidence")
    validate_answer_grounding(decision, observation, action_payload or {})


__all__ = ["action_evidence_ids", "validate_action_grounding"]
