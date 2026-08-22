from __future__ import annotations

from gmagent.action_protocol import compile_action_plan
from gmagent.domain_contracts import ActionProposalSet, ParticipationAssessment
from gmagent.intent_v6.participation_lifecycle import (
    apply_participation_lifecycle,
)
from gmagent.runtime.state_store import RuntimeStateStore
from gmagent.schema import ChatMessage


def _message(message_id: str = "m1") -> ChatMessage:
    return ChatMessage(
        id=message_id,
        groupId="g1",
        author="张三",
        text="这项工作先等负责人确认。",
        timestamp="2026-08-20T10:00:00+00:00",
    )


def _deferred_observation():
    from test_intent_v6_architecture import _observation

    return _observation().model_copy(update={
        "participation": ParticipationAssessment(
            necessity="beneficial",
            timing="defer",
            basis="handoff_ready",
            human_coverage="in_progress",
            presentation="none",
            preferred_actions=("suggest_agent_task",),
            work_delta_indexes=(0,),
            silence_risk="medium",
            interruption_cost="high",
            confidence=0.8,
        ),
        "proposals": ActionProposalSet(),
    })


def test_deferred_participation_opens_one_persistent_obligation() -> None:
    from test_intent_v6_architecture import _context

    store = RuntimeStateStore()
    observation = _deferred_observation()
    plan = compile_action_plan(observation, _context())

    first = apply_participation_lifecycle(
        store, _message(), observation, plan
    )
    second = apply_participation_lifecycle(
        store, _message(), observation, plan
    )

    assert first["action"] == "opened"
    assert second["action"] == "updated"
    assert len(store.intervention_obligations) == 1
    assert store.intervention_obligations[0]["work_intent_id"] == (
        "intent:risk_report"
    )


def test_protocol_deferred_effect_survives_revision_to_wait() -> None:
    from test_intent_v6_architecture import _context

    store = RuntimeStateStore()
    observation = _deferred_observation()
    apply_participation_lifecycle(
        store,
        _message(),
        observation,
        compile_action_plan(observation, _context()),
        unmet_actions=("dispatch_agent",),
    )
    assert store.intervention_obligations[0]["acceptable_actions"] == [
        "dispatch_agent"
    ]


def test_accepted_followup_action_resolves_the_obligation() -> None:
    from test_intent_v6_architecture import _context, _observation

    store = RuntimeStateStore()
    deferred = _deferred_observation()
    apply_participation_lifecycle(
        store,
        _message(),
        deferred,
        compile_action_plan(deferred, _context()),
    )
    action = _observation().model_copy(update={
        "participation": ParticipationAssessment(
            necessity="required",
            timing="now",
            basis="explicit_request",
            human_coverage="none",
            presentation="internal_execution",
            preferred_actions=("dispatch_agent",),
            work_delta_indexes=(0,),
            silence_risk="high",
            interruption_cost="low",
            confidence=0.95,
        ),
    })

    result = apply_participation_lifecycle(
        store,
        _message(),
        action,
        compile_action_plan(action, _context()),
    )

    assert result["action"] == "resolved"
    assert store.intervention_obligations[0]["status"] == "resolved"


def test_related_open_obligation_forces_a_followup_action_decision() -> None:
    from gmagent.intent_v6.action_decision import needs_action_decision

    observation = _deferred_observation().model_copy(update={
        "message_acts": [],
        "task_deltas": [
            _deferred_observation().task_deltas[0].model_copy(update={
                "event_type": "update",
                "formation_signal": "none",
                "execution_commitment": "none",
            })
        ],
    })
    obligations = [{
        "status": "open",
        "work_intent_id": "intent:risk_report",
    }]

    assert needs_action_decision(observation, obligations)


def test_projected_task_identity_survives_intent_key_drift() -> None:
    from test_intent_v6_architecture import _context

    store = RuntimeStateStore()
    deferred = _deferred_observation()
    apply_participation_lifecycle(
        store,
        _message(),
        deferred,
        compile_action_plan(deferred, _context()),
        [{"delta_index": 0, "task_id": "task-1"}],
    )
    followup = deferred.model_copy(update={
        "participation": deferred.participation.model_copy(update={
            "necessity": "none",
            "timing": "not_applicable",
            "basis": "human_covered",
            "human_coverage": "resolved",
            "preferred_actions": (),
            "silence_risk": "none",
        }),
        "task_deltas": [deferred.task_deltas[0].model_copy(update={
            "intent_key": "renamed-intent",
            "link_type": "task",
            "link_id": "task-1",
            "event_type": "update",
            "formation_signal": "none",
            "execution_commitment": "none",
        })],
    })

    result = apply_participation_lifecycle(
        store,
        _message("m2"),
        followup,
        compile_action_plan(followup, _context(message_id="m1")),
    )

    assert result["action"] == "resolved"
    assert store.intervention_obligations[0]["work_intent_id"] == "task:task-1"
