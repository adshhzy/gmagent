from __future__ import annotations

"""Mechanical representation of one explicit, independent textual request.

These are adapter-derived TaskDelta/plan DTOs, never Observer lifecycle output.
The whole instruction is copied verbatim as the title/objective/deliverable;
no content, deadlines, participants, subtasks or other work are inferred.
"""

import hashlib
import json

from ..action_protocol.contracts import ActionPlan, ProposalVerdict
from ..domain_contracts import (
    ActionDecision, ActionProposalSet, ExecutionProposal,
    ObservedTaskDelta, SemanticObservation, StateProposal,
)
from ..task_delta_contract import TaskFieldOperation


CONTRACT = "oneshot_new_text_request.v1"


def derive_plan(request: dict, context, display: str):
    key = f"{CONTRACT}:{context.group_id}:{context.message_id}:r{context.message_revision}"
    digest = hashlib.sha256(json.dumps(
        {"key": key, "request": request, "author": context.author},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    evidence = tuple(request["evidence_message_ids"])
    delta = ObservedTaskDelta(
        intent_key=f"oneshot_{digest[:24]}", event_type="create",
        operation="propose_update", link_type="new_intent", link_id=None,
        work_relation="independent_work", task_kind="document_generation",
        required_capabilities=list(request["capability_ids"]),
        formation_signal="task_confirmed", execution_commitment="request_only",
        commitment_evidence=("explicit_start_request",),
        field_ops=[TaskFieldOperation(
            field=field, operation="set", value=value,
            evidence_message_ids=list(evidence), reason=CONTRACT,
        ) for field, value in (
            ("title", request["instruction"]),
            ("objective", request["instruction"]),
            ("deliverable", request["instruction"]),
            ("execution_owner", display),
        )],
        evidence_message_ids=list(evidence), reason_codes=[CONTRACT],
        reason_summary="固定协议的无损持久化投影；不是额外的语义判断。", confidence=1.0,
    )
    observation = SemanticObservation(message_id=context.message_id, task_deltas=(delta,))
    common = {"source_delta_indexes": (0,), "evidence_message_ids": evidence,
              "reason_code": CONTRACT, "confidence": 1.0}
    state = StateProposal(proposal_id="oneshot-form", action="form_task", **common)
    execution = ExecutionProposal(
        proposal_id="oneshot-dispatch", action="dispatch_agent",
        target_agent_refs=(request["agent_ref"],),
        required_capabilities=tuple(request["capability_ids"]),
        effect_level="internal_reversible", **common,
    )
    decision = ActionDecision(
        message_id=context.message_id,
        proposals=ActionProposalSet(state=(state,), execution=(execution,)),
    )
    plan = ActionPlan(
        action_plan_id=f"oneshot_plan_{digest[:24]}",
        message_id=context.message_id, group_id=context.group_id,
        source_message_revision=context.message_revision,
        expected_group_sequence=context.group_sequence, policy_version=CONTRACT,
        status="ACCEPT", state_actions=(state,), execution_actions=(execution,),
        verdicts=(
            ProposalVerdict(proposal_id=state.proposal_id, proposal_kind="state",
                            action="form_task", verdict="ACCEPT"),
            ProposalVerdict(proposal_id=execution.proposal_id, proposal_kind="execution",
                            action="dispatch_agent", verdict="ACCEPT", resolved_agent_refs=(display,)),
        ),
        idempotency_key=key, validation_digest=digest,
    )
    return observation, decision, plan


__all__ = ["CONTRACT", "derive_plan"]
