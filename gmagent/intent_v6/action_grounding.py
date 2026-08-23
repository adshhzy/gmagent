from __future__ import annotations
"""Ground an LLM action outcome in an immutable semantic observation.

These checks reject cross-contract contradictions.  They do not infer intent
from text and never replace, add, or rewrite a model-authored action.
"""

from .action_envelope import ActionDecisionEnvelope
from .action_idempotency import validate_action_idempotency
from .execution_idempotency import validate_execution_idempotency
from .contracts import UnifiedMessageObservationV6
from .execution_directive_grounding import validate_execution_directive
from .answer_grounding import validate_answer_grounding
from .action_evidence import action_evidence_ids

def validate_action_grounding(
    decision: ActionDecisionEnvelope,
    observation: UnifiedMessageObservationV6,
    *,
    allowed_evidence_message_ids: set[str] | None = None,
    recent_interventions: list[dict] | None = None,
    action_payload: dict | None = None,
) -> None:
    _validate_source_delta_indexes(decision, observation)
    interaction = decision.proposals.interaction
    if interaction is not None and interaction.action == "suggest_agent_task":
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
    validate_execution_directive(decision, observation, action_payload or {})
    validate_execution_idempotency(
        decision, observation, recent_interventions or [],
        list((action_payload or {}).get("work_items") or []),
    )

    validate_answer_grounding(decision, observation, action_payload or {})
    validate_action_idempotency(
        decision,
        observation,
        recent_interventions or [],
        list((action_payload or {}).get("work_items") or []),
    )


def _validate_source_delta_indexes(
    decision: ActionDecisionEnvelope,
    observation: UnifiedMessageObservationV6,
) -> None:
    limit = len(observation.task_deltas)
    indexes = [
        *(decision.proposals.interaction.source_delta_indexes
          if decision.proposals.interaction else ()),
        *(index for item in decision.proposals.execution
          for index in item.source_delta_indexes),
    ]
    if any(index < 0 or index >= limit for index in indexes):
        raise ValueError("action source_delta_index out of range")


__all__ = ["action_evidence_ids", "validate_action_grounding"]
