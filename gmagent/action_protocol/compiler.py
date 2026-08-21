from __future__ import annotations

"""Orchestrate domain compilers and seal one immutable action plan."""

import hashlib
import json

from ..domain_contracts import UnifiedMessageObservation
from .contracts import ActionPlan, ValidationContext
from .execution_compiler import compile_execution_actions
from .interaction_compiler import compile_interaction
from .state_compiler import compile_state_actions
from .validators.concurrency import validate_concurrency
from .verdicts import plan_status


ACTION_POLICY_VERSION = "v6.1-action-invariants-3.0"


def compile_action_plan(
    observation: UnifiedMessageObservation,
    context: ValidationContext,
) -> ActionPlan:
    """Validate proposals and preserve each proposed action byte-for-byte."""

    concurrency = validate_concurrency(context)
    interaction_verdict, accepted_interaction = compile_interaction(
        observation,
        context,
        concurrency,
    )
    state_verdicts, accepted_state = compile_state_actions(
        observation,
        context,
        concurrency,
    )
    execution_verdicts, accepted_execution = compile_execution_actions(
        observation,
        context,
        concurrency,
    )
    verdicts = [interaction_verdict, *state_verdicts, *execution_verdicts]
    status = plan_status(verdicts)
    digest_input = {
        "message_id": context.message_id,
        "message_revision": context.message_revision,
        "group_sequence": context.group_sequence,
        "observation": observation.model_dump(mode="json"),
        "verdicts": [item.model_dump(mode="json") for item in verdicts],
        "policy_version": ACTION_POLICY_VERSION,
    }
    encoded = json.dumps(
        digest_input,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return ActionPlan(
        action_plan_id=f"action_plan_{digest[:24]}",
        message_id=context.message_id,
        group_id=context.group_id,
        source_message_revision=context.message_revision,
        expected_group_sequence=context.group_sequence,
        policy_version=ACTION_POLICY_VERSION,
        status=status,
        interaction=accepted_interaction,
        state_actions=tuple(accepted_state),
        execution_actions=tuple(accepted_execution),
        verdicts=tuple(verdicts),
        idempotency_key=(
            f"{context.group_id}:{context.message_id}:"
            f"r{context.message_revision}:{digest[:20]}"
        ),
        validation_digest=digest,
    )
__all__ = ["ACTION_POLICY_VERSION", "compile_action_plan"]
