from __future__ import annotations

"""Focused LLM keep/withdraw critic for costly outward interventions."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .action_envelope import ActionDecisionEnvelope, parse_action_envelope_data
from .action_grounding import action_evidence_ids, validate_action_grounding
from .contracts import UnifiedMessageObservationV6
from .intervention_critique_contract import (
    INTERVENTION_CRITIQUE_SCHEMA,
    InterventionCritique,
)
from .intervention_critic_prompt import INTERVENTION_CRITIC_INSTRUCTIONS


async def critique_intervention(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
    *,
    model: str,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    def parse(raw: str) -> InterventionCritique:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        value = InterventionCritique.model_validate(json.loads(text))
        if value.message_id != observation.message_id:
            raise ValueError("intervention_critique_message_id_mismatch")
        return value

    critique, meta = await run_structured_skill(
        payload,
        instructions=INTERVENTION_CRITIC_INSTRUCTIONS,
        output_name="gm_agent_intervention_critique_v6",
        output_schema=INTERVENTION_CRITIQUE_SCHEMA,
        parse_output=parse,
        model=model,
        force_mock=False,
        mock_factory=lambda _payload: InterventionCritique(
            message_id=observation.message_id,
            verdict="keep",
            withdrawal=None,
        ),
        tool_description="Keep or withdraw one costly GM intervention.",
        retry_limit=1,
        retry_structured_output=True,
    )
    if critique.verdict == "keep":
        result = ActionDecisionEnvelope(
            message_id=observation.message_id,
            participation=observation.participation,
            proposals=observation.proposals,
        )
    elif critique.verdict == "withdraw":
        result = parse_action_envelope_data({
            "message_id": observation.message_id,
            "participation": critique.withdrawal,
            "interaction": None,
            "execution": [],
        })
        validate_action_grounding(
            result,
            observation,
            allowed_evidence_message_ids=action_evidence_ids(payload),
            recent_interventions=payload.get("recent_interventions") or [],
            action_payload=payload,
        )
    meta["intervention_critique_verdict"] = critique.verdict
    meta["intervention_disposition"] = result.intervention_disposition
    meta["action_decision_contract_version"] = "6.1"
    return result, meta


__all__ = [
    "INTERVENTION_CRITIQUE_SCHEMA",
    "InterventionCritique",
    "critique_intervention",
]
