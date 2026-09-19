from __future__ import annotations

"""Atomic V6 effect boundary consuming only a validated ActionPlan."""

from typing import Any

from ..action_protocol.contracts import ActionPlan
from ..domain_contracts import ActionDecision, UnifiedMessageObservation
from ..schema import ChatMessage, IntentResult
from .call_observability import record_llm_call
from .decision_projection import (
    apply_compatibility_decision,
    effective_outcome,
    record_decision,
)
from .agent_task_projector import project_agent_tasks
from .lifecycle_projector import project_state_actions
from .state_store import RuntimeStateStore


def execute_action_plan(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    compatibility_result: IntentResult,
    plan: ActionPlan,
    meta: dict[str, Any],
    *,
    decision: ActionDecision | None = None,
) -> dict[str, Any]:
    effective_decision = decision or ActionDecision(
        message_id=observation.message_id,
        participation=observation.participation,
        proposals=observation.proposals,
    )
    if plan.idempotency_key in store.consumed_action_plan_keys:
        llm_proposal = effective_decision.proposals.model_dump(mode="json")
        validated_plan = plan.model_dump(mode="json")
        return {
            "duplicate": True,
            "llmProposal": llm_proposal,
            "llm_proposal": llm_proposal,
            "validatedPlan": validated_plan,
            "validated_plan": validated_plan,
            "actionPlan": validated_plan,
            "action_plan": validated_plan,
            "mergeActions": [],
            "merge_actions": [],
            "agentTasks": [],
            "agent_tasks": [],
        }
    before = store.snapshot()
    try:
        from ..execution_control.projection import bind_controls, bind_replacements
        controls = bind_controls(store, message, plan)
        merge_actions = (
            []
            if plan.status in {"STALE", "REJECT"}
            else project_state_actions(
                store,
                message,
                observation,
                plan,
            )
        )
        agent_tasks = (
            []
            if plan.status in {"STALE", "REJECT"}
            else project_agent_tasks(
                store,
                message,
                observation,
                plan,
                merge_actions,
            )
        )
        bind_replacements(agent_tasks, controls)
        decision = record_decision(
            store, message, observation, plan, agent_tasks,
            action_decision=effective_decision,
        )
        outcome = effective_outcome(
            plan,
            merge_actions,
            agent_tasks,
            decision,
        )
        # Keep the public V2 compatibility projection aligned with the
        # validated V6 plan before persisting observability.  The evaluator,
        # Web UI and historical-report readers consume ``intent_result`` from
        # the call record; persisting the pre-decision object made V6 calls
        # indistinguishable from an empty/legacy response.
        apply_compatibility_decision(compatibility_result, decision)
        call = record_llm_call(
            store,
            message,
            observation,
            compatibility_result,
            plan,
            meta,
            merge_actions,
            agent_tasks,
            decision,
            outcome,
            action_decision=effective_decision,
        )
        store.action_plans.append(plan.model_dump(mode="json"))
        store.action_plans[:] = store.action_plans[-500:]
        store.consumed_action_plan_keys.add(plan.idempotency_key)
    except Exception:
        store.restore(before)
        raise
    llm_proposal = effective_decision.proposals.model_dump(mode="json")
    validated_plan = plan.model_dump(mode="json")
    return {
        "mergeActions": merge_actions,
        "merge_actions": merge_actions,
        "goalActions": [],
        "goal_actions": [],
        "agentTask": agent_tasks[0] if agent_tasks else None,
        "agent_task": agent_tasks[0] if agent_tasks else None,
        "agentTasks": agent_tasks,
        "agent_tasks": agent_tasks,
        "decision": decision,
        "llmProposal": llm_proposal,
        "llm_proposal": llm_proposal,
        "validatedPlan": validated_plan,
        "validated_plan": validated_plan,
        "effectiveOutcome": outcome.model_dump(mode="json"),
        "effective_outcome": outcome.model_dump(mode="json"),
        "llmCall": call,
        "llm_call": call,
        "actionPlan": validated_plan,
        "action_plan": validated_plan,
    }


__all__ = ["execute_action_plan"]
