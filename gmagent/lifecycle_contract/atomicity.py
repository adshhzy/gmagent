"""Atomic validation of an acknowledgement and its typed lifecycle effects."""
from ..action_protocol.contracts import Violation
from .facts import lifecycle_action_scope
from .receipt_contract import accompanies_dispatch


ATOMIC_REJECTION = "LIFECYCLE_ACK_DEPENDENCY_REJECTED"


def reject_incomplete_lifecycle_action(observation, decision, context, verdicts):
    """Return rejected verdicts, never an edited semantic proposal or reply."""
    interaction = decision.proposals.interaction
    if interaction is None or interaction.action != "direct_answer":
        return None
    scope = lifecycle_action_scope(observation, {"trusted_action_facts": {
        "execution_envelopes": context.execution_envelopes,
    }})
    dispatch_receipt = accompanies_dispatch(decision)
    if scope is None and not dispatch_receipt:
        return None
    if dispatch_receipt:
        scope = {"source_work_refs": [f"{d.link_type}:{d.link_id}" for d in observation.task_deltas]}
    scoped_indexes = {
        index for index, delta in enumerate(observation.task_deltas)
        if f"{delta.link_type}:{delta.link_id}" in scope["source_work_refs"]
    }
    # Empty interaction indexes mean a message-level answer, not permission to
    # evade the effects on the lifecycle work referenced by the same message.
    referenced = set(interaction.source_delta_indexes) or scoped_indexes
    related = referenced.intersection(scoped_indexes)
    dependencies = {
        (kind, proposal.proposal_id)
        for kind, proposals in (("state", decision.proposals.state),
                                ("execution", decision.proposals.execution))
        for proposal in proposals
        if related.intersection(proposal.source_delta_indexes)
    }
    failed = [item for item in verdicts
              if (dispatch_receipt or (item.proposal_kind, item.proposal_id) in dependencies)
              and item.verdict != "ACCEPT"]
    if not failed:
        return None
    dependency_ids = [item.proposal_id for item in failed]
    return [item.model_copy(update={
        "verdict": "STALE" if item.verdict == "STALE" else "REJECT",
        "violations": (*item.violations, Violation(
            code=ATOMIC_REJECTION, path="action_plan",
            message="生命周期回复依赖的状态或执行操作未获准，整案不得产生外部效应。",
            details={"contract_version": "i12-atomic-1", "local_verdict": item.verdict,
                     "failed_dependency_proposal_ids": dependency_ids},
        )),
    }) for item in verdicts]


def is_atomic_lifecycle_rejection(plan):
    return any(issue.code in {ATOMIC_REJECTION, 'EXECUTION_CONTROL_ATOMIC_REJECTED'}
               for item in plan.verdicts for issue in item.violations)


__all__ = ["ATOMIC_REJECTION", "is_atomic_lifecycle_rejection", "reject_incomplete_lifecycle_action"]
