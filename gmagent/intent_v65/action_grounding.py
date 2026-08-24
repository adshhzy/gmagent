from __future__ import annotations
"""Ground an LLM action outcome in an immutable semantic observation.

These checks reject cross-contract contradictions.  They do not infer intent
from text and never replace, add, or rewrite a model-authored action.
"""

from .action_envelope import ActionDecisionEnvelope
from ..domain_contracts import SemanticObservation
from .execution_request_grounding import validate_execution_request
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
    _validate_source_delta_indexes(decision, observation)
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
    validate_execution_request(decision, observation, action_payload or {})
    validate_answer_grounding(decision, observation, action_payload or {})


def _validate_source_delta_indexes(
    decision: ActionDecisionEnvelope,
    observation: SemanticObservation,
) -> None:
    limit = len(observation.task_deltas)
    indexes = [
        *(decision.proposals.interaction.source_delta_indexes
          if decision.proposals.interaction else ()),
        *(index for item in decision.proposals.execution
          for index in item.source_delta_indexes),
        *(index for item in decision.proposals.state
          for index in item.source_delta_indexes),
        *(item.source_delta_index for item in decision.work_readiness),
    ]
    if any(index < 0 or index >= limit for index in indexes):
        raise ValueError("action source_delta_index out of range")
    readiness_indexes = [
        item.source_delta_index for item in decision.work_readiness
    ]
    if len(readiness_indexes) != len(set(readiness_indexes)):
        raise ValueError("work readiness delta indexes must be unique")
    # V6.5 observations require an explicit readiness judgment for each work
    # delta.  Stored V6.4 aggregate observations remain readable through the
    # compatibility compiler and did not carry this separate contract.
    if (
        type(observation) is SemanticObservation
        and set(readiness_indexes) != set(range(limit))
    ):
        raise ValueError("work readiness must cover every observed task delta")
    state_indexes = [
        index
        for item in decision.proposals.state
        for index in item.source_delta_indexes
    ]
    if len(state_indexes) != len(set(state_indexes)):
        raise ValueError("state proposals must not duplicate a task delta")


__all__ = ["action_evidence_ids", "validate_action_grounding"]
