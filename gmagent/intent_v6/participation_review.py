from __future__ import annotations

"""Independent LLM review for selected high-consequence participation."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .action_envelope import (
    ActionDecisionEnvelope,
    mock_action_envelope,
    parse_action_envelope_data,
)
from .action_grounding import action_evidence_ids, validate_action_grounding
from .contracts import ACTION_ENVELOPE_SCHEMA, UnifiedMessageObservationV6
from .omission_review_prompt import PARTICIPATION_REVIEW_INSTRUCTIONS
from .review_gate import needs_participation_review


PARTICIPATION_REVIEW_SCHEMA: dict[str, Any] = ACTION_ENVELOPE_SCHEMA


async def review_participation(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
    *,
    model: str,
    force_mock: bool,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    def parse(raw: str) -> ActionDecisionEnvelope:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        result = parse_action_envelope_data(json.loads(text))
        if result.message_id != observation.message_id:
            raise ValueError("participation_review_message_id_mismatch")
        validate_action_grounding(
            result,
            observation,
            allowed_evidence_message_ids=action_evidence_ids(payload),
            recent_interventions=payload.get("recent_interventions") or [],
            action_payload=payload,
        )
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=PARTICIPATION_REVIEW_INSTRUCTIONS,
        output_name="gm_agent_participation_review_v6",
        output_schema=PARTICIPATION_REVIEW_SCHEMA,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: mock_action_envelope(
            observation.message_id,
            observation.participation,
            observation.proposals,
        ),
        tool_description="Review one high-consequence GM participation decision.",
        retry_limit=1,
        retry_structured_output=True,
    )
    meta["intervention_disposition"] = result.intervention_disposition
    meta["action_decision_contract_version"] = "6.1"
    return result, meta


__all__ = [
    "PARTICIPATION_REVIEW_INSTRUCTIONS",
    "PARTICIPATION_REVIEW_SCHEMA",
    "needs_participation_review",
    "review_participation",
]
