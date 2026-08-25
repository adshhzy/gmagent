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
            "initial_invalid_message_observations": [{
                "message_id": "m1",
                "item_index": 0,
                "category": "message_schema_validation",
                "error": "deadline: invalid scalar operation",
                "invalid_observation": {"message_id": "m1", "text": "x" * 1200},
            }],
            "unresolved_message_observations": [{
                "message_id": "m1",
                "category": "message_schema_validation",
                "error": "deadline: invalid scalar operation",
            }],
            "initial_action_plan_validation": initial,
            "intervention_disposition": "no_action",
            "action_decision_count": 1,
            "action_arbiter_count": 1,
            "action_arbiter_meta": {"latency_ms": 321},
            "action_arbitration_reason": "formation_decision",
            "action_arbiter_skip_reason": None,
            "prompt_budget": {"dynamic_payload_chars": 1234},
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
    assert call["action_arbiter_count"] == 1
    assert call["action_arbiter_meta"] == {"latency_ms": 321}
    assert call["action_arbitration_reason"] == "formation_decision"
    assert call["prompt_budget"] == {"dynamic_payload_chars": 1234}
    assert call["initial_invalid_message_observations"][0]["message_id"] == "m1"
    assert len(call["initial_invalid_message_observations"][0][
        "invalid_observation"
    ]["text"]) == 1000
    assert call["unresolved_message_observations"][0]["error"].startswith(
        "deadline:"
    )
