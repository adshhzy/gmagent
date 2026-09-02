from __future__ import annotations

"""Fact-only collaboration context for the V6 action models.

The projection deliberately contains no action recommendation. It highlights
typed observation and runtime facts that otherwise get buried inside the full
TaskDelta payload, leaving the LLM responsible for whether and how to act.
"""

from typing import Any

from ..domain_contracts.commitment_evidence import commitment_evidence
from .action_execution_coverage import (
    has_execution_coverage,
    has_structured_human_executor,
)
from .active_execution_facts import execution_refs_for_delta
from .contracts import SemanticObservation
from .exclusive_change_facts import project_exclusive_changes


def build_collaboration_context(
    observation: SemanticObservation,
    work_items: list[dict[str, Any]],
    trusted_runtime_facts: dict[str, Any],
    group_directory: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    linked = _linked_work_items(observation, work_items)
    coverage_payload = {
        "work_items": work_items,
        "group_directory": group_directory or [],
        "trusted_action_facts": trusted_runtime_facts,
    }
    active_refs = {
        str(item)
        for item in trusted_runtime_facts.get("active_execution_work_refs") or []
    }
    return {
        "semantic_coordination_signals": {
            "reference_resolution": observation.reference_resolution,
            "human_followup_state": observation.human_followup_state,
        },
        "message_signals": [
            {
                "act_type": item.act_type,
                "semantic_kind": item.semantic_kind,
                "requested_service": item.requested_service,
                "durability": item.durability,
                "confidence": item.confidence,
            }
            for item in observation.message_acts
        ],
        "work_milestones": [
            {
                "delta_index": index,
                "intent_key": delta.intent_key,
                "event_type": delta.event_type,
                "formation_signal": delta.formation_signal,
                "execution_commitment": delta.execution_commitment,
                "commitment_evidence": sorted(commitment_evidence(delta)),
                "delivery_coverage": delta.delivery_coverage,
                "link_type": delta.link_type,
                "link_id": delta.link_id,
                "changed_fields": list(dict.fromkeys(
                    operation.field for operation in delta.field_ops
                )),
                "has_user_execution_plan": delta.user_execution_plan is not None,
            }
            for index, delta in enumerate(observation.task_deltas)
        ],
        "linked_work_facts": [
            {
                key: item.get(key)
                for key in (
                    "type", "id", "title", "status", "owner",
                    "accountable_owner", "execution_owner", "deadline",
                    "has_unresolved_conflicts", "conflicts",
                )
                if item.get(key) not in (None, "", [], {})
            }
            for item in linked
        ],
        "coverage_facts": {
            "linked_execution_owner_present": any(
                item.get("execution_owner") for item in linked
            ),
            "current_block_has_committed_resolver": any(
                delta.event_type == "block"
                and delta.execution_commitment == "proposer_commitment"
                for delta in observation.task_deltas
            ),
            "current_message_only_reports_uncovered_block": any(
                delta.event_type == "block"
                and delta.execution_commitment
                not in {"proposer_commitment", "agent_handoff"}
                for delta in observation.task_deltas
            ),
        },
        "execution_coverage_by_delta": [
            {
                "delta_index": index,
                "structured_execution_coverage": has_execution_coverage(
                    index, observation, coverage_payload,
                ),
                "structured_human_executor_present": (
                    has_structured_human_executor(
                        index, observation, coverage_payload,
                    )
                ),
                "proposer_committed": (
                    delta.execution_commitment == "proposer_commitment"
                ),
                "active_agent_execution": bool(
                    execution_refs_for_delta(delta).intersection(active_refs)
                ),
                "semantic_delivery_coverage": delta.delivery_coverage,
            }
            for index, delta in enumerate(observation.task_deltas)
        ],
        "current_exclusive_changes": project_exclusive_changes(
            observation, work_items,
        ),
        "authority_facts": {
            key: trusted_runtime_facts.get(key)
            for key in (
                "actor_has_decision_authority",
                "actor_owned_work_refs",
                "explicit_agent_refs",
                "gm_explicitly_addressed",
                "formation_policy",
            )
        } | {
            "approver_claim_without_directory_authority": bool(
                not trusted_runtime_facts.get("actor_has_decision_authority")
                and any(
                    delta.execution_commitment == "approver_confirmation"
                    for delta in observation.task_deltas
                )
            ),
        },
    }


def _linked_work_items(
    observation: SemanticObservation,
    work_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    refs = {
        (delta.link_type, str(delta.link_id))
        for delta in observation.task_deltas
        if delta.link_type in {"candidate", "task"} and delta.link_id
    }
    # A conversational question or status update can reference durable work
    # without mutating it.  In that case the semantic layer correctly emits a
    # ContextLink but no TaskDelta.  Keep that work visible to the action
    # model so it can see an existing execution owner and avoid a redundant
    # clarification or dispatch.  This is retrieval, not an action rule.
    refs.update({
        (link.link_type, str(link.link_id))
        for link in observation.context_links
        if link.link_type in {"candidate", "task"} and link.link_id
    })
    if not refs:
        return []
    return [
        item
        for item in work_items
        if (str(item.get("type")), str(item.get("id"))) in refs
    ][:3]


__all__ = [
    "build_collaboration_context",
]
