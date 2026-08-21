from __future__ import annotations

"""Wire envelope for an auditable participation and action decision."""

from pydantic import BaseModel, ConfigDict, model_validator

from ..domain_contracts import ActionProposalSet, ParticipationAssessment
from .action_wire_contract import (
    preserve_execution,
    preserve_interaction,
    project_wire_participation,
)
from .action_coherence import validate_action_decision_coherence


class ActionDecisionEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    participation: ParticipationAssessment
    proposals: ActionProposalSet

    @model_validator(mode="after")
    def require_coherent_participation(self) -> "ActionDecisionEnvelope":
        validate_action_decision_coherence(self.participation, self.proposals)
        return self

    @property
    def intervention_disposition(self) -> str:
        return (
            "action_proposed"
            if self.proposals.interaction is not None or self.proposals.execution
            else "no_action"
        )


def mock_action_envelope(
    message_id: str,
    participation: ParticipationAssessment,
    proposals: ActionProposalSet,
) -> ActionDecisionEnvelope:
    """Create a coherent development-only envelope for stored fixture proposals."""

    actions = tuple(dict.fromkeys([
        *((proposals.interaction.action,) if proposals.interaction else ()),
        *(item.action for item in proposals.execution),
    ]))
    if not actions:
        return ActionDecisionEnvelope(
            message_id=message_id, participation=participation, proposals=proposals,
        )
    indexes = tuple(dict.fromkeys([
        *(proposals.interaction.source_delta_indexes if proposals.interaction else ()),
        *(index for item in proposals.execution for index in item.source_delta_indexes),
    ]))
    presentation = (
        "quiet_suggestion"
        if proposals.interaction is not None
        and proposals.interaction.action == "suggest_agent_task"
        else "group_message"
        if proposals.interaction is not None
        else "internal_execution"
    )
    return ActionDecisionEnvelope(
        message_id=message_id,
        participation=ParticipationAssessment(
            necessity="required", timing="now", basis="explicit_request",
            human_coverage="none", presentation=presentation,
            preferred_actions=actions,
            work_delta_indexes=indexes,
            silence_risk="high", interruption_cost="low", confidence=1.0,
        ),
        proposals=proposals,
    )


def parse_action_envelope_data(data: dict) -> ActionDecisionEnvelope:
    """Map the flat provider wire contract to the nested domain contract."""

    if "proposals" in data:
        return ActionDecisionEnvelope.model_validate(data)
    expected_keys = {"message_id", "participation", "interaction", "execution"}
    if set(data) != expected_keys:
        raise ValueError("action wire envelope keys do not match schema")
    interaction = preserve_interaction(data.get("interaction"))
    execution = preserve_execution([
        {**item, "required_capabilities": []}
        for item in (data.get("execution") or [])
    ])
    participation = project_wire_participation(
        data.get("participation") or {}, interaction, execution,
    )
    return ActionDecisionEnvelope.model_validate({
        "message_id": data.get("message_id"),
        "participation": participation,
        "proposals": {
            "interaction": interaction,
            "state": [],
            "execution": execution,
        },
    })
__all__ = ["ActionDecisionEnvelope", "mock_action_envelope", "parse_action_envelope_data"]
