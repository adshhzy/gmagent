"""A rejected request is not a silent semantic decision or successful fallback."""
from copy import deepcopy
from ..runtime.state_store import new_id, now_iso


def record_rejection(orchestrator, item, error):
    original = deepcopy(item.oneshot_request)
    item.meta.update(failure_category="oneshot_entry_rejected", error=error,
                     oneshot_request=original, processing_status="rejected")
    call = orchestrator.store.record_failed_llm_call(item.message, item.meta)
    call.update(oneshot_request=original, processing_status="rejected",
                action_decision=None, action_arbiter_count=0,
                semantic_observation={"message_id": item.message.id, "oneshot_request": original})
    decision = {
        "id": new_id("decision"), "at": now_iso(), "message_id": item.message.id,
        "source": "oneshot_entry_rejection", "action": "processing_failed",
        "reason": error, "reason_codes": ["oneshot_entry_rejected"],
        "oneshot_request": original, "processing_status": "rejected",
        "message_draft": None, "should_speak": False, "target_scope": "none",
        "external_action": "none", "agent_task_ids": [], "task_ids": [],
    }
    orchestrator.store._push_decision(decision)
    return {
        "message": item.message.model_dump(by_alias=True), "analyzed": True,
        "model": item.meta, "decision": decision, "llm_proposal": {"oneshot_request": original},
        "oneshot_request": original, "processing_status": "rejected", "oneshot_entry_committed": False,
        "snapshot": orchestrator.snapshot(),
    }
