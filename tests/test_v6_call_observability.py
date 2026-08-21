from __future__ import annotations

from gmagent.action_protocol import compile_action_plan
from gmagent.domain_contracts import ActionProposalSet
from gmagent.runtime.call_observability import record_llm_call
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage


def test_call_record_keeps_initial_validator_rejection_diagnostics() -> None:
    from test_intent_v6_architecture import _context, _observation

    observation = _observation().model_copy(update={
        "proposals": ActionProposalSet(),
    })
    plan = compile_action_plan(observation, _context())
    initial = plan.model_dump(mode="json")
    initial["verdicts"][0]["violations"] = [{
        "code": "REPLY_RESERVED_FOR_HUMAN_THREAD",
        "path": "proposals.interaction.action",
        "message": "reserved",
        "details": {},
    }]
    store = RuntimeStateStore()
    message = ChatMessage(
        id="m1",
        groupId="group-1",
        author="张三",
        text="测试",
        timestamp="2026-08-20T10:00:00+08:00",
    )
    compatibility = observation.to_compatibility_intent_result()
    decision = {
        "action": "silence",
        "llm_action": "silence",
        "external_action": "none",
        "internal_policy": "ignore",
        "reason": "validated",
        "reason_codes": ["v6_silence_default"],
        "message_draft": None,
        "should_speak": False,
    }

    call = record_llm_call(
        store,
        message,
        observation,
        compatibility,
        plan,
        {
            "usage": {},
            "initial_action_plan_validation": initial,
            "intervention_disposition": "no_action",
            "action_decision_count": 1,
            "participation_review_count": 1,
            "participation_review_meta": {"latency_ms": 321},
        },
        [],
        [],
        decision,
        {},
    )

    assert call["initial_action_violation_codes"] == [
        "REPLY_RESERVED_FOR_HUMAN_THREAD"
    ]
    assert call["final_action_violation_codes"] == []
    assert call["intervention_disposition"] == "no_action"
    assert call["action_decision_count"] == 1
    assert call["participation_review_count"] == 1
    assert call["participation_review_meta"] == {"latency_ms": 321}
