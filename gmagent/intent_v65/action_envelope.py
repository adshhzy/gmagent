from __future__ import annotations

"""Wire envelope for an auditable participation and action decision."""

from pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator

from ..domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    ParticipationAssessment,
    WorkReadinessAssessment,
)
from .action_wire_contract import (
    preserve_execution,
    preserve_interaction,
    project_wire_participation,
)
from .action_coherence import validate_action_decision_coherence


class ActionDecisionEnvelope(ActionDecision):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_coherent_participation(self, info: ValidationInfo) -> "ActionDecisionEnvelope":
        validate_action_decision_coherence(
            self.participation, self.proposals,
            acknowledgement_delta_indexes=(info.context or {}).get(
                "acknowledgement_delta_indexes", frozenset(),
            ),
        )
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
            message_id=message_id,
            participation=participation,
            work_readiness=(),
            proposals=proposals,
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
        work_readiness=(),
        proposals=proposals,
    )


def parse_action_envelope_data(
    data: dict, *, acknowledgement_delta_indexes=frozenset(),
) -> ActionDecisionEnvelope:
    """Map the flat provider wire contract to the nested domain contract."""

    context = {"acknowledgement_delta_indexes": acknowledgement_delta_indexes}
    if "proposals" in data:
        return ActionDecisionEnvelope.model_validate(data, context=context)
    v64_keys = {"message_id", "participation", "interaction", "execution"}
    v65_keys = {
        "message_id", "participation", "work_readiness", "interaction",
        "execution",
    }
    if frozenset(data) not in {frozenset(v64_keys), frozenset(v65_keys)}:
        raise ValueError("action wire envelope keys do not match schema")
    interaction = preserve_interaction(data.get("interaction"))
    execution = preserve_execution([
        {**item, "required_capabilities": []}
        for item in (data.get("execution") or [])
    ])
    readiness = [
        WorkReadinessAssessment.model_validate(item)
        for item in (data.get("work_readiness") or [])
    ]
    participation = project_wire_participation(
        data.get("participation") or {}, interaction, execution,
    )
    return ActionDecisionEnvelope.model_validate({
        "message_id": data.get("message_id"),
        "participation": participation,
        "work_readiness": readiness,
        "proposals": {
            "interaction": interaction,
            "state": [],
            "execution": execution,
        },
    }, context=context)
__all__ = ["ActionDecisionEnvelope", "mock_action_envelope", "parse_action_envelope_data"]
