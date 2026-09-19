from __future__ import annotations

"""Orchestrate domain compilers and seal one immutable action plan."""

import hashlib
import json
from ..domain_contracts import (
    ActionDecision,
    ActionProposalSet,
    UnifiedMessageObservation,
)
from .contracts import ActionPlan, ValidationContext
from .execution_compiler import compile_execution_actions
from .interaction_compiler import compile_interaction
from .state_compiler import (
    compile_state_actions,
    derive_state_proposals,
    project_state_decision,
)
from .validators.concurrency import validate_concurrency
from .verdicts import effective_plan_status
from ..lifecycle_contract.atomicity import reject_incomplete_lifecycle_action
from ..lifecycle_contract import enabled as lifecycle_contract_enabled

ACTION_POLICY_VERSION = "v6.5-single-action-authority-1.2-i11"


def compile_action_plan(
    observation: UnifiedMessageObservation,
    context: ValidationContext,
    *,
    decision: ActionDecision | UnifiedMessageObservation | None = None,
) -> ActionPlan:
    """Validate proposals and preserve each proposed action byte-for-byte."""

    legacy_mode = decision is None
    policy_version = (
        ACTION_POLICY_VERSION + "-lifecycle-i12"
        if lifecycle_contract_enabled() else ACTION_POLICY_VERSION
    )
    effective_observation = (
        _legacy_observation(observation) if legacy_mode else observation
    )
    effective_decision = decision or _legacy_decision(
        effective_observation, context
    )
    effective_decision = project_state_decision(
        effective_observation, effective_decision, context,
    )
    concurrency = validate_concurrency(context)
    interaction_verdict, accepted_interaction = compile_interaction(
        effective_observation,
        effective_decision,
        context,
        concurrency,
    )
    state_verdicts, accepted_state = compile_state_actions(
        effective_observation,
        effective_decision,
        context,
        concurrency,
    )
    execution_verdicts, accepted_execution = compile_execution_actions(
        effective_observation,
        effective_decision,
        context,
        concurrency,
    )
    verdicts = [interaction_verdict, *state_verdicts, *execution_verdicts]
    atomic_rejection = reject_incomplete_lifecycle_action(
        effective_observation, effective_decision, context, verdicts,
    )
    from ..execution_control.validation import reject_incomplete
    atomic_rejection = atomic_rejection or reject_incomplete(
        effective_observation, effective_decision, context, verdicts,
    )
    if atomic_rejection is not None:
        verdicts = atomic_rejection
        accepted_interaction, accepted_state, accepted_execution = None, [], []
    status = effective_plan_status(
        verdicts,
        interaction_action=(
            accepted_interaction.action if accepted_interaction else None
        ),
        execution_actions=(item.action for item in accepted_execution),
    )
    digest_input = {
        "message_id": context.message_id,
        "message_revision": context.message_revision,
        "group_sequence": context.group_sequence,
        "observation": observation.model_dump(mode="json"),
        "decision": effective_decision.model_dump(mode="json"),
        "verdicts": [item.model_dump(mode="json") for item in verdicts],
        "policy_version": policy_version,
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
        policy_version=policy_version,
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


def _legacy_decision(
    observation: UnifiedMessageObservation,
    context: ValidationContext,
) -> ActionDecision:
    """One compatibility boundary for stored V6.4 tests and snapshots."""

    proposals = observation.proposals
    state = proposals.state or derive_state_proposals(observation, context)
    return ActionDecision(
        message_id=observation.message_id,
        participation=observation.participation,
        work_readiness=(),
        proposals=ActionProposalSet(
            interaction=proposals.interaction,
            state=state,
            execution=proposals.execution,
        ),
    )


def _legacy_observation(
    observation: UnifiedMessageObservation,
) -> UnifiedMessageObservation:
    """Translate stored V6.4 commitment shortcuts at one compatibility edge."""

    deltas = []
    for delta in observation.task_deltas:
        if delta.commitment_evidence:
            deltas.append(delta)
            continue
        if delta.execution_directive == "permission_only":
            evidence = ("approval_only",)
        elif delta.execution_commitment == "agent_handoff":
            evidence = ("explicit_agent_handoff",)
        elif delta.execution_commitment in {
            "request_only", "approver_confirmation",
        }:
            evidence = ("explicit_start_request",)
        else:
            evidence = ()
        deltas.append(delta.model_copy(update={"commitment_evidence": evidence}))
    return observation.model_copy(update={"task_deltas": deltas})
__all__ = ["ACTION_POLICY_VERSION", "compile_action_plan"]
