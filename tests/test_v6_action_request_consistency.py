from __future__ import annotations

import pytest

from gmagent.intent_v6.action_envelope import parse_action_envelope_data
from gmagent.intent_v6.action_request_consistency import (
    validate_explicit_service_coverage,
)
from gmagent.intent_v6.contracts import UnifiedMessageObservationV6
from gmagent.schema import MessageAct


def _observation(*, durability: str = "immediate") -> UnifiedMessageObservationV6:
    return UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=[MessageAct(
            act_type="request",
            semantic_kind="one_shot_action",
            durability=durability,
            evidence_message_ids=["m1"],
            confidence=0.95,
        )],
        task_deltas=[],
    )


def _silence():
    return parse_action_envelope_data({
        "message_id": "m1",
        "participation": {
            "disposition": "silent",
            "basis": "no_added_value",
            "human_coverage": "not_applicable",
            "silence_risk": "low",
            "interruption_cost": "low",
            "basis_evidence_message_ids": ["m1"],
            "basis_summary": "No action.",
            "confidence": 0.9,
        },
        "interaction": None,
        "execution": [],
    })


def test_explicit_immediate_agent_request_cannot_be_silenced() -> None:
    with pytest.raises(ValueError, match="requires_invoke_agent"):
        validate_explicit_service_coverage(
            _silence(), _observation(),
            {"trusted_action_facts": {"explicit_agent_refs": ["agent-a"]}},
        )


def test_non_addressed_or_durable_work_is_not_reinterpreted() -> None:
    validate_explicit_service_coverage(
        _silence(), _observation(),
        {"trusted_action_facts": {"explicit_agent_refs": []}},
    )
    validate_explicit_service_coverage(
        _silence(), _observation(durability="durable"),
        {"trusted_action_facts": {"explicit_agent_refs": ["agent-a"]}},
    )
