from __future__ import annotations

from gmagent.intent_v6.contracts import (
    ActionProposalSet,
    InteractionProposal,
    ObservedTaskDelta,
    ParticipationAssessment,
    UnifiedMessageObservationV6,
)
from gmagent.intent_v6.participation_review import (
    PARTICIPATION_REVIEW_INSTRUCTIONS,
    PARTICIPATION_REVIEW_SCHEMA,
    needs_participation_review,
)
from gmagent.intent_v6.review_gate import (
    intervention_review_reasons,
    participation_review_reasons,
)
from gmagent.schema import ContextLink, MessageAct
from gmagent.task_delta_contract import TaskFieldOperation


def _observation(*, act_type: str, field: str = "scope") -> UnifiedMessageObservationV6:
    return UnifiedMessageObservationV6(
        message_id="m1",
        message_acts=(MessageAct(
            act_type=act_type,
            semantic_kind="task_update",
            evidence_message_ids=("m1",),
            confidence=0.9,
        ),),
        task_deltas=(ObservedTaskDelta(
            intent_key="work-a",
            event_type="update",
            operation="propose_update",
            link_type="task",
            link_id="task-a",
            work_relation="same_work",
            task_kind="general",
            formation_signal="task_proposed",
            execution_commitment="request_only",
            field_ops=(TaskFieldOperation(
                field=field,
                operation="add",
                value="待确认",
                semantic_key=field,
                evidence_message_ids=("m1",),
            ),),
            evidence_message_ids=("m1",),
            confidence=0.9,
        ),),
        context_links=(),
        proposals=ActionProposalSet(),
    )


def test_human_to_human_task_question_respects_primary_silence() -> None:
    assert needs_participation_review(_observation(act_type="question")) is False


def test_direct_gm_question_gets_one_exceptional_review() -> None:
    observation = _observation(act_type="question")
    facts = {"gm_explicitly_addressed": True}
    assert needs_participation_review(observation, facts) is True
    assert participation_review_reasons(observation, facts) == (
        "unanswered_direct_gm_request",
    )


def test_plain_dependency_fact_respects_primary_silence() -> None:
    assert needs_participation_review(
        _observation(act_type="inform", field="dependency")
    ) is False


def test_deferred_uncovered_blocker_gets_semantic_review() -> None:
    observation = _observation(act_type="inform", field="dependency")
    observation = observation.model_copy(update={
        "task_deltas": [observation.task_deltas[0].model_copy(update={
            "event_type": "block",
        })],
        "participation": ParticipationAssessment(
            necessity="required",
            timing="wait_human",
            basis="cross_role_blocker",
            human_coverage="none",
            silence_risk="high",
            interruption_cost="low",
            basis_evidence_message_ids=("m1",),
            basis_summary="当前依赖尚无人承接。",
            confidence=0.8,
        ),
    })

    assert participation_review_reasons(observation) == (
        "uncovered_typed_blocker",
    )


def test_immediate_uncovered_blocker_gets_semantic_review() -> None:
    observation = _observation(act_type="inform", field="dependency")
    observation = observation.model_copy(update={
        "task_deltas": [observation.task_deltas[0].model_copy(update={
            "event_type": "block",
        })],
        "participation": ParticipationAssessment(
            necessity="required",
            timing="now",
            basis="cross_role_blocker",
            human_coverage="none",
            silence_risk="high",
            interruption_cost="low",
            basis_evidence_message_ids=("m1",),
            basis_summary="当前依赖尚无人承接。",
            confidence=0.8,
        ),
    })
    assert participation_review_reasons(observation) == (
        "uncovered_typed_blocker",
    )


def test_low_confidence_high_consequence_silence_gets_one_review() -> None:
    observation = _observation(act_type="inform").model_copy(update={
        "participation": ParticipationAssessment(
            necessity="none", timing="not_applicable",
            basis="no_added_value", human_coverage="none",
            silence_risk="high", interruption_cost="low",
            basis_evidence_message_ids=("m1",),
            basis_summary="不确定是否应当介入。", confidence=0.5,
        ),
    })

    assert participation_review_reasons(observation) == (
        "low_confidence_high_consequence_silence",
    )


def test_authorized_unowned_execution_gap_gets_semantic_review() -> None:
    observation = _observation(act_type="confirm").model_copy(update={
        "task_deltas": [
            _observation(act_type="confirm").task_deltas[0].model_copy(update={
                "formation_signal": "task_confirmed",
                "execution_commitment": "approver_confirmation",
                "execution_directive": "proceed_now",
            })
        ],
    })
    context = {
        "trusted_action_facts": {"actor_has_decision_authority": True},
        "policy_context": {"formation_policy": "auto_authorized"},
        "collaboration_context": {"linked_work_facts": []},
    }

    assert participation_review_reasons(observation, context) == (
        "authorized_unowned_execution_gap",
    )


def test_deferred_uncovered_handoff_gets_semantic_review() -> None:
    observation = _observation(act_type="confirm").model_copy(update={
        "participation": ParticipationAssessment(
            necessity="beneficial", timing="wait_human",
            basis="handoff_ready", human_coverage="none",
            silence_risk="medium", interruption_cost="low",
            basis_evidence_message_ids=("m1",),
            basis_summary="工作已成熟但尚无人承接。", confidence=0.85,
        ),
    })

    assert participation_review_reasons(observation) == (
        "deferred_handoff_readiness_recheck",
    )


def test_single_uncertain_reference_does_not_trigger_second_router() -> None:
    observation = _observation(act_type="request")
    observation = observation.model_copy(update={
        "context_links": (ContextLink(
            link_type="task",
            link_id="task-a",
            task_title="付费漏斗",
            relation="asks_about",
            confidence=0.6,
        ),),
    })

    assert needs_participation_review(observation) is False


def test_plain_task_update_does_not_add_an_llm_review() -> None:
    assert needs_participation_review(_observation(act_type="inform")) is False


def test_untrusted_competing_claim_is_owned_by_primary_action_model() -> None:
    observation = _observation(act_type="inform")
    delta = observation.task_deltas[0]
    operation = delta.field_ops[0].model_copy(update={
        "conflict_key": "alert_threshold",
    })
    observation = observation.model_copy(update={
        "task_deltas": [delta.model_copy(update={"field_ops": [operation]})],
    })

    assert needs_participation_review(
        observation, {"actor_has_decision_authority": False},
    ) is False
    assert needs_participation_review(
        observation, {"actor_has_decision_authority": True},
    ) is False


def test_confirmation_without_proceed_now_does_not_force_review() -> None:
    observation = _observation(act_type="confirm").model_copy(update={
        "task_deltas": [
            _observation(act_type="confirm").task_deltas[0].model_copy(update={
                "formation_signal": "task_confirmed",
                "execution_commitment": "approver_confirmation",
            })
        ],
    })

    assert needs_participation_review(observation) is False


def test_primary_decision_failure_always_gets_one_bounded_review() -> None:
    observation = _observation(act_type="inform")
    assert needs_participation_review(observation, decision_failed=True) is True


def test_matching_open_obligation_gets_one_bounded_review() -> None:
    observation = _observation(act_type="inform")
    assert needs_participation_review(observation, open_obligations=[{
        "status": "open",
        "work_intent_id": "intent:work-a",
    }]) is True


def test_coordination_without_task_delta_gets_one_semantic_review() -> None:
    observation = _observation(act_type="inform").model_copy(update={
        "message_acts": [
            _observation(act_type="inform").message_acts[0].model_copy(update={
                "semantic_kind": "coordination",
            })
        ],
        "task_deltas": [],
    })

    assert needs_participation_review(observation) is False


def test_high_cost_existing_proposal_gets_independent_review() -> None:
    observation = _observation(act_type="question")
    observation = observation.model_copy(update={
        "proposals": ActionProposalSet(interaction=InteractionProposal(
            action="ask_clarification",
            timing_basis="blocking_clarification",
            target_scope="group",
            source_delta_indexes=(0,),
            evidence_message_ids=("m1",),
            reason_code="which_work",
            message_draft="请确认指的是哪个工作。",
            confidence=0.9,
        )),
    })

    assert intervention_review_reasons(observation) == (
        "blocking_clarification_timing_recheck",
    )


def test_unaddressed_agent_invocation_gets_independent_review() -> None:
    from gmagent.intent_v6.contracts import ExecutionProposal

    observation = _observation(act_type="question").model_copy(update={
        "task_deltas": [],
        "proposals": ActionProposalSet(execution=(ExecutionProposal(
            proposal_id="invoke-1", action="invoke_agent",
            target_agent_refs=("查询助手",), effect_level="read_only",
            instruction="回答问题", evidence_message_ids=("m1",),
            reason_code="answer_with_agent", confidence=0.9,
        ),)),
    })

    assert intervention_review_reasons(observation, {
        "explicit_agent_refs": [], "gm_explicitly_addressed": False,
    }) == ("unsolicited_agent_invocation_recheck",)


def test_review_contract_rechecks_full_participation_without_local_action_rules() -> None:
    interaction = PARTICIPATION_REVIEW_SCHEMA["properties"]["interaction"][
        "anyOf"
    ][0]
    assert "suggest_agent_task" in interaction["properties"]["action"]["enum"]
    assert "participation" in PARTICIPATION_REVIEW_SCHEMA["required"]
    assert "独立遗漏复核器" in PARTICIPATION_REVIEW_INSTRUCTIONS
