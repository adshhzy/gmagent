from __future__ import annotations

"""Persist V6 call diagnostics without participating in decisions."""

import copy
from typing import Any

from ..action_protocol.contracts import ActionOutcome, ActionPlan
from ..domain_contracts import ActionDecision, UnifiedMessageObservation
from ..schema import ChatMessage, IntentResult
from .semantic_diagnostics import project_semantic_diagnostics
from .state_store import RuntimeStateStore, new_id, now_iso


def record_llm_call(
    store: RuntimeStateStore,
    message: ChatMessage,
    observation: UnifiedMessageObservation,
    compatibility_result: IntentResult,
    plan: ActionPlan,
    meta: dict[str, Any],
    merge_actions: list[dict[str, Any]],
    agent_tasks: list[dict[str, Any]],
    decision: dict[str, Any],
    effective_outcome: ActionOutcome,
    *,
    action_decision: ActionDecision | None = None,
) -> dict[str, Any]:
    semantic_decision = action_decision or ActionDecision(
        message_id=observation.message_id,
        participation=observation.participation,
        proposals=observation.proposals,
    )
    usage = copy.deepcopy(meta.get("usage") or {})
    intent_result = compatibility_result.model_dump()
    initial_validation = copy.deepcopy(
        meta.get("initial_action_plan_validation")
    )
    task_changes = [
        {
            **copy.deepcopy(item),
            "task_created": bool(
                item.get("mode") == "task"
                and item.get("record_action") == "created"
            ),
        }
        for item in merge_actions
    ]
    call = {
        "id": str(meta.get("llm_call_id") or new_id("llm")),
        "at": now_iso(),
        "message_id": message.id,
        "provider": meta.get("provider"),
        "model": meta.get("model"),
        "thinking_mode": meta.get("thinking_mode"),
        "reasoning_effort": meta.get("reasoning_effort"),
        "latency_ms": meta.get("latency_ms"),
        "usage": usage,
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
        "cache_read_tokens": int(usage.get("cache_read_tokens") or 0),
        "cache_write_tokens": int(usage.get("cache_write_tokens") or 0),
        "cache_miss_tokens": int(usage.get("cache_miss_tokens") or 0),
        "cache_hit_ratio": float(usage.get("cache_hit_ratio") or 0),
        "attempts": copy.deepcopy(meta.get("attempts") or []),
        "attempt_count": (
            int(meta["attempt_count"])
            if "attempt_count" in meta
            else int(meta.get("provider_call_count") or 1)
        ),
        "retry_count": int(meta.get("retry_count") or 0),
        "callFailed": False,
        "call_failed": False,
        "semantic_contract_version": str(
            meta.get("semantic_contract_version") or "6.5"
        ),
        "action_contract_version": str(
            meta.get("action_contract_version") or "6.5"
        ),
        "pipeline": str(
            meta.get("pipeline") or "semantic_observation_plus_action_decision_v65"
        ),
        "observation": observation.model_dump(mode="json"),
        "semantic_observation": observation.model_dump(mode="json"),
        "action_decision": semantic_decision.model_dump(mode="json"),
        "llm_proposal": semantic_decision.proposals.model_dump(mode="json"),
        "intervention_disposition": meta.get("intervention_disposition"),
        "action_plan": plan.model_dump(mode="json"),
        "validated_plan": plan.model_dump(mode="json"),
        "initial_action_plan_validation": initial_validation,
        "initial_action_violation_codes": _violation_codes(
            initial_validation
        ),
        "final_action_violation_codes": _violation_codes(
            plan.model_dump(mode="json")
        ),
        "effective_outcome": (
            effective_outcome.model_dump(mode="json")
            if isinstance(effective_outcome, ActionOutcome)
            else copy.deepcopy(effective_outcome)
        ),
        "merge_actions": copy.deepcopy(merge_actions),
        "merge_modes": [str(item.get("mode") or "") for item in merge_actions],
        "task_changes": task_changes,
        "agent_task_ids": [item.get("id") for item in agent_tasks],
        "gm_action": decision.get("action"),
        "llm_action": decision.get("llm_action"),
        "effective_action": decision.get("action"),
        "external_action": decision.get("external_action"),
        "effective_external_action": decision.get("external_action"),
        "internal_policy": decision.get("internal_policy"),
        "effective_internal_policy": decision.get("internal_policy"),
        "gm_reason": decision.get("reason"),
        "gm_reason_codes": copy.deepcopy(decision.get("reason_codes") or []),
        "message_draft": decision.get("message_draft"),
        "should_speak": bool(decision.get("should_speak")),
        "intent_result": intent_result,
        "skill_result": copy.deepcopy(intent_result),
        "provider_call_count": (
            int(meta["provider_call_count"])
            if "provider_call_count" in meta else 1
        ),
        "semantic_invocation_count": int(
            meta.get("semantic_invocation_count") or 0
        ),
        "serial_fallback_count": int(meta.get("serial_fallback_count") or 0),
        "initial_valid_message_count": int(
            meta.get("initial_valid_message_count") or 0
        ),
        "initial_invalid_message_count": int(
            meta.get("initial_invalid_message_count") or 0
        ),
        "initial_invalid_error_counts": copy.deepcopy(
            meta.get("initial_invalid_error_counts") or {}
        ),
        "initial_invalid_message_observations": project_semantic_diagnostics(
            meta.get("initial_invalid_message_observations")
        ),
        "recovered_message_count": int(meta.get("recovered_message_count") or 0),
        "unresolved_message_count": int(meta.get("unresolved_message_count") or 0),
        "unresolved_error_counts": copy.deepcopy(
            meta.get("unresolved_error_counts") or {}
        ),
        "unresolved_message_observations": project_semantic_diagnostics(
            meta.get("unresolved_message_observations")
        ),
        "ignored_extraneous_message_count": int(
            meta.get("ignored_extraneous_message_count") or 0
        ),
        "action_replan_count": int(meta.get("action_replan_count") or 0),
        "action_decision_count": int(meta.get("action_decision_count") or 0),
        "action_arbiter_count": int(
            meta.get("action_arbiter_count")
            or meta.get("action_decision_count")
            or 0
        ),
        "action_replan_applied": bool(meta.get("action_replan_applied")),
        "action_review_mode": str(meta.get("action_review_mode") or "none"),
        "action_decision_meta": copy.deepcopy(meta.get("action_decision_meta")),
        "action_arbiter_meta": copy.deepcopy(meta.get("action_arbiter_meta")),
        "action_arbitration_reason": meta.get("action_arbitration_reason"),
        "action_arbiter_skip_reason": meta.get("action_arbiter_skip_reason"),
        "active_execution_work_refs": copy.deepcopy(
            meta.get("active_execution_work_refs") or []
        ),
        "prompt_budget": copy.deepcopy(meta.get("prompt_budget")),
        "context_view": copy.deepcopy(meta.get("context_view")),
        "action_revision_meta": copy.deepcopy(meta.get("action_revision_meta")),
        "task_contract_compiler_applied": bool(
            meta.get("task_contract_compiler_applied")
        ),
        "task_contract_compiler_skip_reason": meta.get(
            "task_contract_compiler_skip_reason"
        ),
        "task_contract_compiler_deferred_delta_count": int(
            meta.get("task_contract_compiler_deferred_delta_count") or 0
        ),
        "native_contract_trigger": copy.deepcopy(
            meta.get("native_contract_trigger")
        ),
        "native_contract_trigger_policy": meta.get(
            "native_contract_trigger_policy"
        ),
        "task_contract_runtime_release": meta.get(
            "task_contract_runtime_release"
        ),
        "task_contract_compiler_error": meta.get(
            "task_contract_compiler_error"
        ),
        "task_contract_compiler_meta": copy.deepcopy(
            meta.get("task_contract_compiler_meta")
        ),
        "task_contract_compilation": copy.deepcopy(
            meta.get("task_contract_compilation")
        ),
        "task_contract_ontology_version": str(
            meta.get("task_contract_ontology_version") or "1"
        ),
        "task_contract_state_authority": meta.get(
            "task_contract_state_authority"
        ),
        "semantic_postprocess_mutation_count": int(
            meta.get("semantic_postprocess_mutation_count") or 0
        ),
        "legacy_contract_fallback_used": bool(
            meta.get("legacy_contract_fallback_used")
        ),
        "initial_action_rejection_count": int(
            meta.get("initial_action_rejection_count") or 0
        ),
        "action_revision_eligible": bool(meta.get("action_revision_eligible")),
        "action_decision_error": meta.get("action_decision_error"),
        "action_arbiter_error": meta.get("action_arbiter_error"),
        "action_revision_error": meta.get("action_revision_error"),
        "legacy_postprocessors_executed": 0,
    }
    store.llm_calls.append(call)
    store.llm_calls[:] = store.llm_calls[-500:]
    store.metrics["analyzedMessages"] += 1
    return call


def _violation_codes(plan: Any) -> list[str]:
    if not isinstance(plan, dict):
        return []
    return list(dict.fromkeys(
        str(violation.get("code") or "")
        for verdict in plan.get("verdicts") or []
        if isinstance(verdict, dict)
        for violation in verdict.get("violations") or []
        if isinstance(violation, dict) and violation.get("code")
    ))


__all__ = ["record_llm_call"]
