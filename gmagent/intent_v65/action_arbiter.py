from __future__ import annotations

"""Single LLM authority for GM participation and outward action semantics."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from .action_context import (
    compact_group_directory,
    compact_recent_interventions,
    compact_recent_messages,
    compact_work_items,
    semantic_observation_payload,
)
from .action_envelope import (
    ActionDecisionEnvelope,
    mock_action_envelope,
    parse_action_envelope_data,
)
from .action_arbitration_gate import needs_action_arbitration
from .action_decision_validation import validate_action_decision
from .action_grounding import action_evidence_ids
from .action_retry_context import with_action_retry_context
from .collaboration_context import build_collaboration_context
from .contracts import (
    ACTION_ENVELOPE_SCHEMA,
    ActionProposalSet,
    ParticipationAssessment,
    SemanticObservation,
)
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V65_INSTRUCTIONS
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from .action_schema_scope import scoped_action_schema
from .action_wire_v69 import project_sparse_action, scoped_sparse_action_schema
from .action_wire_normalizer import normalize_action_wire_shape
from .output_budget import action_output_budget
from .schema_validation import validate_schema_data
from .wire_version import action_wire_version


ActionArbiterDecision = ActionDecisionEnvelope
ACTION_ARBITER_SCHEMA: dict[str, Any] = ACTION_ENVELOPE_SCHEMA
# Kept only as an import-compatible name.  The V6.5 prompt is the sole active
# Action Arbiter instruction set.
ACTION_ARBITER_INSTRUCTIONS = ACTION_ARBITER_V65_INSTRUCTIONS
action_arbiter_schema = scoped_action_schema


async def arbitrate_action(
    payload: dict[str, Any],
    observation: SemanticObservation,
    *,
    model: str,
    force_mock: bool,
) -> tuple[ActionDecisionEnvelope, dict[str, Any]]:
    """Return the one semantic action decision used by the runtime."""

    wire_version = action_wire_version()
    output_schema = (
        scoped_sparse_action_schema(observation, payload)
        if wire_version == "6.9"
        else scoped_action_schema(observation, payload)
    )
    instructions = (
        ACTION_ARBITER_V69_INSTRUCTIONS
        if wire_version == "6.9" else ACTION_ARBITER_V65_INSTRUCTIONS
    )

    def parse(raw: str) -> ActionDecisionEnvelope:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = normalize_action_wire_shape(json.loads(text))
        validate_schema_data(
            data, output_schema, error_prefix="action_provider_schema_mismatch",
        )
        result = (
            project_sparse_action(data, observation)
            if wire_version == "6.9"
            else parse_action_envelope_data(data)
        )
        if result.message_id != observation.message_id:
            raise ValueError("action_arbiter_message_id_mismatch")
        validate_action_decision(
            result,
            observation,
            payload,
            allowed_evidence_message_ids=action_evidence_ids(payload),
        )
        return result

    result, meta = await run_structured_skill(
        payload,
        instructions=instructions,
        output_name=(
            "gm_agent_action_arbiter_v69"
            if wire_version == "6.9" else "gm_agent_action_arbiter_v65"
        ),
        output_schema=output_schema,
        parse_output=parse,
        model=model,
        force_mock=force_mock,
        mock_factory=lambda _payload: mock_action_envelope(
            observation.message_id,
            getattr(observation, "participation", ParticipationAssessment()),
            getattr(observation, "proposals", ActionProposalSet()),
        ),
        tool_description="Choose one GM participation and action outcome.",
        # Cross-field action invariants carry focused validator feedback.  A
        # second bounded correction prevents a valid start request from
        # degrading to the empty safe envelope after two identical mistakes.
        retry_limit=2,
        retry_structured_output=True,
        retry_payload_builder=lambda base, error, attempt: (
            with_action_retry_context(
                base, error, attempt, output_schema=output_schema,
            )
        ),
        max_output_tokens=(
            action_output_budget(payload) if wire_version == "6.9" else None
        ),
    )
    meta["intervention_disposition"] = result.intervention_disposition
    meta["action_decision_contract_version"] = "6.5"
    meta["action_wire_version"] = wire_version
    meta["domain_contract_version"] = "6.5"
    meta["action_authority"] = "single_action_arbiter"
    meta["prompt_budget"] = {
        "static_instruction_chars": len(instructions),
        "dynamic_payload_chars": len(json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )),
        "work_item_count": len(payload.get("work_items") or []),
        "recent_message_count": len(payload.get("recent_messages") or []),
        "recent_intervention_count": len(
            payload.get("recent_interventions") or []
        ),
        "group_directory_count": len(payload.get("group_directory") or []),
        "open_obligation_count": len(
            payload.get("open_participation_obligations") or []
        ),
        "output_token_budget": (
            action_output_budget(payload) if wire_version == "6.9" else None
        ),
    }
    return result, meta


def build_action_arbiter_payload(
    message: Any,
    observation: SemanticObservation,
    recent_messages: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    formation_policy: str,
    trusted_runtime_facts: dict[str, Any] | None = None,
    recent_interventions: list[dict[str, Any]] | None = None,
    open_obligations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "current_message": message.model_dump(by_alias=True),
        "recent_messages": compact_recent_messages(recent_messages),
        "recent_interventions": compact_recent_interventions(
            recent_interventions or []
        ),
        "open_participation_obligations": [
            {
                key: item.get(key)
                for key in (
                    "id", "kind", "work_intent_id", "topic",
                    "acceptable_actions", "evidence_message_ids",
                )
                if item.get(key) not in (None, "", [], {})
            }
            for item in (open_obligations or [])[-6:]
            if item.get("status") == "open"
        ],
        "group_directory": compact_group_directory(
            group_members,
            current_actor_refs=tuple(filter(None, (
                getattr(message, "author", None),
                getattr(message, "author_id", None),
            ))),
        ),
        "work_items": compact_work_items(work_items, observation),
        "policy_context": {"formation_policy": formation_policy},
        "trusted_action_facts": trusted_runtime_facts or {},
        "collaboration_context": build_collaboration_context(
            observation, work_items, trusted_runtime_facts or {},
        ),
        "semantic_observation": semantic_observation_payload(observation),
    }


__all__ = [
    "ACTION_ARBITER_V65_INSTRUCTIONS",
    "ACTION_ARBITER_INSTRUCTIONS",
    "ACTION_ARBITER_SCHEMA",
    "ActionArbiterDecision",
    "action_arbiter_schema",
    "arbitrate_action",
    "build_action_arbiter_payload",
    "needs_action_arbitration",
]
