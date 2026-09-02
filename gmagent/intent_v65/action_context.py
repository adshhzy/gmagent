from __future__ import annotations

"""Compact, shared context projections for V6 action calls."""

from typing import Any

from ..action_protocol.contracts import ValidationContext
from ..action_protocol.helpers import (
    actor_member,
    actor_owns_work,
    has_decision_authority,
    work_index,
)
from ..intent_shared.directory_projection import project_directory
from ..domain_contracts import SemanticObservation


def compact_group_directory(
    group_members: list[dict[str, Any]],
    *,
    current_actor_refs: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    return project_directory(
        group_members,
        author_refs=current_actor_refs,
        max_agents=12,
        max_other_humans=4,
    )


def semantic_observation_payload(
    observation: SemanticObservation,
) -> dict[str, Any]:
    return {
        "message_id": observation.message_id,
        "execution_followup": observation.execution_followup,
        "reference_resolution": observation.reference_resolution,
        "human_followup_state": observation.human_followup_state,
        "message_acts": [
            item.model_dump(mode="json") for item in observation.message_acts
        ],
        "task_deltas": [
            item.model_dump(
                mode="json",
                exclude={
                    "execution_triggers", "execution_trigger",
                    "execution_directive", "task_fact_authority",
                },
            )
            for item in observation.task_deltas
        ],
        "context_links": [
            item.model_dump(mode="json") for item in observation.context_links
        ],
        "native_task_contracts": [
            item.model_dump(mode="json")
            for item in observation.native_task_contracts
        ],
    }


def trusted_action_facts(context: ValidationContext) -> dict[str, Any]:
    """Project closed runtime facts needed by the action LLM.

    These values come from the IM envelope and group directory, not from
    natural-language interpretation.  Supplying them explicitly prevents the
    action model from mistaking an automatic *formation* policy for actor
    authority or from guessing who owns an existing work item.
    """

    member = actor_member(context.group_members, context.author)
    owned_work_refs = [
        ref
        for ref, work in work_index(context.work_items).items()
        if actor_owns_work(member, work)
    ]
    reply = context.reply_eligibility
    return {
        "actor_has_decision_authority": has_decision_authority(member),
        "actor_owned_work_refs": owned_work_refs,
        "active_execution_work_refs": list(
            context.active_execution_work_refs
        ),
        "refreshable_execution_work_refs": list(
            context.refreshable_execution_work_refs
        ),
        "execution_envelopes": [
            dict(item) for item in context.execution_envelopes
        ],
        "explicit_agent_refs": list(context.explicit_agent_refs),
        "gm_explicitly_addressed": reply.gm_explicitly_addressed,
        "explicit_human_refs": list(reply.explicit_human_refs),
        "reply_target_author_type": reply.reply_target_author_type,
        "formation_policy": context.formation_policy,
    }


def compact_work_items(
    work_items: list[dict[str, Any]],
    observation: SemanticObservation | None = None,
) -> list[dict[str, Any]]:
    """Expose only work referenced by the immutable current observation."""

    fields = (
        "type", "id", "title", "task_kind", "required_capabilities",
        "status", "owner", "accountable_owner", "execution_owner",
        "participants", "reviewers", "approvers", "delivery_recipients",
        "deadline", "objective", "deliverable", "scope",
        "inputs", "constraints", "dependencies", "risks",
        "acceptance_criteria", "has_unresolved_conflicts", "conflicts",
        "created_by", "source_candidate_id", "evidence_message_ids",
        "work_intent_id", "canonical_work_id",
        "native_contract",
    )
    refs = {
        (delta.link_type, str(delta.link_id))
        for delta in (observation.task_deltas if observation is not None else [])
        if delta.link_type in {"candidate", "task"} and delta.link_id
    }
    if observation is not None:
        refs.update({
            (link.link_type, str(link.link_id))
            for link in observation.context_links
            if link.link_type in {"candidate", "task"} and link.link_id
        })
    selected = [
        item for item in work_items
        if not refs or (str(item.get("type")), str(item.get("id"))) in refs
    ][:3]
    return [
        {
            key: _compact_work_value(key, item.get(key))
            for key in fields
            if key in item
        }
        for item in selected
    ]


def compact_recent_messages(
    recent_messages: list[dict[str, Any]],
    *,
    limit: int = 4,
) -> list[dict[str, Any]]:
    fields = (
        "id", "author", "authorId", "author_id", "authorType",
        "author_type", "text", "timestamp", "mentions", "replyToMessageId",
        "reply_to_message_id",
    )
    return [
        {
            key: (
                str(item.get(key) or "")[:420]
                if key == "text" else item.get(key)
            )
            for key in fields
            if key in item and item.get(key) not in (None, "", [], {})
        }
        for item in recent_messages[-limit:]
        if isinstance(item, dict)
    ]


def compact_recent_interventions(
    decisions: list[dict[str, Any]],
    *,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Expose recent visible or Agent-execution actions to avoid repetition.

    This is retrieval-only context.  It neither suppresses nor manufactures
    an action; the action model decides whether new facts justify speaking
    again.
    """

    consequential = [
        item for item in decisions
        if isinstance(item, dict)
        and (
            str(item.get("external_action") or "none") != "none"
            or str(item.get("action") or "") == "execute_agent"
            or bool(item.get("agent_task_ids"))
        )
    ]
    fields = (
        "message_id", "action", "external_action", "message_draft",
        "execution_kind", "suggested_target_agents", "source_work_refs",
        "agent_task_ids",
    )
    return [
        _compact_intervention(item, fields)
        for item in consequential[-limit:]
    ]


def _compact_intervention(item: dict[str, Any], fields: tuple[str, ...]) -> dict:
    value = {
            key: (
                str(item.get(key) or "")[:420]
                if key == "message_draft" else item.get(key)
            )
            for key in fields
            if item.get(key) not in (None, "", [], {})
        }
    participation = item.get("participation")
    if isinstance(participation, dict) and participation.get("basis"):
        value["participation_basis"] = participation["basis"]
        preferred = participation.get("preferred_actions") or []
        interaction_actions = {
            "direct_answer", "ask_clarification", "notify_coordination",
            "risk_reminder", "suggest_agent_task",
        }
        if preferred and preferred[0] in interaction_actions:
            value["interaction_action"] = preferred[0]
    return value


def _compact_work_value(key: str, value: Any) -> Any:
    if isinstance(value, list):
        limit = 8 if key in {"constraints", "acceptance_criteria"} else 5
        return [str(item)[:280] for item in value[:limit]]
    if isinstance(value, str):
        return value[:500]
    return value


__all__ = [
    "compact_group_directory",
    "compact_recent_messages",
    "compact_recent_interventions",
    "compact_work_items",
    "semantic_observation_payload",
    "trusted_action_facts",
]
