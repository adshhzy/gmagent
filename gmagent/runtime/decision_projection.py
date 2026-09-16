from __future__ import annotations

"""Project a validated plan into public decision/effective-outcome views."""

import copy
from typing import Any

from ..action_protocol.contracts import ActionOutcome, ActionPlan
from ..domain_contracts import ActionDecision, UnifiedMessageObservation
from ..domain_contracts.work_lineage import canonical_work_ref
from ..lifecycle_contract.history_refs import query_context_work_refs
from ..schema import ChatMessage, IntentResult
from .work_ref_projection import agent_task_work_refs
from .state_store import RuntimeStateStore, new_id, now_iso


_INTERACTION_TO_COMPAT = {
    "direct_answer": ("direct_answer", "group_message", "observe"),
    "ask_clarification": ("ask_clarification", "group_message", "clarify"),
    "request_authorization": (
        "request_authorization", "group_message", "request_approval"
    ),
    "notify_coordination": ("group_sync", "group_message", "sync"),
    "risk_reminder": ("risk_reminder", "group_message", "remind"),
    "suggest_agent_task": (
        "suggest_agent_task", "suggest_agent", "suggest_agent"
    ),
    "propose_execution_plan": (
        "propose_execution_plan", "group_message", "propose_execution_plan"
    ),
}


def record_decision(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    plan: ActionPlan,
    agent_tasks: list[dict[str, Any]],
    *,
    action_decision: ActionDecision | None = None,
) -> ActionOutcome:
    semantic_decision = action_decision or ActionDecision(
        message_id=observation.message_id,
        participation=observation.participation,
        proposals=observation.proposals,
    )
    proposal = plan.interaction
    interaction_verdict = next(
        (
            item for item in plan.verdicts
            if item.proposal_kind == "interaction"
        ),
        None,
    )
    if proposal is not None:
        action, external, policy = _INTERACTION_TO_COMPAT[proposal.action]
        draft = proposal.message_draft
        target_scope = proposal.target_scope
        confidence = proposal.confidence
        reason_codes = [proposal.reason_code]
        suggested_agents = list(
            interaction_verdict.resolved_agent_refs
            if interaction_verdict is not None
            and proposal.action in {
                "suggest_agent_task", "propose_execution_plan",
            }
            else ()
        )
    else:
        action, external, policy = "silence", "none", "ignore"
        draft = None
        target_scope = "agent_only"
        confidence = 1.0
        reason_codes = [
            (
                "v6_deliberate_defer"
                if semantic_decision.participation.necessity in {
                    "required", "beneficial"
                }
                else "v6_no_added_value"
            )
            if interaction_verdict is not None
            and interaction_verdict.action == "silence"
            and interaction_verdict.verdict == "ACCEPT"
            else "proposal_validation_blocked"
        ]
        suggested_agents = []

    llm_action = action
    llm_external = external
    llm_policy = policy
    execution_actions = {item.action for item in plan.execution_actions}
    source_delta_indexes = _plan_source_delta_indexes(plan)
    if "stop_execution" in execution_actions and not agent_tasks:
        # stop_execution has no AgentTask envelope of its own. Preserve any
        # LLM-authored acknowledgement draft while projecting the validated
        # lifecycle effect as the public action instead of misreporting it as
        # silence/direct_answer.
        action, external, policy = (
            "stop_execution", "group_message", "stop_execution"
        )
        reason_codes.append("v6_validated_execution_stop")
    elif agent_tasks and llm_action == "silence":
        action, external, policy = (
            ("execute_agent", "none", "dispatch_agent")
            if execution_actions == {"invoke_agent"}
            else ("create_agent_task", "dispatch_agent", "dispatch_agent")
        )
        reason_codes.append("v6_validated_execution")
    decision = {
        "id": new_id("decision"),
        "at": now_iso(),
        "message_id": message.id,
        "action": action,
        "llm_action": llm_action,
        "effective_action": action,
        "external_action": external,
        "llm_external_action": llm_external,
        "effective_external_action": external,
        "internal_policy": policy,
        "llm_internal_policy": llm_policy,
        "effective_internal_policy": policy,
        "state_effect": "commit_task" if plan.state_actions else "none",
        "should_speak": bool(draft and target_scope != "agent_only"),
        "target_scope": target_scope,
        "message_draft": draft,
        "reason": "V6 LLM proposal validated by finite system invariants.",
        "reason_codes": reason_codes,
        "confidence": confidence,
        "source": "v6_effective_outcome",
        "decision_projection": "effective_outcome_compatibility",
        "llm_proposal_unchanged": True,
        "action_plan_id": plan.action_plan_id,
        "action_plan_status": plan.status,
        "agent_task_ids": [item.get("id") for item in agent_tasks],
        "execution_kind": (
            agent_tasks[0].get("execution_kind")
            if len(agent_tasks) == 1 else None
        ),
        "suggested_target_agent": (
            suggested_agents[0] if len(suggested_agents) == 1 else None
        ),
        "suggested_target_agents": suggested_agents,
        "source_work_refs": list(dict.fromkeys([
            *_source_work_refs(store, observation, source_delta_indexes),
            *agent_task_work_refs(store, agent_tasks),
        ])),
        "participation": semantic_decision.participation.model_dump(mode="json"),
        "work_readiness": [
            item.model_dump(mode="json")
            for item in semantic_decision.work_readiness
        ],
        "semantic_purpose": (
            proposal.action
            if proposal is not None
            and proposal.action in {
                "request_authorization", "propose_execution_plan",
            }
            else None
        ),
    }
    store._push_decision(decision)
    return decision


def _plan_source_delta_indexes(plan: ActionPlan) -> tuple[int, ...]:
    """Project lineage from every accepted effect, including quiet dispatches."""

    indexes: list[int] = []
    if plan.interaction is not None:
        indexes.extend(plan.interaction.source_delta_indexes)
    for item in (*plan.state_actions, *plan.execution_actions):
        indexes.extend(item.source_delta_indexes)
    return tuple(dict.fromkeys(indexes))


def _source_work_refs(
    store: RuntimeStateStore,
    observation: UnifiedMessageObservation,
    indexes: tuple[int, ...],
) -> list[str]:
    work_items = [
        *({"type": "task", **item} for item in store.tasks.values()),
        *({"type": "candidate", **item} for item in store.candidates),
        *({"type": "goal", **item} for item in store.goal_tracks),
    ]
    refs: list[str] = query_context_work_refs(observation, work_items)
    for index in indexes:
        delta = observation.task_deltas[index]
        refs.append(canonical_work_ref(
            work_items,
            link_type=delta.link_type,
            link_id=delta.link_id,
            intent_key=delta.intent_key,
        ))
    return list(dict.fromkeys(refs))


def effective_outcome(
    plan: ActionPlan,
    merge_actions: list[dict[str, Any]],
    agent_tasks: list[dict[str, Any]],
    decision: dict[str, Any],
) -> ActionOutcome:
    """Describe applied effects without presenting them as an LLM rewrite."""

    return ActionOutcome(
        action_plan_id=plan.action_plan_id,
        plan_status=plan.status,
        compatibility_action=decision.get("effective_action"),
        visible_interaction=(
            {
                "action": plan.interaction.action,
                "message_draft": plan.interaction.message_draft,
                "target_scope": plan.interaction.target_scope,
            }
            if plan.interaction is not None else None
        ),
        participation=copy.deepcopy(decision.get("participation") or {}),
        state_effects=tuple(copy.deepcopy(merge_actions)),
        execution_effects=tuple(copy.deepcopy(agent_tasks)),
    )


def apply_compatibility_decision(
    result: IntentResult,
    decision: dict[str, Any],
) -> None:
    result.gm_agent_decision.action = decision["action"]
    result.gm_agent_decision.external_action = decision["external_action"]
    result.gm_agent_decision.internal_policy = decision["internal_policy"]
    result.gm_agent_decision.state_effect = decision["state_effect"]
    result.gm_agent_decision.target_scope = decision["target_scope"]
    result.gm_agent_decision.message_draft = decision["message_draft"]
    result.gm_agent_decision.reason = decision["reason"]
    result.gm_agent_decision.reason_codes = decision["reason_codes"]
    result.gm_agent_decision.confidence = decision["confidence"]
    result.should_gm_agent_speak = decision["should_speak"]


__all__ = [
    "apply_compatibility_decision",
    "effective_outcome",
    "record_decision",
]
