from gmagent.action_eligibility import (
    ActionEligibilityEvidence,
    compile_action_eligibility,
)


def evidence(**overrides: object) -> ActionEligibilityEvidence:
    values: dict[str, object] = {
        "formation_policy": "auto_authorized",
        "executable_agent_available": True,
        "actor_authorized": True,
        "task_confirmed": True,
        "task_runnable": True,
        "risk_class": "low",
        "natural_execution_commitment": True,
    }
    values.update(overrides)
    return ActionEligibilityEvidence(**values)  # type: ignore[arg-type]


def test_authorized_low_risk_commitment_is_dispatch_eligible() -> None:
    projection = compile_action_eligibility(evidence())

    assert projection.outcome == "dispatch"
    assert projection.reason_codes == ("authorized_safe_execution",)


def test_stakeholder_participation_is_not_a_human_execution_commitment() -> None:
    projection = compile_action_eligibility(
        evidence(human_execution_committed=False)
    )

    assert projection.outcome == "dispatch"


def test_verified_human_execution_prevents_unsolicited_agent_lane() -> None:
    projection = compile_action_eligibility(
        evidence(human_execution_committed=True)
    )

    assert projection.outcome == "record"
    assert projection.reason_codes == ("human_execution_already_committed",)


def test_explicit_handoff_can_coexist_with_human_accountability() -> None:
    projection = compile_action_eligibility(evidence(
        human_execution_committed=True,
        explicit_agent_handoff=True,
    ))

    assert projection.outcome == "dispatch"


def test_high_risk_autonomy_stays_in_suggestion_lane() -> None:
    projection = compile_action_eligibility(evidence(risk_class="high"))

    assert projection.outcome == "suggest"
    assert projection.reason_codes == ("high_risk_requires_explicit_handoff",)


def test_typed_guarded_incident_can_dispatch_without_free_text_handoff() -> None:
    projection = compile_action_eligibility(evidence(
        risk_class="high",
        guarded_high_risk_execution=True,
    ))

    assert projection.outcome == "dispatch"
    assert projection.reason_codes == (
        "authorized_guarded_high_risk_execution",
    )


def test_conflict_requires_clarification_before_any_agent_effect() -> None:
    projection = compile_action_eligibility(evidence(
        has_unresolved_conflicts=True,
    ))

    assert projection.outcome == "clarify"


def test_child_waits_until_its_parent_has_execution_authority() -> None:
    projection = compile_action_eligibility(evidence(
        parent_execution_authorized=False,
    ))

    assert projection.outcome == "record"
    assert projection.reason_codes == (
        "child_parent_execution_not_authorized",
    )


def test_explicit_agent_handoff_can_authorize_independent_child_effect() -> None:
    projection = compile_action_eligibility(evidence(
        parent_execution_authorized=False,
        explicit_agent_handoff=True,
    ))

    assert projection.outcome == "dispatch"
