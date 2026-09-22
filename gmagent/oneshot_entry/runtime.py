from __future__ import annotations

"""Atomic entry for ONE NEW textual task; no lifecycle or fallback routing."""

from copy import deepcopy
from typing import Any

from ..runtime.effect_executor import execute_action_plan
from .audit import finalize_audit
from .plan import CONTRACT, derive_plan
from .validation import validate_request


def apply_request(request: dict, item: Any, store: Any, context: Any, snapshot) -> dict:
    """Validate or raise before effects; commit one linked Task + AgentTask.

    The caller owns failure auditing. Rejecting this contract must never fall
    through to the ordinary Arbiter as a silent or alternate successful action.
    ``snapshot`` is the same callable used by ActionOrchestrator.
    """
    display = validate_request(request, item, store, context)
    observation, derived_decision, plan = derive_plan(request, context, display)
    original = {"oneshot_request": deepcopy(request)}
    if plan.idempotency_key in store.consumed_action_plan_keys:
        previous = next((p for p in store.action_plans if p.get("idempotency_key") == plan.idempotency_key), None)
        if not previous or previous.get("validation_digest") != plan.validation_digest:
            raise ValueError("ONESHOT_SOURCE_VERSION_CONFLICT")
        return {
            **_base(item), "duplicate": True, "oneshot_request": deepcopy(request),
            "llm_proposal": original, "merge_result": {
                "duplicate": True, "merge_actions": [], "mergeActions": [],
                "agent_tasks": [], "agentTasks": [], "decision": None,
            }, "snapshot": snapshot(),
        }
    before = store.snapshot()
    meta_before = deepcopy(item.meta)
    try:
        item.meta.update({
            "pipeline": CONTRACT, "request_contract": CONTRACT,
            "oneshot_request": deepcopy(request), "action_arbiter_count": 0,
            "action_decision_count": 0, "action_replan_count": 0,
            "action_arbiter_skip_reason": "isolated_new_text_request",
            "legacy_postprocessors_executed": 0,
        })
        compatibility = observation.to_compatibility_intent_result()
        result = execute_action_plan(
            store, item.message, observation, compatibility, plan, item.meta,
            decision=derived_decision,
        )
        envelopes = result.get("agent_tasks") or []
        changes = result.get("merge_actions") or []
        if len(envelopes) != 1 or len(changes) != 1:
            raise ValueError("ONESHOT_ATOMIC_EFFECT_COUNT_INVALID")
        envelope = envelopes[0]
        task = store.tasks.get(envelope.get("source_task_id"))
        if (
            not task or changes[0].get("task_id") != task["id"]
            or changes[0].get("record_action") != "created"
            or envelope.get("status") != "ready_to_dispatch"
            or not envelope.get("dispatch_ready")
        ):
            raise ValueError("ONESHOT_TASK_NOT_QUEUED")
        source = {
            "request_contract": CONTRACT, "source_message_id": item.message.id,
            "source_message_revision": context.message_revision,
            "oneshot_request": deepcopy(request),
        }
        from ..lifecycle_contract.instruction_context import creation_metadata
        source.update(creation_metadata())
        task.update({**source, "group_id": item.message.group_id})
        envelope.update({**deepcopy(source), "target_agent_id": request["agent_ref"]})
        result["effective_outcome"]["execution_effects"] = deepcopy(envelopes)
        semantic, derived = finalize_audit(
            request, item, result, compatibility, observation, plan, display,
        )
        # RuntimeStateStore snapshots decisions when appending: update that
        # exact committed copy as part of this same atomic effect transaction.
        stored_decision = next((
            value for value in store.decisions
            if value.get("id") == result["decision"]["id"]
        ), None)
        if stored_decision is None:
            raise ValueError("ONESHOT_DECISION_AUDIT_MISSING")
        stored_decision.update(deepcopy(result["decision"]))
        response = {
            **_base(item), "oneshot_request": deepcopy(request),
            "oneshot_entry_committed": True,
            "semantic_observation": semantic, "derived_task_observation": derived,
            "action_decision": None, "llm_proposal": original,
            "derived_execution_plan": plan.model_dump(mode="json"),
            "validated_plan": plan.model_dump(mode="json"),
            "action_plan": plan.model_dump(mode="json"),
            "effective_outcome": result["effective_outcome"],
            "skill_result": compatibility.model_dump(), "merge_result": result,
            "snapshot": snapshot(),
        }
    except Exception:
        store.restore(before)
        item.meta.clear()
        item.meta.update(meta_before)
        raise
    return response


def _base(item) -> dict:
    return {
        "message": item.message.model_dump(by_alias=True),
        "prefilter": item.prefilter.to_dict(), "routing": item.route.to_dict(),
        "routing_context": item.meta.get("context_view") or {},
        "analyzed": True, "model": item.meta,
    }


__all__ = ["apply_request"]
