from __future__ import annotations

"""Single LLM authority for GM participation and outward action semantics."""

import json
from typing import Any

from ..openai_compatible_chat import normalize_json_output
from ..structured_llm import run_structured_skill
from ..structured_output_normalizer import repair_common_structured_json_syntax
from ..protocol_compat.journal import invoke_with_compatibility
from .action_envelope import (
    ActionDecisionEnvelope,
    mock_action_envelope,
    parse_action_envelope_data,
)
from .action_arbitration_gate import needs_action_arbitration
from .action_decision_validation import validate_action_decision
from .action_grounding import action_evidence_ids
from .action_provider_payload_v691 import compact_action_provider_payload
from .action_payload_builder import build_action_arbiter_payload
from .action_retry_context import with_action_retry_context
from .contracts import (
    ACTION_ENVELOPE_SCHEMA,
    ActionProposalSet,
    ParticipationAssessment,
    SemanticObservation,
)
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V65_INSTRUCTIONS
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V69_INSTRUCTIONS
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V693_INSTRUCTIONS
from .action_arbiter_prompt_v65 import ACTION_ARBITER_V694_INSTRUCTIONS
from .action_audit_wire_v694 import (
    audit_sparse_action_schema, materialize_action_audit,
)
from .action_schema_scope import scoped_action_schema
from .action_wire_v69 import project_sparse_action, scoped_sparse_action_schema
from .action_wire_codec_v693 import (
    compact_action_schema,
    decode_compact_action_output,
)
from .action_wire_normalizer import normalize_action_wire_shape
from .output_budget import action_output_budget
from .action_approval_schema import validate_action_wire_schema
from .wire_version import action_wire_version
from ..lifecycle_contract.prompt import lifecycle_instructions
from ..lifecycle_contract.facts import acknowledgement_delta_indexes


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
    sparse_wire = wire_version in {"6.9", "6.9.3", "6.9.4"}
    domain_output_schema = (
        scoped_sparse_action_schema(observation, payload)
        if sparse_wire else scoped_action_schema(observation, payload)
    )
    if wire_version == "6.9.3":
        output_schema = compact_action_schema(domain_output_schema)
    elif wire_version == "6.9.4":
        output_schema = audit_sparse_action_schema(domain_output_schema)
    else:
        output_schema = domain_output_schema
    instructions = {
        "6.9.4": ACTION_ARBITER_V694_INSTRUCTIONS,
        "6.9.3": ACTION_ARBITER_V693_INSTRUCTIONS,
        "6.9": ACTION_ARBITER_V69_INSTRUCTIONS,
    }.get(wire_version, ACTION_ARBITER_V65_INSTRUCTIONS)
    instructions = lifecycle_instructions(instructions, observation, payload)
    provider_payload = (
        compact_action_provider_payload(payload)
        if sparse_wire else payload
    )

    def parse(raw: str) -> ActionDecisionEnvelope:
        try:
            text = normalize_json_output(raw)
        except (json.JSONDecodeError, ValueError):
            text = repair_common_structured_json_syntax(raw)
        data = json.loads(text)
        if wire_version == "6.9.3":
            data = decode_compact_action_output(data)
        elif wire_version == "6.9.4":
            data = materialize_action_audit(data)
        data = normalize_action_wire_shape(
            data,
            task_delta_count=len(observation.task_deltas),
        )
        validate_action_wire_schema(
            data,
            domain_output_schema,
            error_prefix="action_provider_schema_mismatch",
        )
        result = (
            project_sparse_action(
                data, observation,
                acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),
            )
            if sparse_wire
            else parse_action_envelope_data(
                data, acknowledgement_delta_indexes=acknowledgement_delta_indexes(observation, payload),
            )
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

    result, meta = await invoke_with_compatibility(
        run_structured_skill, compat_kind="action", compat_delta_count=len(observation.task_deltas),
        payload=provider_payload,
        instructions=instructions,
        output_name={
            "6.9.4": "gm_agent_action_arbiter_v694",
            "6.9.3": "gm_agent_action_arbiter_v693",
            "6.9": "gm_agent_action_arbiter_v69",
        }.get(wire_version, "gm_agent_action_arbiter_v65"),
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
        retry_payload_builder=lambda _base, error, attempt: (
            compact_action_provider_payload(with_action_retry_context(
                payload, error, attempt, output_schema=domain_output_schema,
            ))
            if sparse_wire
            else with_action_retry_context(
                payload, error, attempt, output_schema=output_schema,
            )
        ),
        max_output_tokens=(
            action_output_budget(payload) if sparse_wire else None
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
            provider_payload,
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
            action_output_budget(payload) if sparse_wire else None
        ),
    }
    return result, meta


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
