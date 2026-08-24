from __future__ import annotations

"""Veto-only LLM review for rare uncertain and consequential actions."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .action_arbiter_review_prompt import ACTION_ARBITER_REVIEW_INSTRUCTIONS
from .action_envelope import ActionDecisionEnvelope, parse_action_envelope_data
from .action_grounding import action_evidence_ids, validate_action_grounding
from .contracts import ActionProposalSet, SemanticObservation
from .action_arbiter_review_contract import (
    ACTION_ARBITER_REVIEW_SCHEMA,
    ActionArbiterReview,
)


async def review_uncertain_action(
    payload: dict[str, Any],
    observation: SemanticObservation,
    decision: ActionDecisionEnvelope,
    *,
    model: str,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    def parse(raw: str) -> ActionArbiterReview:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        value = ActionArbiterReview.model_validate(json.loads(text))
        if value.message_id != observation.message_id:
            raise ValueError("action_arbiter_review_message_id_mismatch")
        return value

    critique, meta = await run_structured_skill(
        payload,
        instructions=ACTION_ARBITER_REVIEW_INSTRUCTIONS,
        output_name="gm_agent_action_arbiter_review_v6",
        output_schema=ACTION_ARBITER_REVIEW_SCHEMA,
        parse_output=parse,
        model=model,
        force_mock=False,
        mock_factory=lambda _payload: ActionArbiterReview(
            message_id=observation.message_id,
            verdict="keep",
            withdrawal=None,
        ),
        tool_description="Veto one uncertain consequential GM action.",
        retry_limit=1,
        retry_structured_output=True,
    )
    if critique.verdict == "keep":
        result = ActionDecisionEnvelope(
            message_id=observation.message_id,
            participation=decision.participation,
            work_readiness=decision.work_readiness,
            proposals=decision.proposals,
        )
    else:
        withdrawal = parse_action_envelope_data({
            "message_id": observation.message_id,
            "participation": critique.withdrawal,
            "interaction": None,
            "execution": [],
        })
        result = withdrawal.model_copy(update={
            "work_readiness": decision.work_readiness,
            "proposals": ActionProposalSet(
                interaction=None,
                state=decision.proposals.state,
                execution=(),
            ),
        })
        validate_action_grounding(
            result,
            observation,
            allowed_evidence_message_ids=action_evidence_ids(payload),
            recent_interventions=payload.get("recent_interventions") or [],
            action_payload=payload,
        )
    meta["action_arbiter_review_verdict"] = critique.verdict
    meta["intervention_disposition"] = result.intervention_disposition
    meta["action_decision_contract_version"] = "6.5"
    return result, meta


__all__ = ["review_uncertain_action"]
