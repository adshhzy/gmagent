from __future__ import annotations

"""Separate original request, mechanical plan and post-commit receipt."""

from copy import deepcopy

from ..runtime.decision_projection import apply_compatibility_decision
from .plan import CONTRACT


def finalize_audit(request, item, result, compatibility, observation, plan, display):
    original = {"oneshot_request": deepcopy(request)}
    semantic = {"message_id": item.message.id, **original}
    derived = observation.model_dump(mode="json")
    receipt = f"好的，任务已创建并进入待派发队列，将由{display}处理。"
    decision = result["decision"]
    decision.update({
        "source": CONTRACT, "reason": "明确请求已持久化；待派发，不表示已执行或完成。",
        "reason_codes": [CONTRACT, "task_and_agent_task_committed"],
        "message_draft": receipt, "should_speak": True, "target_scope": "group",
        "llm_action": None, "llm_external_action": None, "llm_internal_policy": None,
        "oneshot_request": deepcopy(request), "receipt_source": "deterministic_post_commit",
    })
    apply_compatibility_decision(compatibility, decision)
    outcome = result["effective_outcome"]
    outcome["visible_interaction"] = {
        "action": "notify_coordination", "message_draft": receipt,
        "target_scope": "group", "source": "deterministic_post_commit",
    }
    result["effectiveOutcome"] = outcome
    result.update({"llm_proposal": original, "llmProposal": original})
    call = result["llm_call"]
    call.update({
        "observation": semantic, "semantic_observation": semantic,
        "oneshot_request": deepcopy(request), "llm_proposal": original,
        "action_decision": None, "derived_task_observation": derived,
        "derived_execution_plan": plan.model_dump(mode="json"),
        "request_contract": CONTRACT, "action_arbiter_count": 0, "action_decision_count": 0,
        "message_draft": receipt, "should_speak": True, "llm_action": None,
        "gm_reason": decision["reason"], "gm_reason_codes": decision["reason_codes"],
        "intent_result": compatibility.model_dump(), "skill_result": compatibility.model_dump(),
        "effective_outcome": deepcopy(outcome), "receipt_source": "deterministic_post_commit",
    })
    return semantic, derived


__all__ = ["finalize_audit"]
